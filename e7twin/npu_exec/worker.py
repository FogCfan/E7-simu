"""Worker CPython de l'exécuteur Ethos-U55 : sous-processus + protocole TCP local (docs/SPIKE_NPU.md §5, T1).

Pourquoi un sous-processus : `mlw_codec.decode` (Vela) peut arrêter le processus natif sans exception Python.
Le worker peut donc mourir ; `WorkerClient` le détecte, renvoie une erreur propre et le relance au job suivant.

Protocole (trame = longueur uint32 grand-boutiste + texte UTF-8 en lignes ; volontairement sans JSON pour que
le périphérique IronPython de Renode n'ait besoin d'aucun module) :

  requête   RUN | PING | QUIT
            CONFIG <entier>                  (0x3008 = U55-256, 0x2008 = U55-128 : registre CONFIG)
            CMS <base64>                     (command stream brute, ou payload COP1)
            BASEP <i> <adresse hex>          (i = 0..7)
            RO <i> <taille>                  (région en lecture seule, ex. poids : données omises)
            RW <i> <taille> <base64>         (région lue/écrite, ex. arena : relue à chaque job)
            RODATA <i> <base64>              (données de la région RO, après une réponse NEED)
  réponse   OK <cycles>                      suivi de  W <adresse hex> <base64>  (octets écrits, fusionnés)
            NEED RO                          le cache de la région 0/RO ne connaît pas ce hachage : renvoyer avec RODATA
            ERR <genre> <message>            genre = Unsupported | Decode | Bus | Protocol | Internal
            PONG

Cache RO : clé = SHA-1 de la command stream (la MRAM ne change pas pendant l'exécution) ; il garde aussi le
cache de poids décodés de l'exécuteur.

Backend : `exec` (défaut). Le backend `tosa` (référence) n'est pas implémenté : voir SPIKE_NPU.md §10-bis.
Les cycles renvoyés sont un PLACEHOLDER (2000 par op + 1 par 8 o de DMA) : le vrai timing est la tâche T4.
"""
from __future__ import annotations

import base64
import hashlib
import os
import socket
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field

MAX_FRAME = 64 << 20
CACHE_MAX = 4


def _send(sock: socket.socket, text: str) -> None:
    b = text.encode("utf-8")
    sock.sendall(struct.pack(">I", len(b)) + b)


def _recvn(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(min(n - len(buf), 1 << 20))
        if not chunk:
            raise ConnectionError("connexion fermée")
        buf += chunk
    return bytes(buf)


def _recv(sock: socket.socket) -> str:
    (n,) = struct.unpack(">I", _recvn(sock, 4))
    if n > MAX_FRAME:
        raise ValueError("trame trop grande")
    return _recvn(sock, n).decode("utf-8")


def estimate_cycles(stats) -> int:
    return 2000 * sum(stats.ops.values()) + stats.dma_bytes // 8


def _diff(before: bytes, after: bytes, base: int, gap: int = 64):
    """Plages modifiées [(adresse, octets)], fusionnées si séparées de moins de `gap` octets."""
    if before == after:
        return []
    import numpy as np
    a = np.frombuffer(before, dtype=np.uint8)
    b = np.frombuffer(after, dtype=np.uint8)
    idx = np.flatnonzero(a != b)
    out, start, last = [], int(idx[0]), int(idx[0])
    for i in idx[1:].tolist():
        if i - last > gap:
            out.append((start, last + 1))
            start = i
        last = i
    out.append((start, last + 1))
    return [(base + s, after[s:e]) for s, e in out]


class _State:
    def __init__(self):
        self.cache: dict[str, tuple[bytes, dict]] = {}
        self.lock = threading.Lock()
        self.jobs = 0


def handle(text: str, st: _State) -> str:
    """Traite une requête et renvoie la réponse (ne lève jamais)."""
    try:
        lines = text.split("\n")
        verb = lines[0].strip()
        if verb == "PING":
            return "PONG"
        if verb != "RUN":
            return f"ERR Protocol verbe inconnu {verb!r}"
        config, cms, bases = 0x3008, b"", [0] * 8
        ro, rw, rodata = {}, {}, {}
        for ln in lines[1:]:
            p = ln.split()
            if not p:
                continue
            if p[0] == "CONFIG":
                config = int(p[1], 0)
            elif p[0] == "CMS":
                cms = base64.b64decode(p[1])
            elif p[0] == "BASEP":
                bases[int(p[1])] = int(p[2], 16)
            elif p[0] == "RO":
                ro[int(p[1])] = int(p[2])
            elif p[0] == "RW":
                rw[int(p[1])] = (int(p[2]), base64.b64decode(p[3]) if len(p) > 3 else b"")
            elif p[0] == "RODATA":
                rodata[int(p[1])] = base64.b64decode(p[2])
            else:
                return f"ERR Protocol ligne inconnue {p[0]!r}"
        if not cms:
            return "ERR Protocol CMS absente"
        key = hashlib.sha1(cms + config.to_bytes(4, "little")).hexdigest()
        with st.lock:
            return _run(st, key, config, cms, bases, ro, rw, rodata)
    except Exception as e:  # noqa: BLE001 - le worker ne doit jamais mourir sur une requête mal formée
        return f"ERR Protocol {type(e).__name__}: {e}"[:500]


def _dump(folder: str, name: str, index: int, cms: bytes, config: int, bases, rw: dict) -> None:
    """Écrit `<folder>/<name>.npz` : commandes, config, bases, régions RW (avant le job pour `job_first`, après pour `job_last`)."""
    import numpy as np
    os.makedirs(folder, exist_ok=True)
    arrays = {f"rw{i}": np.frombuffer(d, dtype=np.uint8) for i, d in rw.items()}
    tmp = os.path.join(folder, name + ".tmp.npz")
    np.savez(tmp, cms=np.frombuffer(cms, dtype=np.uint8), config=config, bases=np.array(bases, dtype=np.int64), job=index, **arrays)
    os.replace(tmp, os.path.join(folder, name + ".npz"))


def _run(st, key, config, cms, bases, ro, rw, rodata) -> str:
    from .cms import CmsError, COP_FOURCC, iter_ops  # noqa: F401
    from .engine import Executor, UnsupportedOp
    from .memory import BusFault, Regions, SparseBus
    from . import cms as cmsmod

    t0 = time.perf_counter()
    cached = st.cache.get(key)
    if ro and cached is None:
        if set(rodata) != set(ro):
            return "NEED RO"
        cached = ({i: rodata[i] for i in ro}, {})
        if len(st.cache) >= CACHE_MAX:
            st.cache.pop(next(iter(st.cache)))
        st.cache[key] = cached
    ro_data, wcache = cached if cached else ({}, {})
    bus = SparseBus()
    for i, data in ro_data.items():
        bus.map(bases[i], data)
    rw_bufs = {}
    for i, (size, data) in rw.items():
        buf = bus.map(bases[i], data.ljust(size, b"\0")[:size])
        rw_bufs[i] = (buf, bytes(buf))
    ex = Executor(Regions(bus, bases), config)
    ex._wcache = wcache
    dump = os.environ.get("E7TWIN_NPU_DUMP")   # opt-in : état du premier et du dernier job (voir docs/SPIKE_NPU.md §10-quater)
    if dump and st.jobs == 0:
        _dump(dump, "job_first", st.jobs, cms, config, bases, {i: bytes(b) for i, (b, _) in rw_bufs.items()})
    try:
        if len(cms) >= 4 and int.from_bytes(cms[:4], "little") == cmsmod.COP_FOURCC:
            stats = ex.run_cop(cms)
        else:
            if len(cms) % 4:
                return "ERR Decode command stream : taille non multiple de 4"
            stats = ex.run_cms(struct.unpack(f"<{len(cms) // 4}I", cms))
    except UnsupportedOp as e:
        return f"ERR Unsupported {e}"[:500]
    except (CmsError, BusFault) as e:
        return f"ERR {'Bus' if isinstance(e, BusFault) else 'Decode'} {e}"[:500]
    except NotImplementedError as e:
        return f"ERR Unsupported {e}"[:500]
    except Exception as e:  # noqa: BLE001
        return f"ERR Internal {type(e).__name__}: {e}"[:500]
    if dump:
        _dump(dump, "job_last", st.jobs, cms, config, bases, {i: bytes(b) for i, (b, _) in rw_bufs.items()})
    st.jobs += 1
    # OK <cycles> <ops de la command stream> <temps réel du job dans le worker, ms> (champs 2-3 optionnels côté client)
    out = [f"OK {estimate_cycles(stats)} {sum(stats.ops.values())} {(time.perf_counter() - t0) * 1000:.1f}"]
    for i, (buf, before) in rw_bufs.items():
        for addr, data in _diff(before, bytes(buf), bases[i]):
            out.append(f"W {addr:x} {base64.b64encode(data).decode()}")
    return "\n".join(out)


def _serve_conn(conn: socket.socket, st: _State) -> None:
    with conn:
        try:
            while True:
                req = _recv(conn)
                if req.strip() == "QUIT":
                    return
                _send(conn, handle(req, st))
        except (ConnectionError, OSError, ValueError):
            return


def serve(port: int = 0, host: str = "127.0.0.1") -> None:
    import numpy  # noqa: F401  (imports faits dans le fil principal, pas dans un fil de connexion)
    from . import cms, engine, memory  # noqa: F401
    srv = socket.socket()
    srv.bind((host, port))
    srv.listen(4)
    print(f"PORT {srv.getsockname()[1]}", flush=True)

    def watch_stdin():   # le parent ferme stdin (ou meurt) -> pas de worker orphelin
        try:
            sys.stdin.buffer.read()
        finally:
            os._exit(0)
    threading.Thread(target=watch_stdin, daemon=True).start()
    st = _State()
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=_serve_conn, args=(conn, st), daemon=True).start()


# --- client (Python) : utilisé par les tests et par la session (tâche d'intégration) ------------------------

class WorkerError(Exception):
    def __init__(self, kind: str, message: str):
        super().__init__(f"{kind}: {message}")
        self.kind, self.message = kind, message


@dataclass
class JobResult:
    cycles: int
    writes: list[tuple[int, bytes]] = field(default_factory=list)
    ops: int = 0          # opérations de la command stream
    real_ms: float = 0.0  # temps réel passé dans le worker


class WorkerClient:
    """Lance et pilote le worker ; le relance s'il est mort. `read(addr, size) -> bytes` lit la mémoire de l'appelant."""

    def __init__(self, python: str | None = None):
        self.python = python or sys.executable
        self.proc: subprocess.Popen | None = None
        self.sock: socket.socket | None = None
        self.restarts = 0

    def start(self) -> None:
        self.close()
        self.proc = subprocess.Popen([self.python, "-m", "e7twin.npu_exec.worker"], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, cwd=_root(), env=_env())
        line = self.proc.stdout.readline().decode().strip()
        if not line.startswith("PORT "):
            self.close()
            raise WorkerError("Internal", f"démarrage du worker échoué : {line!r}")
        self.sock = socket.create_connection(("127.0.0.1", int(line.split()[1])), timeout=300)

    def close(self) -> None:
        if self.sock:
            try:
                _send(self.sock, "QUIT")
            except OSError:
                pass
            self.sock.close()
            self.sock = None
        if self.proc:
            try:
                self.proc.stdin.close()
                self.proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                self.proc.kill()
                self.proc.wait()
            self.proc = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def _call(self, text: str) -> str:
        if self.proc is None or self.proc.poll() is not None or self.sock is None:
            if self.proc is not None:
                self.restarts += 1
            self.start()
        try:
            _send(self.sock, text)
            return _recv(self.sock)
        except (ConnectionError, OSError) as e:
            self.close()
            self.restarts += 1
            raise WorkerError("WorkerCrash", f"le worker est mort pendant le job ({e}) ; relancé au prochain job") from e

    def run(self, cms: bytes, bases: list[int], regions: list[tuple[int, int, bool]], read, config: int = 0x3008) -> JobResult:
        """regions = [(index, taille, lecture_seule)] ; read(adresse, taille) lit la mémoire de l'appelant."""
        head = [f"CONFIG {config}", "CMS " + base64.b64encode(cms).decode()]
        head += [f"BASEP {i} {b:x}" for i, b in enumerate(bases)]
        body = []
        for i, size, readonly in regions:
            body.append(f"RO {i} {size}" if readonly else f"RW {i} {size} " + base64.b64encode(read(bases[i], size)).decode())
        resp = self._call("\n".join(["RUN"] + head + body))
        if resp == "NEED RO":
            body += [f"RODATA {i} " + base64.b64encode(read(bases[i], size)).decode() for i, size, ro in regions if ro]
            resp = self._call("\n".join(["RUN"] + head + body))
        lines = resp.split("\n")
        if lines[0].startswith("ERR "):
            _, kind, *msg = lines[0].split(" ", 2)
            raise WorkerError(kind, msg[0] if msg else "")
        if not lines[0].startswith("OK "):
            raise WorkerError("Protocol", resp[:200])
        f = lines[0].split()
        res = JobResult(int(f[1]), ops=int(f[2]) if len(f) > 2 else 0, real_ms=float(f[3]) if len(f) > 3 else 0.0)
        for ln in lines[1:]:
            _, a, b = ln.split()
            res.writes.append((int(a, 16), base64.b64decode(b)))
        return res


def _root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _env() -> dict:
    # BLAS sur un seul fil : mesuré 0,080 s/image contre 0,083-0,086 s avec 2-4 fils, et le worker ne vole plus
    # de cœur au processus Renode (variable déjà posée par l'utilisateur : respectée).
    threads = {k: "1" for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS")}
    return {**threads, **os.environ, "PYTHONPATH": _root()}


if __name__ == "__main__":
    serve(int(sys.argv[1]) if len(sys.argv) > 1 else 0)
