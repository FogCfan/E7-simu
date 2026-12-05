"""Serveur FastAPI + WebSocket d'E7 Twin (agent 05). Contrat : docs/INTERFACES.md."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import collections
import re
import sys
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import numpy as np

from . import board as board_mod
from .camera import CAMERA_SIZE, to_bayer_grbg


class _NoCacheStatic(StaticFiles):
    """Fichiers statiques revalidés à chaque requête (ETag -> 304 possible)."""

    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = "no-cache"
        return resp

from . import i18n
from . import recap as recap_mod
from .metrics import FakeSource, MetricsSource

ROOT = Path(__file__).resolve().parent.parent
SPIKE_DIR = ROOT / "build" / "spike"
EXAMPLES_DIR = ROOT / "build" / "examples"
UPLOAD_DIR = ROOT / "build" / "uploads"
CAMERA_DIR = UPLOAD_DIR / "camera"
MAX_CAMERA = 64 * 1024 * 1024
SRC_EXAMPLES_DIR = ROOT / "examples"
_core_cache: dict[str, tuple[float, str | None]] = {}  # chemin ELF -> (mtime, core_guess)
_building: set[str] = set()  # noms en cours de compilation (/api/build/source)


def _anon_name() -> str:
    """Nom unique pour un import sans nom : upload_<horodatage>_<4 hex>."""
    import time
    import uuid
    return f"upload_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}"


IMAGE_DIRS = {"examples": EXAMPLES_DIR, "spike": SPIKE_DIR, "uploads": UPLOAD_DIR}
MAX_UPLOAD = 32 * 1024 * 1024
MAX_SOURCE = 1024 * 1024
_EM_ARM = 40
RECAPS_DIR = ROOT / "recaps"  # dossiers `<programme>_<AAAAMMJJ-HHMMSS>/` écrits par POST /api/recap
# Guides servis à l'interface : liste blanche id -> (fichier, titre par défaut) ; aucun chemin ne vient de la requête
GUIDES: dict[str, tuple[Path, str]] = {
    "programme": (ROOT / "docs" / "GUIDE_PROGRAMME.md", "Importer et simuler un programme"),
    "aidge": (ROOT / "docs" / "GUIDE_AIDGE.md", "Exemple : compiler le SDK AIDGE (mobilenetv2)"),
}
REPORTS_DIR = ROOT / "reports"  # rapports `<stem>.npu.json` écrits par `e7twin npu`
UART_HISTORY = 200 # dernières lignes conservées par UART
WEB_DIR = ROOT / "web"
TICK_S = 0.1  # ≈ 10 Hz
_IMAGE_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


class SpeedBody(BaseModel):
    accelerated: bool


_SIMOPT_KEYS = ("se_mock", "uart_tx_bypass", "console_uart", "stub_fn", "camera_image")


class SimOptsBody(BaseModel):
    se_mock: bool | None = None
    uart_tx_bypass: str | None = None
    console_uart: str | None = None
    stub_fn: str | None = None
    camera_image: str | None = None


class LinkBody(BaseModel):
    path: str
    name: str | None = None


class PresetSaveBody(BaseModel):
    core: str | None = None


class ApiError(HTTPException):
    """Erreur HTTP à code stable : corps `{code, params, message, detail}`. `message` = `detail` = texte français
    (compatibilité) tiré du catalogue `i18n` ; l'interface traduit `code` + `params`."""

    def __init__(self, status_code: int, code: str, **params: Any) -> None:
        self.code = code
        self.params = {k: (v if isinstance(v, (int, float, str, bool, list, dict, type(None))) else str(v))
                       for k, v in params.items()}
        super().__init__(status_code, i18n.t(code, "fr", **params))


def _api_err(status: int, e: BaseException) -> ApiError:
    """ApiError depuis une exception de module : code i18n de l'exception (`CodedError`) sinon texte brut."""
    code = getattr(e, "code", None)
    if code:
        return ApiError(status, code, **getattr(e, "params", {}))
    return ApiError(status, "generic.detail", msg=str(e))


class LoadBody(BaseModel):
    core: str
    path: str
    # Options de Session facultatives (omises : valeurs du serveur / du chargement précédent conservées)
    se_mock: bool | None = None
    uart_tx_bypass: str | None = None
    console_uart: str | None = None
    stub_fn: str | None = None
    camera_image: str | None = None   # nom renvoyé par POST /api/camera, ou chemin sous build/


class CheckRunBody(BaseModel):
    elf: str
    core: str
    npu_report: str | None = None


_CORE_TAGS = (("m55_hp", "hp"), ("m55_he", "he"))
_NAME_RE = re.compile(r"[A-Za-z0-9_]+")


def _under(path: str, base: Path) -> Path:
    """Chemin (relatif au dépôt ou absolu) résolu, exigé sous `base` ; sinon 400."""
    p = Path(path)
    p = (p if p.is_absolute() else ROOT / p).resolve()
    if not p.is_relative_to(base.resolve()):
        raise ApiError(400, "path.refused", base=base.name, path=path)
    return p


def _shown(p: Path) -> str:
    return p.relative_to(ROOT).as_posix() if p.is_relative_to(ROOT) else str(p)


# ---- programmes liés, réglages de projet (e7twin.json), préréglage auto (cycle 32)
ELF_EXTS = (".elf", ".axf", ".out")
_SKIP_DIRS = {".git", "node_modules", ".venv"}
LINK_MAX_DEPTH = 6
PROJECT_JSON = "e7twin.json"
_AUTO_SYMS = ("white_balance", "uart_send")
_auto_cache: dict[str, tuple[float, bool]] = {}


def _is_elf_file(p: Path) -> bool:
    try:
        with p.open("rb") as f:
            return f.read(4) == b"ELF"
    except OSError:
        return False


def _newest_elf(d: Path) -> Path | None:
    """ELF (.elf/.axf/.out) le plus récent sous `d`, profondeur <= 6, sans .git / node_modules / .venv."""
    best: tuple[float, Path] | None = None
    base = len(d.parts)
    for root, dirs, files in os.walk(d):
        dirs[:] = [x for x in dirs if x not in _SKIP_DIRS]
        if len(Path(root).parts) - base >= LINK_MAX_DEPTH:
            dirs[:] = []
        for fn in files:
            if fn.lower().endswith(ELF_EXTS):
                fp = Path(root) / fn
                try:
                    mt = fp.stat().st_mtime
                except OSError:
                    continue
                if (best is None or mt > best[0]) and _is_elf_file(fp):
                    best = (mt, fp)
    return best[1] if best else None


def _link_file(stem: str) -> Path:
    return UPLOAD_DIR / f"{stem}.link.json"


def _read_link(stem: str) -> dict | None:
    try:
        d = json.loads(_link_file(stem).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and d.get("path") else None


def _link_target(stem: str) -> Path | None:
    """ELF courant d'un programme lié (recalculé à chaque appel), None si absent."""
    d = _read_link(stem)
    if d is None:
        return None
    p = Path(d["path"])
    if d.get("kind") == "dir":
        return _newest_elf(p) if p.is_dir() else None
    return p if p.is_file() else None


def _link_stems() -> list[str]:
    if not UPLOAD_DIR.is_dir():
        return []
    return sorted(p.name[: -len(".link.json")] for p in UPLOAD_DIR.glob("*.link.json"))


def _find_project_json(elf: Path) -> Path | None:
    """`e7twin.json` dans le dossier de l'ELF puis ses parents, jusqu'au dossier contenant `.git` inclus (6 niveaux max)."""
    d = elf.parent
    for _ in range(LINK_MAX_DEPTH + 1):
        if (d / PROJECT_JSON).is_file():
            return d / PROJECT_JSON
        if (d / ".git").exists() or d.parent == d:
            return None
        d = d.parent
    return None


def _project_root(elf: Path) -> Path:
    d = elf.parent
    for _ in range(LINK_MAX_DEPTH + 1):
        if (d / ".git").exists():
            return d
        if d.parent == d:
            break
        d = d.parent
    return elf.parent


def _read_project(elf: Path) -> tuple[Path, dict] | None:
    pj = _find_project_json(elf)
    if pj is None:
        return None
    try:
        d = json.loads(pj.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return (pj, d) if isinstance(d, dict) else None


def _is_aidge_camera_fw(elf: Path) -> bool:
    """Table des symboles contenant `white_balance` et `uart_send` (firmware caméra AIDGE) ; cache (chemin, mtime)."""
    try:
        mt = elf.stat().st_mtime
    except OSError:
        return False
    hit = _auto_cache.get(str(elf))
    if hit and hit[0] == mt:
        return hit[1]
    ok = False
    try:
        from elftools.elf.elffile import ELFFile
        with elf.open("rb") as f:
            sec = ELFFile(f).get_section_by_name(".symtab")
            if sec is not None:
                names = {s.name for s in sec.iter_symbols()}
                ok = all(n in names for n in _AUTO_SYMS)
    except Exception:
        ok = False
    _auto_cache[str(elf)] = (mt, ok)
    return ok


def _auto_preset(elf: Path) -> dict:
    if not _is_aidge_camera_fw(elf):
        return {}
    o = {"se_mock": True, "uart_tx_bypass": "uart_send", "console_uart": "uart2", "stub_fn": "white_balance"}
    if (CAMERA_DIR / "photo.npy").is_file():
        o["camera_image"] = "photo"
    return o


def _project_options(pj: Path, data: dict) -> dict:
    o = data.get("options")
    o = {k: o[k] for k in _SIMOPT_KEYS if isinstance(o, dict) and k in o}
    ci = o.get("camera_image")
    if ci:
        cp = Path(ci) if Path(ci).is_absolute() else pj.parent / ci
        if not cp.is_file():
            o.pop("camera_image")
    return o


def _cores_of(s: str) -> list[str]:
    s = s.lower()
    return [c for c, tag in _CORE_TAGS if tag in s or c in s]


def _readme_entries() -> dict[str, dict]:
    """`examples/README.md` : lignes `nom — description — cœur(s)` (puces facultatives) ou lignes de tableau
    `| `nom` | cœur | description |`. Sans README : un dossier = un exemple (nom du dossier, description vide)."""
    out: dict[str, dict] = {}
    readme = SRC_EXAMPLES_DIR / "README.md"
    if readme.is_file():
        for line in readme.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip().lstrip("-*").strip()
            if line.startswith("|"):
                cells = [c.strip() for c in line.strip("|").split("|")]
                if len(cells) >= 3 and _NAME_RE.fullmatch(cells[0].strip("`")) and cells[0].strip("`").lower() != "projet":
                    out[cells[0].strip("`")] = {"description": cells[2], "cores": _cores_of(cells[1].strip("`"))}
            else:
                parts = [x.strip() for x in re.split(r"\s+[—–]\s+", line)]
                if len(parts) >= 2 and _NAME_RE.fullmatch(parts[0].strip("`")):
                    out[parts[0].strip("`")] = {"description": parts[1],
                                                "cores": _cores_of(parts[2].strip("`")) if len(parts) > 2 else []}
    def _real(n: str) -> bool:  # projet réel : dossier avec *.cproject.yml, ou ELF déjà compilé
        return any(any((SRC_EXAMPLES_DIR / c).glob("*.cproject.yml")) or (EXAMPLES_DIR / f"{c}.elf").is_file()
                   for c in (n, f"{n}_hp", f"{n}_he"))
    out = {n: e for n, e in out.items() if _real(n)}  # ligne de README sans projet : ignorée
    if SRC_EXAMPLES_DIR.is_dir():
        for d in sorted(SRC_EXAMPLES_DIR.iterdir()):
            if d.is_dir() and d.name not in out and any(d.glob("*.cproject.yml")):
                out[d.name] = {"description": "", "cores": []}
    return out


def list_examples() -> list[dict]:
    entries = _readme_entries()
    # regroupe x_hp / x_he en un seul exemple `x` quand les deux existent
    for name in list(entries):
        if name.endswith("_hp") and name in entries and name[:-3] + "_he" in entries:
            base = name[:-3]
            hp, he = entries.pop(name), entries.pop(base + "_he")
            entries[base] = {"description": hp["description"] or he["description"], "cores": ["m55_hp", "m55_he"]}
    out = []
    for name, e in entries.items():
        elfs: dict[str, str] = {}
        cores = list(e["cores"])
        for cand, core in ((f"{name}_hp", "m55_hp"), (f"{name}_he", "m55_he"), (name, None)):
            f = EXAMPLES_DIR / f"{cand}.elf"
            if f.is_file():
                c = core or (cores[0] if len(cores) == 1 else _deduce_core(f))
                if c:
                    elfs[c] = f.relative_to(ROOT).as_posix()
                    if c not in cores:
                        cores.append(c)
        if not cores:  # nom en *_hp / *_he sans cœur dans le README
            cores = [c for c, tag in _CORE_TAGS if name.endswith("_" + tag)]
        dc = f"example.desc.{name}"
        out.append({"name": name, "cores": sorted(cores), "description": e["description"],
                    "desc_code": dc if dc in i18n.CATALOG["fr"] else None,
                    "elf": next(iter(elfs.values()), None), "elfs": elfs, "built": bool(elfs)})
    return out


def _check_elf_header(data: bytes) -> tuple[str, dict] | None:
    """`(code i18n, params)` du refus, ou None si `data` ressemble à un ELF 32 bits little-endian ARM."""
    if len(data) < 20 or data[:4] != b"ELF":
        return "elf.not_elf", {}
    if data[4] != 1 or data[5] != 1:
        return "elf.not_arm32", {}
    machine = int.from_bytes(data[18:20], "little")
    if machine != _EM_ARM:
        return "elf.bad_machine", {"machine": machine, "expected": _EM_ARM}
    return None


class _Hub:
    """Un seul producteur (tick de la source) diffusé à tous les clients WebSocket."""

    def __init__(self, source: MetricsSource):
        self.source = source
        self.clients: set[asyncio.Queue] = set()
        self._last_state: str | None = None
        self._last_sample = None
        self.uart_hist: dict[str, collections.deque] = {}
        self.rec = recap_mod.Recorder()

    def publish(self, msg: dict) -> None:
        for q in list(self.clients):
            q.put_nowait(msg)

    def status_msg(self) -> dict:
        st = self.source.status()
        return {"type": "status", **st}

    def tick(self) -> None:
        src = self.source
        sample = src.sample()
        st = src.status()
        state = st.get("state")
        rec = self.rec
        if state == "stopped":  # chargement / remise à zéro : le récap repart de zéro
            rec.reset()
        uart = src.uart_lines()
        evs = src.events()
        rec.add_uart(uart)
        rec.add_events(evs)
        npu_fn = getattr(src, "npu_jobs", None)  # optionnel : jobs Ethos-U (SimSource les expose)
        if npu_fn:
            rec.npu_tracked = True
            rec.add_npu(npu_fn())
        for line in uart[-UART_PER_TICK:]:  # accéléré : ne pas saturer le WebSocket
            self.uart_hist.setdefault(line["uart"], collections.deque(maxlen=UART_HISTORY)).append(line)
            self.publish({"type": "uart", **line})
        for ev in evs[-EVENTS_PER_TICK:]:
            self.publish({"type": "event", "data": ev})
        if sample is not self._last_sample:  # une source lente (SimSource) ne republie pas le même sample
            self._last_sample = sample
            d = sample.to_dict()
            if state in ("running", "paused") and (d["t_virtual_s"] > 0 or state == "running") and                     not (rec.samples and rec.samples[-1]["t_virtual_s"] == d["t_virtual_s"]):
                rec.add_sample(d)
            self.publish({"type": "sample", "data": d})
        if state != self._last_state:
            self._last_state = state
            self.publish({"type": "status", **st})

    async def run(self) -> None:
        while True:
            try:
                self.tick()
                t = self.rec.samples[-1]["t_virtual_s"] if self.rec.samples else 0.0
                if self.rec.frame_due(t, self._last_state == "running"):
                    await asyncio.to_thread(self.rec.maybe_frame, self.source, t)  # lecture bloquante hors boucle
            except Exception as e:  # ne jamais tuer la boucle de diffusion
                self.publish({"type": "status", "state": "error", "fake": True, "message": str(e),
                              "code": "sim.thread_error", "params": {"type": type(e).__name__, "msg": str(e)}})
            await asyncio.sleep(TICK_S)


UART_PER_TICK = 200
EVENTS_PER_TICK = 200


def _core_from_image(name: str) -> str:
    stem = Path(name).stem
    for suffix, core in (("_hp", "m55_hp"), ("_he", "m55_he")):
        if stem.endswith(suffix):
            return core
    raise ApiError(400, "core.undeducible_name", name=name)


def _deduce_core(path: Path) -> str | None:
    """Cœur d'une image : suffixe du nom, sinon slot MRAM de l'ELF (sim.assign_core)."""
    for suffix, core in (("_hp", "m55_hp"), ("_he", "m55_he")):
        if path.stem.endswith(suffix):
            return core
    try:
        from . import sim
        return sim.assign_core(path)[0]
    except Exception:
        return None


def list_images() -> list[dict]:
    out = []
    for d, folder in IMAGE_DIRS.items():
        if folder.is_dir():
            for p in sorted(folder.glob("*.elf")):
                out.append({"id": f"{d}/{p.stem}", "name": p.stem, "dir": d,
                            "path": p.relative_to(ROOT).as_posix(), "core": _deduce_core(p)})
    return out


def _resolve_image(image: str) -> Path:
    """`examples/hello_hp`, `spike/hello_hp` ou nom nu (examples d'abord, puis spike)."""
    parts = image.split("/")
    if len(parts) > 2 or not all(_IMAGE_RE.match(x) and not x.startswith(".") for x in parts):
        raise ApiError(400, "image.invalid_name")
    if len(parts) == 2 and parts[0] == "uploads" and _read_link(parts[1]) is not None:
        tgt = _link_target(parts[1])
        if tgt is None:
            raise ApiError(404, "image.linked_missing", name=parts[1])
        return tgt
    if len(parts) == 2:
        if parts[0] not in IMAGE_DIRS:
            raise ApiError(404, "image.folder_unknown", folder=parts[0], known=sorted(IMAGE_DIRS))
        folders = [IMAGE_DIRS[parts[0]]]
    else:
        folders = list(IMAGE_DIRS.values())
    name = parts[-1] if parts[-1].endswith(".elf") else parts[-1] + ".elf"
    for f in folders:
        if (f / name).is_file():
            return f / name
    raise ApiError(404, "image.unknown", image=image, known=[i['id'] for i in list_images()])


def _run_build_all(projects: list[str]) -> tuple[int, str]:
    """Lance `examples/build_all.py --only ...` en sous-processus ; (code, journal)."""
    import subprocess
    try:
        r = subprocess.run([sys.executable, str(SRC_EXAMPLES_DIR / "build_all.py"), "--only", *projects],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
    except subprocess.TimeoutExpired:
        return 1, "délai dépassé (900 s)"
    return r.returncode, (r.stdout or "") + (r.stderr or "")


_SIG_RE = re.compile(r"SIG\s+([0-9A-Fa-f]{8})\s+(\d+)/(\d+)\s+OK")


def _run_test_elf(elf: Path, core: str, timeout: float = 120.0) -> dict:
    """Exécute `elf` en headless jusqu'à la ligne `SIG ...` (ou `timeout`). Session toujours fermée."""
    import time
    from . import sim
    t0 = time.time()
    with sim.Session() as s:  # __exit__ -> close() : pas de renode.exe orphelin
        s.load_elf(core, elf)
        s.start()
        s.run_until(r"SIG\s+[0-9A-Fa-f]{8}\s+\d+/\d+\s+OK", timeout)
        uart = s.uart_text()
    m = _SIG_RE.search(uart)
    score = f"{m.group(2)}/{m.group(3)}" if m else None
    return {"ok": bool(m and m.group(2) == m.group(3)), "sig": m.group(1).upper() if m else None,
            "score": score, "uart": uart[:20000], "duration_s": round(time.time() - t0, 1)}


def _board_cmd(elf: Path) -> str | None:
    """Commandes SETOOLS (affichées, jamais exécutées) pour cet ELF, sans rien générer."""
    try:
        from . import package
        img = package.analyze_image(elf, None)
        out = ROOT / "build" / "package"
        lines = package.setools_commands(out / package.atoc_filename([img]), [out / package._bin_name(img)])
        return f"e7twin package {_shown(elf)}   # génère .bin + ATOC dans build/package, puis :\n" + "\n".join(lines)
    except Exception:
        return None


def create_app(source: MetricsSource, reports_dir: Path | None = None, recaps_dir: Path | None = None) -> FastAPI:
    hub = _Hub(source)
    rdir = Path(reports_dir) if reports_dir is not None else REPORTS_DIR
    cdir = Path(recaps_dir) if recaps_dir is not None else RECAPS_DIR

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        task = asyncio.create_task(hub.run())
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            close = getattr(source, "close", None)
            if close:
                await asyncio.to_thread(close)

    app = FastAPI(title="E7 Twin", lifespan=lifespan)

    @app.exception_handler(StarletteHTTPException)  # parent de fastapi.HTTPException : couvre aussi les 404 de route
    async def _http_error(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if isinstance(exc, ApiError):
            code, params = exc.code, exc.params
        else:  # erreur non migrée (ex. 404 de route, 422 de validation) : code générique, texte d'origine
            code, params = "http.error", {"status": exc.status_code}
        msg = exc.detail if isinstance(exc.detail, str) else i18n.t("http.error", "fr", status=exc.status_code)
        return JSONResponse({"detail": exc.detail if not isinstance(exc.detail, str) else msg, "code": code,
                             "params": params, "message": msg}, status_code=exc.status_code,
                            headers=getattr(exc, "headers", None))
    app.state.source = source

    @app.get("/api/board")
    def get_board() -> dict:
        return board_mod.load().to_dict()

    @app.get("/api/check")
    def list_check() -> dict:
        return {"images": list_images()}

    @app.get("/api/check/{image:path}")
    def get_check(image: str) -> dict:
        path = _resolve_image(image)
        core = _deduce_core(path)
        if core is None:
            raise ApiError(400, "core.undeducible_image", image=image)
        from . import check
        try:
            return check.run(path, core).to_dict()
        except (ValueError, KeyError) as e:
            raise _api_err(422, e) from e

    @app.get("/api/npu")
    def list_npu() -> list[dict]:
        files = sorted(rdir.glob("*.npu.json"), key=lambda p: p.stat().st_mtime, reverse=True) if rdir.is_dir() else []
        return [{"model": p.name[: -len(".npu.json")], "file": p.name, "mtime": p.stat().st_mtime} for p in files]

    @app.get("/api/npu/{stem}")
    def get_npu(stem: str) -> dict:
        if not _IMAGE_RE.match(stem) or ".." in stem:
            raise ApiError(404, "npu.report_unknown", stem=stem)
        path = rdir / f"{stem}.npu.json"
        if not path.is_file():
            raise ApiError(404, "npu.report_unknown", stem=stem)
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except ValueError as e:
            raise ApiError(422, "npu.report_unreadable", error=e) from e

    def _guide_variants(path: Path) -> dict[str, Path]:
        """Langues disponibles d'un guide : `X.md` (fr, référence), `X.en.md`, `X.zh.md`."""
        v = {"fr": path} if path.is_file() else {}
        for lg in ("en", "zh"):
            q = path.with_name(f"{path.stem}.{lg}.md")
            if q.is_file():
                v[lg] = q
        return v

    @app.get("/api/guide")
    def guide_list() -> list[dict]:
        return [{"id": k, "title": t, "title_code": f"guide.title.{k}", "available": p.is_file(), "langs": list(_guide_variants(p))}
                for k, (p, t) in GUIDES.items()]

    @app.get("/api/guide/{guide_id}")
    def guide_get(guide_id: str, lang: str = "fr") -> dict:
        ent = GUIDES.get(guide_id)
        if ent is None or not ent[0].is_file():
            raise ApiError(404, "guide.unknown", id=guide_id)
        variants = _guide_variants(ent[0])
        served = lang if lang in variants else "fr"  # repli sur le français si la langue n'existe pas
        title = i18n.t(f"guide.title.{guide_id}", served) if served != "fr" else ent[1]
        title = ent[1] if title.startswith("guide.title.") else title
        return {"id": guide_id, "title": title, "title_code": f"guide.title.{guide_id}", "lang": served, "markdown": variants[served].read_text(encoding="utf-8")}

    @app.get("/api/i18n")
    def i18n_catalog(lang: str | None = None) -> dict:
        """Catalogues des codes serveur (erreurs, constats, limites, événements) : `?lang=` n'en garde qu'une."""
        if lang is not None and lang not in i18n.LANGS:
            raise ApiError(422, "generic.detail", msg=f"lang : {'|'.join(i18n.LANGS)}")
        return {"langs": [lang] if lang else list(i18n.LANGS),
                "catalog": {lg: i18n.CATALOG[lg] for lg in ([lang] if lang else i18n.LANGS)}}

    @app.get("/api/examples")
    def get_examples() -> list[dict]:
        return list_examples()

    def _prog_elf(stem: str) -> Path | None:
        """ELF d'un programme : `<stem>.elf` (importé) sinon l'ELF compilé sous `<stem>/out/`."""
        if _read_link(stem) is not None:
            return _link_target(stem)
        top = UPLOAD_DIR / f"{stem}.elf"
        if top.is_file():
            return top
        out = UPLOAD_DIR / stem / "out"
        if out.is_dir():
            elfs = [p for p in out.rglob(f"{stem}.elf") if p.is_file()]
            if elfs:
                return max(elfs, key=lambda p: p.stat().st_mtime)
        return None

    def _prog_stem(name: str) -> str:
        if not _IMAGE_RE.match(name) or name.startswith(".") or ".." in name:
            raise ApiError(400, "program.invalid_name", name=name)
        return name

    def _core_cached(elf: Path) -> str | None:
        key = str(elf)
        mt = elf.stat().st_mtime
        hit = _core_cache.get(key)
        if hit and hit[0] == mt:
            return hit[1]
        try:
            from . import sim
            core = sim.assign_core(elf)[0]
        except Exception:
            core = _deduce_core(elf)
        _core_cache[key] = (mt, core)
        return core

    @app.get("/api/programs")
    def list_programs() -> list[dict]:
        if not UPLOAD_DIR.is_dir():
            return []
        links = set(_link_stems())
        stems = {p.stem for p in UPLOAD_DIR.glob("*.elf")} | {p.stem for p in UPLOAD_DIR.glob("*.c")} | links
        out = []
        for stem in stems:
            if not _IMAGE_RE.match(stem):
                continue
            if stem in links:
                out.append(_link_entry(stem))
                continue
            elf = _prog_elf(stem)
            if elf is None:
                continue  # source sans ELF (compilation échouée) : non exposé
            has_src = (UPLOAD_DIR / f"{stem}.c").is_file()
            out.append({"id": f"uploads/{stem}", "name": stem, "elf": _shown(elf),
                        "core_guess": _core_cached(elf), "origin": "compiled" if has_src else "imported",
                        "has_source": has_src, "mtime": elf.stat().st_mtime})
        return sorted(out, key=lambda d: d["mtime"], reverse=True)

    def _link_entry(stem: str) -> dict:
        d = _read_link(stem) or {}
        elf = _link_target(stem)
        return {"id": f"uploads/{stem}", "name": stem, "elf": _shown(elf) if elf else d.get("path"),
                "core_guess": _core_cached(elf) if elf else None, "origin": "linked",
                "has_source": False, "mtime": elf.stat().st_mtime if elf else 0.0,
                "link_path": d.get("path"), "exists": elf is not None}

    @app.post("/api/links")
    def create_link(body: LinkBody) -> dict:
        lp = Path(body.path)
        if not lp.is_absolute():
            raise ApiError(422, "path.absolute_expected")
        if not lp.exists():
            raise ApiError(404, "path.not_found", path=body.path)
        if lp.is_dir():
            kind, elf = "dir", _newest_elf(lp)
            default = lp.name
        else:
            kind, elf = "file", (lp if lp.suffix.lower() in ELF_EXTS and _is_elf_file(lp) else None)
            default = lp.stem
        if elf is None:
            raise ApiError(422, "import.no_elf_dir" if kind == "dir" else "import.no_elf_file")
        name = re.sub(r"[^A-Za-z0-9_.-]", "_", body.name or default).strip("._") or _anon_name()
        lp = lp.resolve()
        existing = _read_link(name)
        if (existing is not None and Path(existing["path"]) != lp) or (
                existing is None and any((UPLOAD_DIR / f"{name}{s}").exists() for s in (".elf", ".c"))):
            raise ApiError(409, "program.name_taken", name=name)
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        _link_file(name).write_text(json.dumps({"path": str(lp), "kind": kind}, indent=2), encoding="utf-8")
        return _link_entry(name)

    def _preset(stem: str) -> dict:
        elf = _prog_elf(stem)
        if elf is None:
            raise ApiError(404, "program.unknown", name=stem)
        proj = _read_project(elf)
        if proj is not None:
            pj, d = proj
            core = d.get("core") if d.get("core") in ("m55_hp", "m55_he") else None
            return {"source": "project", "path": str(pj), "core": core, "options": _project_options(pj, d)}
        auto = _auto_preset(elf)
        if auto:
            return {"source": "auto", "path": None, "core": "m55_hp", "options": auto}
        return {"source": None, "path": None, "core": None, "options": {}}

    @app.get("/api/programs/{name}/preset")
    def get_preset(name: str) -> dict:
        return _preset(_prog_stem(name))

    @app.post("/api/programs/{name}/preset/save")
    def save_preset(name: str, body: PresetSaveBody) -> dict:
        import shutil
        stem = _prog_stem(name)
        if _read_link(stem) is None:
            raise ApiError(409, "program.not_linked", name=name)
        elf = _link_target(stem)
        if elf is None:
            raise ApiError(404, "link.missing", name=name)
        if body.core not in (None, "m55_hp", "m55_he"):
            raise ApiError(422, "core.invalid", core=body.core)
        found = _read_project(elf)
        pj = found[0] if found else _project_root(elf) / PROJECT_JSON
        data = dict(found[1]) if found else {}
        opts = dict(data["options"]) if isinstance(data.get("options"), dict) else {}
        saved = _saved_simopts(stem)
        ci = saved.get("camera_image")
        if ci:  # nom de build/uploads/camera/ -> copie à côté du json, chemin relatif
            src = CAMERA_DIR / ci if (CAMERA_DIR / ci).is_file() else CAMERA_DIR / f"{ci}.npy"
            if src.is_file():
                dst = pj.parent / "e7twin_camera" / src.name
                dst.parent.mkdir(exist_ok=True)
                shutil.copyfile(src, dst)
                saved["camera_image"] = f"e7twin_camera/{src.name}"
            else:
                saved.pop("camera_image")
        opts.update(saved)
        data["options"] = opts
        if body.core:
            data["core"] = body.core
        pj.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return {"path": str(pj)}

    @app.get("/api/programs/{name}/source")
    def program_source(name: str) -> Response:
        src = UPLOAD_DIR / f"{_prog_stem(name)}.c"
        if not src.is_file():
            raise ApiError(404, "source.none", name=name)
        return Response(src.read_text(encoding="utf-8", errors="replace"), media_type="text/plain; charset=utf-8")

    def _simopts_path(stem: str) -> Path:
        return UPLOAD_DIR / f"{stem}.simopts.json"

    def _saved_simopts(stem: str | None) -> dict:
        if not stem:
            return {}
        p = _simopts_path(stem)
        try:
            d = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
        except (OSError, ValueError):
            return {}
        return {k: d[k] for k in _SIMOPT_KEYS if isinstance(d, dict) and k in d}

    def _program_of_path(lp: Path) -> str | None:
        """Nom du programme de build/uploads/ auquel correspond ce chemin d'ELF, sinon None."""
        try:
            full = (ROOT / lp if not lp.is_absolute() else lp).resolve()
        except OSError:
            return None
        for ls in _link_stems():  # programme lié : l'ELF courant du lien
            tgt = _link_target(ls)
            if tgt is not None and tgt.resolve() == full:
                return ls
        try:
            rel = full.relative_to(UPLOAD_DIR.resolve())
        except ValueError:
            return None
        parts = rel.parts
        if len(parts) == 1 and full.suffix == ".elf":
            return full.stem
        if len(parts) >= 3 and parts[1] == "out" and full.suffix == ".elf":
            return parts[0]
        return None

    @app.get("/api/programs/{name}/simopts")
    def get_simopts(name: str) -> dict:
        stem = _prog_stem(name)
        if _prog_elf(stem) is None:
            raise ApiError(404, "program.unknown", name=name)
        return _saved_simopts(stem)

    @app.put("/api/programs/{name}/simopts")
    def put_simopts(name: str, body: SimOptsBody) -> dict:
        stem = _prog_stem(name)
        if _prog_elf(stem) is None:
            raise ApiError(404, "program.unknown", name=name)
        data = body.model_dump(exclude_unset=True)
        ci = data.get("camera_image")
        if ci and not _IMAGE_RE.match(ci) and not str(ci).startswith(("build/", "build\\")):
            raise ApiError(422, "camera.invalid", value=ci)
        _simopts_path(stem).write_text(json.dumps(data, indent=2), encoding="utf-8")
        return data

    @app.delete("/api/programs/{name}")
    def delete_program(name: str) -> dict:
        import shutil
        stem = _prog_stem(name)
        if _read_link(stem) is not None:  # lien : seul le .link.json (et les simopts) disparaît, jamais le fichier externe
            tgt = _link_target(stem)
            try:
                loaded = [Path(p).resolve() for p in (source.status().get("images") or {}).values()]
            except Exception:
                loaded = []
            if tgt is not None and tgt.resolve() in loaded:
                raise ApiError(409, "program.loaded", stem=stem)
            _link_file(stem).unlink(missing_ok=True)
            _simopts_path(stem).unlink(missing_ok=True)
            return {"ok": True}
        files = [UPLOAD_DIR / f"{stem}{s}" for s in (".elf", ".c", ".map")]
        workdir = UPLOAD_DIR / stem
        if not any(f.is_file() for f in files) and not workdir.is_dir():
            raise ApiError(404, "program.unknown", name=name)
        if stem in _building:
            raise ApiError(409, "program.building", stem=stem)
        root = UPLOAD_DIR.resolve()
        try:
            loaded = [Path(p).resolve() for p in (source.status().get("images") or {}).values()]
        except Exception:
            loaded = []
        for p in loaded:
            if p == (root / f"{stem}.elf") or (root / stem) in p.parents:
                raise ApiError(409, "program.loaded", stem=stem)
        for f in files + [_simopts_path(stem)]:
            f.unlink(missing_ok=True)
        if workdir.is_dir() and workdir.resolve().parent == root:
            shutil.rmtree(workdir, ignore_errors=True)
        return {"ok": True}

    def _example_projects(name: str) -> tuple[dict, list[str]]:
        ex = next((e for e in list_examples() if e["name"] == name), None)
        if ex is None:
            raise ApiError(404, "example.unknown", name=name)
        import importlib.util
        spec = importlib.util.spec_from_file_location("_e7_build_all", SRC_EXAMPLES_DIR / "build_all.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        known = set(mod.PROJECTS)
        if name in known:
            projects = [name]
        else:
            projects = [f"{name}_{c[-2:]}" for c in ex["cores"]]
        missing = [p for p in projects if p not in known]
        if not projects or missing:
            raise ApiError(404, "example.projects_missing", missing=missing or [name])
        return ex, projects

    @app.post("/api/examples/{name}/build")
    async def build_example(name: str) -> dict:
        ex, projects = _example_projects(name)
        key = f"example:{name}"
        if key in _building:
            raise ApiError(409, "example.build_running", name=name)
        _building.add(key)
        try:
            code, log = await run_in_threadpool(_run_build_all, projects)
        finally:
            _building.discard(key)
        fresh = next((e for e in list_examples() if e["name"] == name), ex)
        present = all((EXAMPLES_DIR / f"{p}.elf").is_file() for p in projects)
        return {"ok": code == 0 and present, "name": name, "projects": projects,
                "log_tail": "\n".join(log.splitlines()[-40:]), "example": fresh}

    def _tests() -> list[dict]:
        return [e for e in list_examples() if e["name"].startswith("parity_")]

    @app.get("/api/tests")
    def list_tests() -> list[dict]:
        return _tests()

    @app.post("/api/tests/{name}/run")
    async def run_test(name: str) -> dict:
        t = next((e for e in _tests() if e["name"] == name), None)
        if t is None:
            raise ApiError(404, "test.unknown", name=name)
        if not t["elfs"]:
            raise ApiError(409, "test.not_built", name=name)
        key = f"test:{name}"
        if key in _building:
            raise ApiError(409, "test.running", name=name)
        core = "m55_hp" if "m55_hp" in t["elfs"] else next(iter(t["elfs"]))
        elf = ROOT / t["elfs"][core]
        _building.add(key)
        try:
            res = await run_in_threadpool(_run_test_elf, elf, core)
            cmd = await run_in_threadpool(_board_cmd, elf)
        except Exception as e:
            from . import sim
            if isinstance(e, sim.SimError) and "Renode introuvable" in str(e):
                raise _api_err(503, e) from e
            raise ApiError(500, "test.run_failed", error=e) from e
        finally:
            _building.discard(key)
        return {"ok": res["ok"], "name": name, "elf": _shown(elf), "core": core, "sig": res["sig"],
                "score": res["score"], "uart": res["uart"], "duration_s": res["duration_s"], "board_cmd": cmd}

    @app.post("/api/upload")
    async def upload(request: Request, name: str = "") -> dict:
        stem = re.sub(r"[^A-Za-z0-9_.-]", "_", Path(name.replace("\\", "/")).name)
        for ext in ELF_EXTS:
            if stem.lower().endswith(ext):
                stem = stem[: -len(ext)]
                break
        stem = stem.strip("._") or _anon_name()
        too_big = ApiError(400, "upload.too_large", max_mb=MAX_UPLOAD // (1024 * 1024))
        if int(request.headers.get("content-length") or 0) > MAX_UPLOAD:
            raise too_big
        data = b""
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_UPLOAD:
                raise too_big
        err = _check_elf_header(data)
        if err:
            raise ApiError(400, err[0], **err[1])
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        path = UPLOAD_DIR / f"{stem}.elf"
        path.write_bytes(data)
        try:
            from . import sim
            core = sim.assign_core(path)[0]
        except Exception:
            core = _deduce_core(path)
        return {"id": f"uploads/{stem}", "name": stem, "elf": _shown(path), "core_guess": core}

    @app.get("/api/camera")
    def list_camera() -> list[dict]:
        out: list[dict] = []
        if not CAMERA_DIR.is_dir():
            return out
        from . import sim
        for p in sorted(CAMERA_DIR.glob("*.npy"), key=lambda q: q.stem):
            try:
                w, h, _ = sim.load_camera_image(p)
            except Exception:
                continue
            out.append({"name": p.stem, "width": w, "height": h})
        return out

    @app.post("/api/camera")
    async def upload_camera(request: Request, name: str = "") -> dict:
        stem = re.sub(r"[^A-Za-z0-9_.-]", "_", Path(name.replace("\\", "/")).name)
        stem = stem[:-4] if stem.lower().endswith(".npy") else stem
        stem = stem.strip("._") or _anon_name()
        too_big = ApiError(400, "upload.too_large", max_mb=MAX_CAMERA // (1024 * 1024))
        if int(request.headers.get("content-length") or 0) > MAX_CAMERA:
            raise too_big
        data = b""
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_CAMERA:
                raise too_big
        if not data.startswith(b"\x93NUMPY"):
            raise ApiError(400, "camera.npy_expected")
        CAMERA_DIR.mkdir(parents=True, exist_ok=True)
        path = CAMERA_DIR / f"{stem}.npy"
        path.write_bytes(data)
        try:
            from . import sim
            w, h, _ = sim.load_camera_image(path)
        except Exception as e:
            path.unlink(missing_ok=True)
            raise ApiError(400, "camera.refused", error=e) from e
        return {"name": stem, "path": _shown(path), "width": w, "height": h}

    @app.post("/api/build/source")
    async def build_source_route(request: Request, core: str = "", name: str = "") -> dict:
        from . import build as build_mod
        if core not in ("m55_hp", "m55_he"):
            raise ApiError(400, "core.invalid_hp_he", core=core)
        data = b""
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_SOURCE:
                raise ApiError(400, "source.too_big", max_kb=MAX_SOURCE // 1024)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as e:
            raise ApiError(400, "source.not_utf8") from e
        if not text.strip():
            raise ApiError(400, "source.empty")
        stem = build_mod.sanitize_name(name, default=_anon_name())
        if stem in _building:
            raise ApiError(409, "compile.running", stem=stem)
        _building.add(stem)  # boucle asyncio mono-thread : test + ajout atomiques
        try:
            UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
            src = UPLOAD_DIR / f"{stem}.c"
            src.write_text(text, encoding="utf-8", newline="\n")
            res = await run_in_threadpool(build_mod.build_source, src, core, stem, UPLOAD_DIR)
        finally:
            _building.discard(stem)
        res = dict(res)
        res["name"] = stem
        if res.get("ok") and res.get("elf"):
            try:
                from . import sim
                res["core_guess"] = sim.assign_core(res["elf"])[0]
            except Exception:
                res["core_guess"] = core
        return res

    @app.post("/api/check/run")
    def check_run(body: CheckRunBody) -> dict:
        elf = _under(body.elf, ROOT / "build")
        if not elf.is_file():
            raise ApiError(404, "elf.not_found", elf=body.elf)
        npu = None
        if body.npu_report:
            npu = _under(body.npu_report, rdir)
            if not npu.is_file():
                raise ApiError(404, "npu.report_not_found", report=body.npu_report)
        from . import check, report as report_mod
        try:
            rep = check.run(elf, body.core, npu_report=npu)
        except KeyError as e:
            raise ApiError(404, "core.unknown", core=body.core) from e
        except ValueError as e:
            raise _api_err(422, e) from e
        _, html = report_mod.write(rep, rdir)
        shown = _shown(html)
        return {**rep.to_dict(), "report_html": shown, "report_url": f"/api/report/{html.name}"}

    @app.get("/api/report/{name}")
    def get_report(name: str) -> FileResponse:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+\.check\.(html|json)", name) or ".." in name:
            raise ApiError(404, "report.unknown", name=name)
        path = rdir / name
        if not path.is_file():
            raise ApiError(404, "report.unknown", name=name)
        return FileResponse(path, media_type="text/html" if name.endswith(".html") else "application/json")

    @app.get("/api/uart")
    def get_uart(n: int = UART_HISTORY) -> dict:
        n = max(0, min(n, UART_HISTORY))
        return {"n": n, "uarts": {u: list(h)[-n:] if n else [] for u, h in hub.uart_hist.items()}}

    @app.get("/api/sim/status")
    def sim_status() -> dict:
        return source.status()

    @app.post("/api/sim/speed")
    def sim_speed(body: SpeedBody) -> dict:
        fn = getattr(source, "set_speed", None)
        try:
            if fn is None:
                raise RuntimeError("vitesse non supportée")
            fn(body.accelerated)
        except RuntimeError as e:
            raise _api_err(409, e) from e
        hub.publish(hub.status_msg())
        return source.status()

    @app.post("/api/camera/image")
    async def camera_image(request: Request, name: str = "", w: int = CAMERA_SIZE, h: int = CAMERA_SIZE) -> dict:
        if not (2 <= w <= CAMERA_SIZE and 2 <= h <= CAMERA_SIZE and w % 2 == 0 and h % 2 == 0):
            raise ApiError(422, "camera.size_invalid", max=CAMERA_SIZE)
        stem = re.sub(r"[^A-Za-z0-9_.-]", "_", Path(name.replace("\\", "/")).name)
        stem = stem[:-4] if stem.lower().endswith(".npy") else stem
        stem = stem.strip("._") or _anon_name()
        raw = await request.body()
        if len(raw) != w * h * 3:
            raise ApiError(422, "camera.body_size", n=len(raw), expected=w * h * 3)
        bayer = to_bayer_grbg(np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 3), mirror=True)
        CAMERA_DIR.mkdir(parents=True, exist_ok=True)
        path = CAMERA_DIR / f"{stem}.npy"
        np.save(path, bayer)
        return {"name": stem, "path": _shown(path), "width": w, "height": h}

    _cam_seq = [0]

    @app.post("/api/camera/live")
    async def camera_live(request: Request, w: int = CAMERA_SIZE, h: int = CAMERA_SIZE) -> dict:
        if not (2 <= w <= CAMERA_SIZE and 2 <= h <= CAMERA_SIZE and w % 2 == 0 and h % 2 == 0):
            raise ApiError(422, "camera.size_invalid", max=CAMERA_SIZE)
        raw = await request.body()
        if len(raw) != w * h * 3:
            raise ApiError(422, "camera.body_size", n=len(raw), expected=w * h * 3)
        fn = getattr(source, "set_camera_frame", None)
        if fn is None:
            raise ApiError(409, "sim.not_loaded")
        bayer = to_bayer_grbg(np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 3), mirror=True)
        try:
            await run_in_threadpool(fn, w, h, bayer.tobytes())
        except RuntimeError as e:
            raise _api_err(409, e) from e
        except ValueError as e:
            raise _api_err(422, e) from e
        _cam_seq[0] += 1
        return {"ok": True, "seq": _cam_seq[0]}

    def _layered_options(prog: str) -> dict:
        """Options par défaut d'un programme : simopts enregistrés > e7twin.json > préréglage auto (par clé).
        L'image caméra d'un e7twin.json est copiée dans build/uploads/camera/ (`<prog>__<fichier>`) et renvoyée par nom."""
        import shutil
        out: dict = {}
        elf = _prog_elf(prog)
        if elf is not None:
            out.update(_auto_preset(elf))
            proj = _read_project(elf)
            if proj is not None:
                pj, d = proj
                po = _project_options(pj, d)
                ci = po.get("camera_image")
                if ci:
                    cp = Path(ci) if Path(ci).is_absolute() else pj.parent / ci
                    fname = re.sub(r"[^A-Za-z0-9_.-]", "_", f"{prog}__{cp.name}")
                    CAMERA_DIR.mkdir(parents=True, exist_ok=True)
                    dst = CAMERA_DIR / fname
                    if not dst.is_file() or dst.stat().st_mtime < cp.stat().st_mtime:
                        shutil.copyfile(cp, dst)
                    po["camera_image"] = fname
                out.update(po)
        out.update(_saved_simopts(prog))
        return out

    @app.post("/api/sim/load")
    def sim_load(body: LoadBody) -> dict:
        # Champ omis = valeur actuelle conservée ; champ présent = remplace ("" / false / null efface)
        opts = {k: getattr(body, k) for k in ("se_mock", "uart_tx_bypass", "console_uart", "stub_fn")
                if k in body.model_fields_set}
        lp = Path(body.path)
        given = body.model_fields_set
        camera = body.camera_image
        if not any(k in given for k in _SIMOPT_KEYS):
            prog = _program_of_path(lp)
            saved: dict = {}
            if prog:
                saved = _layered_options(prog)
            if saved:  # aucune option dans la requête : options mémorisées du programme
                opts = {k: saved[k] for k in ("se_mock", "uart_tx_bypass", "console_uart", "stub_fn") if k in saved}
                given = given | set(saved)
                camera = saved.get("camera_image")
        if "camera_image" in given and not camera:
            opts["camera_image"] = ""
        if camera:
            ci = camera
            cand = CAMERA_DIR / ci if _IMAGE_RE.match(ci) else None
            if cand is None or not cand.is_file():
                cand = CAMERA_DIR / f"{ci}.npy" if _IMAGE_RE.match(ci) else None
            cam = cand if cand is not None and cand.is_file() else _under(ci, ROOT / "build")
            if not cam.is_file():
                raise ApiError(404, "camera.image_not_found", name=ci)
            opts["camera_image"] = str(cam)
        try:
            kw = {"options": opts} if opts and hasattr(source, "session_opts") else {}
            source.load(body.core, str(ROOT / lp if not lp.is_absolute() and (ROOT / lp).exists() else lp), **kw)
        except KeyError as e:
            raise ApiError(404, "core.unknown", core=body.core) from e
        except ValueError as e:
            raise _api_err(422, e) from e
        hub.rec.reset()  # nouvelle image : le récap repart de zéro
        return {"ok": True}

    @app.post("/api/sim/{action}")
    def sim_action(action: str) -> dict:
        fn = {"start": source.start, "pause": source.pause, "reset": source.reset}.get(action)
        if fn is None:
            raise ApiError(404, "sim.action_unknown", action=action)
        try:
            fn()
        except RuntimeError as e:  # ex. sim.SimError : aucune image chargée
            raise _api_err(409, e) from e
        if action == "reset":
            hub.uart_hist.clear()
            hub.rec.reset()
        hub.publish(hub.status_msg())
        hub._last_state = source.status().get("state")
        return source.status()

    def _fb() -> dict | None:
        fn = getattr(source, "framebuffer", None)
        return fn() if fn else None

    @app.get("/api/display")
    def get_display() -> dict:
        fb = _fb()
        if not fb:
            return {"enabled": False, "width": None, "height": None, "format": None, "address": None}
        return {"enabled": True, "width": fb["width"], "height": fb["height"],
                "format": fb["format"], "address": fb.get("address")}

    @app.get("/api/display.png")
    def get_display_png() -> Response:
        from .framebuffer import to_png
        fb = _fb()
        if not fb:
            raise ApiError(404, "screen.inactive")
        return Response(to_png(fb), media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.post("/api/recap")
    async def make_recap() -> dict:
        st = source.status()
        if not st.get("images"):
            raise ApiError(409, "sim.not_loaded")
        if st.get("state") != "paused":
            raise ApiError(409, "recap.not_paused", state=st.get('state'))
        hub.rec._last_frame_wall = 0.0
        t = hub.rec.samples[-1]["t_virtual_s"] if hub.rec.samples else 0.0
        await run_in_threadpool(hub.rec.maybe_frame, source, t)  # image finale (si l'écran a changé)
        opts = dict(getattr(source, "_session_opts_used", None) or getattr(source, "session_opts", None) or {})
        return await run_in_threadpool(recap_mod.write_recap, hub.rec, board_mod.load(), st, opts, cdir)

    def _recap(rid: str) -> Path:
        d = recap_mod.recap_dir(cdir, rid)
        if d is None:
            raise ApiError(404, "recap.unknown", id=rid)
        return d

    @app.get("/api/recaps")
    def list_recaps() -> list[dict]:
        return recap_mod.list_recaps(cdir)

    @app.get("/api/recaps/{rid}")
    def get_recap(rid: str) -> dict:
        d = _recap(rid)
        return {"recap": json.loads((d / "recap.json").read_text(encoding="utf-8")),
                "summary": json.loads((d / "summary.json").read_text(encoding="utf-8"))}

    @app.get("/api/recaps/{rid}/data")
    def get_recap_data(rid: str) -> dict:
        d = _recap(rid)
        return {k: recap_mod.read_jsonl(d / f"{k}.jsonl") for k in ("samples", "uart", "events", "npu")} | {
            "frames": sorted(p.name for p in (d / "frames").glob("*.png")) if (d / "frames").is_dir() else []}

    @app.get("/api/recaps/{rid}/frames/{name}")
    def get_recap_frame(rid: str, name: str) -> Response:
        d = _recap(rid)
        if not recap_mod.FRAME_RE.match(name):
            raise ApiError(404, "image.unknown_short")
        p = d / "frames" / name
        if not p.is_file():
            raise ApiError(404, "image.unknown_short")
        return Response(p.read_bytes(), media_type="image/png")

    @app.get("/api/profile/{core}")
    def get_profile(core: str) -> dict:
        try:
            return source.profile(core)
        except KeyError as e:
            raise ApiError(404, "core.unknown", core=core) from e
        except ValueError as e:
            raise _api_err(422, e) from e

    @app.websocket("/ws")
    async def ws(websocket: WebSocket) -> None:
        await websocket.accept()
        q: asyncio.Queue = asyncio.Queue(maxsize=1000)
        hub.clients.add(q)
        try:
            await websocket.send_json(hub.status_msg())
            for hist in list(hub.uart_hist.values()):  # historique UART, rejoué comme des messages `uart`
                for line in list(hist):
                    await websocket.send_json({"type": "uart", **line})
            while True:
                # on écoute aussi le client : fermeture de l'onglet ou arrêt d'uvicorn (frame close) = sortie propre
                get = asyncio.ensure_future(q.get())
                recv = asyncio.ensure_future(websocket.receive())
                try:
                    done, _ = await asyncio.wait({get, recv}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for t in (get, recv):
                        if not t.done():
                            t.cancel()
                if recv in done:
                    if recv.result().get("type") == "websocket.disconnect":
                        break
                    if get not in done:
                        continue
                await websocket.send_json(get.result())
        except (WebSocketDisconnect, RuntimeError, asyncio.CancelledError):
            pass
        finally:
            hub.clients.discard(q)

    @app.post("/api/shutdown")
    async def shutdown(request: Request) -> dict:
        host = request.client.host if request.client else ""
        if host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            raise ApiError(403, "shutdown.local_only")
        srv = getattr(app.state, "server", None)  # posé par main() ; absent avec create_app seul
        if srv is not None:
            asyncio.get_running_loop().call_later(0.5, setattr, srv, "should_exit", True)
        return {"ok": True}

    if WEB_DIR.is_dir():
        app.mount("/", _NoCacheStatic(directory=WEB_DIR, html=True), name="web")
    return app


def main(host: str = "127.0.0.1", port: int = 8000, fake: bool = True,
         hp: str | None = None, he: str | None = None, uart_tx_bypass: str | None = None,
         console_uart: str | None = None, se_mock: bool = False, camera_image: str | None = None,
         stub_fn: str | None = None) -> int:
    """Lance le serveur. `fake=False` : simulation Renode (SimSource), avec `hp` / `he` chargés au démarrage.
    Codes : 0 normal, 2 erreur d'environnement ou d'image."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    source: MetricsSource
    if fake:
        source = FakeSource()
        source.start()
    else:
        try:
            from .simsource import SimSource
            from . import sim
        except ImportError as e:
            print(f"e7twin serve : simulation Renode indisponible ({e}) ; utiliser --fake.", file=sys.stderr)
            return 2
        source = SimSource(session_opts={"se_mock": se_mock, "uart_tx_bypass": uart_tx_bypass,
                                         "console_uart": console_uart, "stub_fn": stub_fn,
                                         "camera_image": camera_image})
        try:
            for core, p in (("m55_hp", hp), ("m55_he", he)):
                if p:
                    source.load(core, p)
            if hp or he:
                source.start()
        except (sim.SimError, ValueError, RuntimeError, KeyError, OSError) as e:
            print(f"e7twin serve : {e}", file=sys.stderr)
            source.close()
            return 2
    import uvicorn
    try:
        app = create_app(source)
        server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="info",
                                               timeout_graceful_shutdown=3))
        app.state.server = server
        try:
            server.run()
        except KeyboardInterrupt:  # Ctrl+C : uvicorn a déjà arrêté proprement, le signal est ré-émis à la sortie
            pass
    finally:
        close = getattr(source, "close", None)
        if close:
            close()
    return 0
