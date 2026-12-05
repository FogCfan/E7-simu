"""Récap d'une simulation (agent 05) : enregistreur + analyse + écriture du dossier `recaps/<prog>_<date>/`.

Contrat : docs/INTERFACES.md § « Récap ».

Coût : l'enregistreur ne fait qu'ajouter à des listes (appelé par le tick du hub, déjà en train de drainer la source).
Les images d'écran sont l'exception : `maybe_frame` (à appeler hors boucle d'événements) lit `framebuffer()` au plus une
fois par seconde **simulée** et au plus toutes les `FRAME_MIN_REAL_S` secondes réelles (la lecture met la simulation en
pause 140-380 ms), et ne garde l'image que si son contenu a changé (CRC32). Les pixels sont gardés compressés (zlib 1) ;
le PNG n'est encodé qu'à l'écriture du récap.

Règles des constats (`summary.json["constats"]`) — toutes les valeurs viennent de la carte YAML et des mesures :
  bloquant    pile : (watermark - statique) / (taille de région - statique) > STACK_BLOCK_PCT
  bloquant    région mémoire : pic utilisé / taille >= MEM_BLOCK_PCT
  bloquant    événement `fault` (HardFault, MemManage, BusFault, UsageFault…)
  ameliorable pile > STACK_WARN_PCT ; région >= MEM_WARN_PCT
  ameliorable cœur saturé : charge > SATURATED_PCT sur >= SATURATED_SHARE du temps (au moins MIN_SAMPLES échantillons)
  ameliorable accès non mappés (événements `unmapped`)
  non_utilise cœur exécutable sans image, ou image chargée mais charge max < IDLE_MAX_PCT
  non_utilise régions mémoire visibles d'un cœur chargé, sans aucun octet statique ni pile : UN seul constat
              `memoire:non_utilise` (champ `regions` = liste, valeur = nombre, unite "regions")
  non_utilise NPU d'un cœur chargé, source qui remonte les jobs (npu_tracked) mais zéro job au total ;
              dès qu'un job existe, jamais de constat « non utilisé » pour le NPU. Aucun constat informatif NPU
              (pas de règle documentée) ; pas de « part occupée » (durée virtuelle des jobs non fidèle).
Chaque constat porte `unite` ("%", "s", "acces", "regions", "jobs" ou null) ; `valeur` reste numérique ou null.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import zlib
from pathlib import Path
from typing import Any

from . import board as board_mod

MAX_SAMPLES = 200_000   # 2 Hz -> ~28 h de simulation réelle ; au-delà l'enregistrement s'arrête (drapeau `truncated`)
MAX_UART = 200_000
MAX_EVENTS = 100_000
MAX_NPU = 100_000
MAX_FRAMES = 300
FRAME_PERIOD_VIRTUAL_S = 1.0
FRAME_MIN_REAL_S = 2.0

STACK_BLOCK_PCT = 90.0
STACK_WARN_PCT = 75.0
MEM_BLOCK_PCT = 95.0
MEM_WARN_PCT = 80.0
SATURATED_PCT = 95.0
SATURATED_SHARE = 0.9
MIN_SAMPLES = 5
IDLE_MAX_PCT = 1.0

RECAP_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
FRAME_RE = re.compile(r"^[0-9]+\.png$")


class Recorder:
    """Historique complet depuis le dernier `reset()` (chargement d'image ou remise à zéro)."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.samples: list[dict] = []
        self.uart: list[dict] = []
        self.events: list[dict] = []
        self.npu: list[dict] = []
        self.frames: list[tuple[float, int, int, str, int, bytes]] = []  # (t, w, h, fmt, pitch, zlib(data))
        self.truncated: list[str] = []
        self.npu_tracked = False  # la source expose les jobs NPU (0 job = vraiment aucun job)
        self._t_wall0: float | None = None
        self._t_wall1: float = 0.0
        self._next_frame_t = 0.0
        self._last_frame_wall = 0.0
        self._last_crc: int | None = None

    # -- alimentation (tick du hub) -----------------------------------------------------------------
    def add_sample(self, d: dict) -> None:
        t = float(d.get("t_virtual_s", 0.0))
        if self.samples and t < self.samples[-1]["t_virtual_s"] - 1e-9:
            self.reset()  # temps virtuel qui recule : nouvelle exécution
        if len(self.samples) >= MAX_SAMPLES:
            if "samples" not in self.truncated:
                self.truncated.append("samples")
            return
        now = time.monotonic()
        if self._t_wall0 is None:
            self._t_wall0 = now
        self._t_wall1 = now
        self.samples.append(d)

    def _extend(self, dst: list, items: list, cap: int, name: str) -> None:
        room = cap - len(dst)
        if len(items) > room and name not in self.truncated:
            self.truncated.append(name)
        if room > 0:
            dst.extend(items[:room])

    def add_uart(self, lines: list[dict]) -> None:
        self._extend(self.uart, lines, MAX_UART, "uart")

    def add_events(self, evs: list[dict]) -> None:
        self._extend(self.events, evs, MAX_EVENTS, "events")

    def add_npu(self, jobs: list[dict]) -> None:
        self._extend(self.npu, jobs, MAX_NPU, "npu")

    def frame_due(self, t_virtual: float, running: bool) -> bool:
        return (running and len(self.frames) < MAX_FRAMES and t_virtual >= self._next_frame_t
                and time.monotonic() - self._last_frame_wall >= FRAME_MIN_REAL_S)

    def maybe_frame(self, source: Any, t_virtual: float) -> bool:
        """Lit `source.framebuffer()` (cache de 200 ms respecté) ; garde l'image si elle a changé. Bloquant."""
        fn = getattr(source, "framebuffer", None)
        self._last_frame_wall = time.monotonic()
        self._next_frame_t = t_virtual + FRAME_PERIOD_VIRTUAL_S
        if fn is None:
            return False
        try:
            fb = fn()
        except Exception:
            return False
        if not fb:
            return False
        data = bytes(fb["data"])
        crc = zlib.crc32(data)
        if crc == self._last_crc:
            return False
        self._last_crc = crc
        self.frames.append((t_virtual, int(fb["width"]), int(fb["height"]), fb.get("format", "RGB565"),
                            int(fb.get("pitch") or int(fb["width"]) * 2), zlib.compress(data, 1)))
        return True

    @property
    def real_duration_s(self) -> float:
        return 0.0 if self._t_wall0 is None else round(self._t_wall1 - self._t_wall0, 3)


# ---------------------------------------------------------------------------------------------- analyse
def _p95(vals: list[float]) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    return s[min(len(s) - 1, int(0.95 * len(s) + 0.9999) - 1)]


def analyze(rec: Recorder, board: board_mod.Board, images: dict[str, str]) -> dict:
    samples = rec.samples
    duration = samples[-1]["t_virtual_s"] if samples else 0.0
    # poids de chaque échantillon = fenêtre de temps virtuel qu'il couvre
    weights: list[float] = []
    prev = 0.0
    for s in samples:
        weights.append(max(0.0, s["t_virtual_s"] - prev))
        prev = s["t_virtual_s"]
    wsum = sum(weights) or 1.0

    constats: list[dict] = []

    def add(niveau: str, sujet: str, detail: str, valeur: Any, unite: str | None = None, *, code: str = "",
            params: dict | None = None, **extra: Any) -> None:
        # `code` + `params` : l'interface traduit via le catalogue `i18n` ; `detail` (français) reste pour les anciens récaps
        constats.append({"niveau": niveau, "sujet": sujet, "detail": detail, "valeur": valeur, "unite": unite,
                         "code": code, "params": params or {}, **extra})

    unused_regions: list[str] = []

    cores_out: dict[str, dict] = {}
    for c in board.cores:
        if not c.executable:
            continue
        loads = [s["cores"][c.id]["load_pct"] for s in samples if c.id in s.get("cores", {})]
        wfis = [s["cores"][c.id]["wfi_pct"] for s in samples if c.id in s.get("cores", {})]
        has_img = c.id in images
        if loads:
            wl = sum(v * w for v, w in zip(loads, weights)) / wsum
            ww = sum(v * w for v, w in zip(wfis, weights)) / wsum
            cores_out[c.id] = {"image": has_img, "load_mean_pct": round(wl, 2), "load_max_pct": max(loads),
                               "load_p95_pct": _p95(loads), "wfi_mean_pct": round(ww, 2), "samples": len(loads)}
        else:
            cores_out[c.id] = {"image": has_img, "load_mean_pct": 0.0, "load_max_pct": 0.0, "load_p95_pct": 0.0,
                               "wfi_mean_pct": 100.0, "samples": 0}
        o = cores_out[c.id]
        if not has_img:
            add("non_utilise", f"coeur:{c.id}", "aucune image chargée sur ce cœur", None,
                code="recap.core.no_image")
        elif samples and o["load_max_pct"] < IDLE_MAX_PCT:
            add("non_utilise", f"coeur:{c.id}", f"image chargée mais charge max {o['load_max_pct']} % "
                f"(< {IDLE_MAX_PCT} %) : le cœur n'a pratiquement rien exécuté", o["load_max_pct"], "%",
                code="recap.core.idle", params={"max": o["load_max_pct"], "thr": IDLE_MAX_PCT})
        if has_img and len(loads) >= MIN_SAMPLES:
            share = sum(w for v, w in zip(loads, weights) if v > SATURATED_PCT) / wsum
            o["saturated_share"] = round(share, 3)
            if share >= SATURATED_SHARE:
                add("ameliorable", f"coeur:{c.id}", f"charge > {SATURATED_PCT} % pendant {share * 100:.0f} % du temps "
                    "(CPI = 1 : la charge réelle est au moins aussi haute) : pas de marge, envisager WFI, "
                    "un autre cœur ou le NPU", o["load_mean_pct"], "%",
                    code="recap.core.saturated", params={"thr": SATURATED_PCT, "share": round(share * 100)})

    # mémoire : pic sur toute la durée
    visible_loaded = {cid for cid in images}
    mem_out: dict[str, dict] = {}
    stack_out: dict[str, dict] = {}
    for r in board.memories:
        st_max = wm_max = stk_size = 0
        wm_seen = False
        for s in samples:
            m = s.get("memory", {}).get(r.name)
            if not m:
                continue
            st_max = max(st_max, m.get("static_bytes") or 0)
            stk_size = max(stk_size, m.get("stack_size_bytes") or 0)
            if m.get("watermark_bytes") is not None:
                wm_seen = True
                wm_max = max(wm_max, m["watermark_bytes"])
        peak = max(st_max, wm_max)
        pct = round(100.0 * peak / r.size, 2) if r.size else 0.0
        mem_out[r.name] = {"size": r.size, "static_bytes": st_max, "peak_bytes": peak, "peak_pct": pct,
                           "alias_of": r.alias_of}
        if wm_seen and not r.alias_of:  # un alias partage la pile de sa région d'origine : ne pas compter deux fois
            # espace de pile réel (__StackLimit..SP initial) si connu, sinon taille de région - statique
            avail = max(1, stk_size if stk_size else r.size - st_max)
            used = max(0, wm_max - st_max)
            spct = round(100.0 * used / avail, 2)
            stack_out[r.name] = {"watermark_bytes": used, "available_bytes": avail, "pct": spct}
            if spct > STACK_BLOCK_PCT:
                add("bloquant", f"pile:{r.name}", f"pile à {spct} % de l'espace libre de {r.name} "
                    f"(> {STACK_BLOCK_PCT} %) : risque de débordement", spct, "%",
                    code="recap.stack.block", params={"pct": spct, "region": r.name, "thr": STACK_BLOCK_PCT})
            elif spct > STACK_WARN_PCT:
                add("ameliorable", f"pile:{r.name}", f"pile à {spct} % de l'espace libre de {r.name} "
                    f"(> {STACK_WARN_PCT} %)", spct, "%",
                    code="recap.stack.warn", params={"pct": spct, "region": r.name, "thr": STACK_WARN_PCT})
        if samples and not r.alias_of:
            if pct >= MEM_BLOCK_PCT:
                add("bloquant", f"memoire:{r.name}", f"{r.name} utilisée à {pct} % (>= {MEM_BLOCK_PCT} %)", pct, "%",
                    code="recap.mem.block", params={"region": r.name, "pct": pct, "thr": MEM_BLOCK_PCT})
            elif pct >= MEM_WARN_PCT:
                add("ameliorable", f"memoire:{r.name}", f"{r.name} utilisée à {pct} % (>= {MEM_WARN_PCT} %)", pct, "%",
                    code="recap.mem.warn", params={"region": r.name, "pct": pct, "thr": MEM_WARN_PCT})
            elif peak == 0 and visible_loaded & set(r.visible_to):
                unused_regions.append(r.name)
    if unused_regions:
        n = len(unused_regions)
        add("non_utilise", "memoire:non_utilise",
            f"{n} région{'s' if n > 1 else ''} jamais utilisée{'s' if n > 1 else ''} : {', '.join(unused_regions)} "
            "(visibles d'un cœur chargé, ni données statiques ni pile)", n, "regions", regions=unused_regions,
            code="recap.mem.unused", params={"n": n, "regions": ", ".join(unused_regions)})

    # événements
    faults = [e for e in rec.events if e.get("kind") == "fault"]
    for e in faults:
        add("bloquant", f"fault:{e.get('core')}", str(e.get("detail")), e.get("t"), "s",
            code="recap.fault", params={"detail": str(e.get("detail"))})
    unm = [e for e in rec.events if e.get("kind") == "unmapped"]
    if unm:
        add("ameliorable", "acces_non_mappes", f"{len(unm)} accès à une adresse non mappée "
            f"(premier : {unm[0].get('detail')})", len(unm), "acces",
            code="recap.unmapped", params={"n": len(unm), "first": str(unm[0].get("detail"))})

    # NPU
    npu_cores = [c.id for c in board.cores if c.executable and c.npu]
    def _npu_stats(jobs: list[dict]) -> dict:
        n = len(jobs)
        return {"jobs": n,
                "jobs_per_virtual_s": round(n / duration, 3) if duration > 0 else 0.0,
                "ops_mean": round(sum(int(j.get("ops", 0)) for j in jobs) / n, 1) if n else 0.0,
                "worker_real_ms_mean": round(sum(float(j.get("real_ms", 0)) for j in jobs) / n, 2) if n else 0.0}

    if rec.npu:
        # Pas de « part du temps occupé » : la durée virtuelle d'un job est nulle (non fidèle), donc rien de fiable.
        npu_out: dict = {"available": True, **_npu_stats(rec.npu),
                         "cores": {cid: _npu_stats([j for j in rec.npu if j.get("core") == cid]) for cid in npu_cores},
                         "duree_virtuelle_fidele": not any(j.get("duree_virtuelle_fidele") is False for j in rec.npu)}
    elif rec.npu_tracked:
        # la source remonte les jobs et il n'y en a eu aucun : NPU réellement inutilisé par les cœurs chargés
        npu_out = {"available": True, **_npu_stats([]), "cores": {cid: _npu_stats([]) for cid in npu_cores},
                   "duree_virtuelle_fidele": True}
        for cid in npu_cores:
            if cid in images:
                add("non_utilise", f"npu:{cid}", "aucun job NPU sur ce cœur", 0, "jobs", code="recap.npu.none")
    else:
        npu_out = {"available": False, "jobs": 0,
                   "raison": "la Session n'expose pas les jobs Ethos-U (début, fin, opérateurs) : "
                             "le worker NPU ne compte que ses requêtes, sans les remonter"}

    uart_cores = sorted({u.get("core") for u in rec.uart})
    return {"duration_virtual_s": duration, "samples": len(samples), "uart_lines": len(rec.uart),
            "events": len(rec.events), "frames": len(rec.frames), "uart_cores": uart_cores,
            "cores": cores_out, "memory": mem_out, "stack": stack_out, "npu": npu_out, "constats": constats}


FIDELITY_TEXT_KEYS = ("mode", "charge", "npu", "mpu", "pile")  # clés de `fidelity()` ayant un code `fidelity.<clé>`


def fidelity(board: board_mod.Board, options: dict) -> dict:
    return {
        "mode": "émulation Renode : rien de ce récap n'est mesuré sur la carte réelle",
        "charge": "load_pct = instructions / (fréquence × fenêtre virtuelle), CPI supposé = 1 : approximation basse",
        "npu": "le temps NPU est nul en temps virtuel (le worker calcule hors horloge simulée) : t_end - t_start des jobs "
               "(duree_virtuelle_fidele=false) n'est PAS la durée sur carte ; real_ms = temps du worker hôte ; "
               "les cycles du worker sont un placeholder (2000/op)",
        "mpu": "MPU du SDK contournée (mpu_prime) : les fautes MPU réelles ne sont pas vues",
        "contournements_actifs": {k: v for k, v in options.items() if v},
        "pile": "watermark par peinture 0xDEADBEEF, relevé périodiquement : un pic bref entre deux relevés peut manquer",
    }


# ---------------------------------------------------------------------------------------------- écriture
def _sha256(p: str) -> str | None:
    try:
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _jsonl(path: Path, rows: list) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")


def write_recap(rec: Recorder, board: board_mod.Board, status: dict, options: dict, base: Path,
                now: time.struct_time | None = None) -> dict:
    """Écrit le dossier et renvoie `{id, path}` (chemin absolu)."""
    images: dict[str, str] = dict(status.get("images") or {})
    order = [c for c in ("m55_hp", "m55_he") if c in images] + [c for c in images if c not in ("m55_hp", "m55_he")]
    prog = re.sub(r"[^A-Za-z0-9_.-]", "_", Path(images[order[0]]).stem) if order else "simulation"
    stamp = time.strftime("%Y%m%d-%H%M%S", now or time.localtime())
    rid = f"{prog}_{stamp}"
    d = base / rid
    n = 1
    while d.exists():
        n += 1
        rid = f"{prog}_{stamp}-{n}"
        d = base / rid
    (d / "frames").mkdir(parents=True)
    from . import __version__
    from .framebuffer import to_png

    meta = {
        "id": rid, "program": prog,
        "images": {c: {"path": images[c], "sha256": _sha256(images[c])} for c in order},
        "cores": order, "options": {k: v for k, v in options.items() if v},
        "duration_virtual_s": rec.samples[-1]["t_virtual_s"] if rec.samples else 0.0,
        "duration_real_s": rec.real_duration_s,
        "e7twin_version": __version__,
        "board": {"name": board.info.get("name") or board_mod.BOARD_FILENAME,
                  "cores": [c.id for c in board.cores], "memories": [m.name for m in board.memories]},
        "created": time.strftime("%Y-%m-%dT%H:%M:%S", now or time.localtime()),
        "truncated": list(rec.truncated),
        "files": {"samples": len(rec.samples), "uart": len(rec.uart), "events": len(rec.events),
                  "npu": len(rec.npu), "frames": len(rec.frames)},
        "fidelite": fidelity(board, options),
        # codes i18n des textes de `fidelite` (mêmes clés) : absents des anciens récaps -> l'interface garde le texte
        "fidelite_codes": {k: {"code": f"fidelity.{k}", "params": {}} for k in FIDELITY_TEXT_KEYS},
    }
    (d / "recap.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    _jsonl(d / "samples.jsonl", rec.samples)
    _jsonl(d / "uart.jsonl", rec.uart)
    _jsonl(d / "events.jsonl", rec.events)
    if rec.npu:
        _jsonl(d / "npu.jsonl", rec.npu)
    for t, w, h, fmt, pitch, z in rec.frames:
        png = to_png({"width": w, "height": h, "format": fmt, "pitch": pitch, "data": zlib.decompress(z)})
        (d / "frames" / f"{int(round(t * 1000))}.png").write_bytes(png)
    summary = analyze(rec, board, images)
    (d / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"id": rid, "path": str(d.resolve())}


# ---------------------------------------------------------------------------------------------- relecture
def recap_dir(base: Path, rid: str) -> Path | None:
    """Dossier d'un récap, ou None si l'id est invalide / inconnu (aucune traversée possible)."""
    if not RECAP_ID_RE.match(rid) or rid.startswith(".") or ".." in rid:
        return None
    d = base / rid
    return d if d.is_dir() and (d / "recap.json").is_file() else None


def list_recaps(base: Path) -> list[dict]:
    out = []
    if base.is_dir():
        for d in sorted(base.iterdir(), reverse=True):
            try:
                meta = json.loads((d / "recap.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            out.append({"id": d.name, "program": meta.get("program"), "created": meta.get("created"),
                        "duration_virtual_s": meta.get("duration_virtual_s"), "cores": meta.get("cores"),
                        "path": str(d.resolve())})
    return out


def read_jsonl(p: Path) -> list[dict]:
    if not p.is_file():
        return []
    return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]
