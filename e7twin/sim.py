"""Simulation Renode de la carte Alif Ensemble E7 (agent 04).

Contrat : docs/INTERFACES.md § e7twin.sim.

    with Session() as s:
        s.load_elf("m55_hp", "build/spike/hello_hp.elf")
        s.start()
        s.run_until("Hello World!", 30)

La session lance `renode --disable-gui -P <port libre>` et le pilote par le monitor telnet.
Chaque UART du modèle de carte est exposée sur un socket TCP (`CreateServerSocketTerminal`) lu dans un
thread. Points de fidélité : docs/FIDELITE.md ; blocages rencontrés : docs/SPIKE_RENODE.md.

Chemins : Renode est lancé avec le dépôt comme répertoire courant et reçoit des chemins relatifs, car le
tokenizer de son monitor ne sait pas traiter un chemin contenant un espace (`C:\\Dev\\E7 Twin`).
"""

from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from e7twin import board as boardmod
from e7twin.i18n import CodedError
from e7twin import toolchain
from e7twin.renode import stubs

__all__ = ["Fault", "Image", "MhuEvent", "Session", "UnmappedAccess", "SimError", "UartLine", "assign_core", "main", "parse_atoc"]

REPO = Path(__file__).resolve().parents[1]
REPL = Path(__file__).resolve().parent / "renode" / "e7.repl"
WORK = REPO / "build" / "sim"

_TELNET_IAC = re.compile(rb"\xff[\xfb-\xfe].|\xff.")
_PROMPT = re.compile(rb"\((?:monitor|[\w.]+)\) $")
_MHU_EVT = re.compile(
    r"MHU_EVT t_us=(?P<t>\d+) link=(?P<link>\S+) kind=(?P<kind>\w+) src=(?P<src>\S+) dst=(?P<dst>\S+) "
    r"ch=(?P<ch>\d+) val=(?P<val>0x[0-9A-Fa-f]+)")
_NPU_JOB = re.compile(
    r"NPU_JOB core=(?P<core>\S+) t_start_us=(?P<t0>\d+) t_end_us=(?P<t1>\d+) ok=(?P<ok>[01]) ops=(?P<ops>\d+) "
    r"real_ms=(?P<ms>[\d.]+) cycles=(?P<cyc>\d+)")
_UNMAPPED = re.compile(
    r"\[(?P<cpu>\w+): (?P<pc>0x[0-9A-Fa-f]+)\](?: \(tag: '[^']*'\))? (?P<acc>Read|Write)(?P<sz>Byte|Word|DoubleWord|QuadWord)"
    r" (?:from|to) non existing peripheral at (?P<addr>0x[0-9A-Fa-f]+)(?:, (?:returning|value) (?P<val>0x[0-9A-Fa-f]+))?")
_SIZES = {"Byte": 1, "Word": 2, "DoubleWord": 4, "QuadWord": 8}
_VTIME = re.compile(r"Elapsed Virtual Time:\s*(\d+):(\d+):(\d+)\.(\d+)")


class SimError(CodedError, RuntimeError):
    """Erreur de pilotage Renode, d'environnement ou d'image."""


@dataclass
class UartLine:
    t_virtual_s: float   # dernier temps virtuel échantillonné (résolution ~0,1 s réel), pas exact
    core: str            # cœur auquel la ligne est attribuée (heuristique, cf. Session._core_of)
    uart: str            # nom du périphérique, ex. "uart4"
    text: str


@dataclass
class MhuEvent:
    t_virtual_s: float
    kind: str      # "send" (écriture CH_SET côté TX) | "ack" (CH_CLR côté RX, acquittement)
    link: str      # ex. "m55hp_m55he_0"
    src: str       # cœur émetteur du message (pour "ack" : celui qui acquitte)
    dst: str       # cœur destinataire, ou "none" si l'autre extrémité n'est pas simulée (A32, SE)
    channel: int
    value: int


@dataclass
class UnmappedAccess:
    """Accès bus à une adresse sans périphérique ni mémoire (Renode : journalisé, lecture = 0, écriture perdue)."""
    core: str
    pc: int | None
    access: str          # "read" | "write"
    size: int            # octets
    addr: int
    value: int | None    # valeur écrite (écriture) ou renvoyée (lecture)
    fault: bool          # True si l'adresse est hors de tout espace de périphériques/système : la carte lèverait un BusFault

    def __str__(self) -> str:
        pc = f" PC={self.pc:#x}" if self.pc is not None else ""
        return f"unmapped {self.access}{self.size * 8} {self.core}{pc} addr={self.addr:#010x}"


@dataclass
class Fault:
    core: str
    kind: str      # "hardfault" (CFSR/HFSR non nuls) | "lockup" | "abort" (Renode : exécution hors mémoire) | "unmapped" (accès hors mémoire/périphériques)
    pc: int | None
    cfsr: int | None = None
    hfsr: int | None = None
    message: str = ""

    def __str__(self) -> str:
        pc = f" PC={self.pc:#x}" if self.pc is not None else ""
        cf = f" CFSR={self.cfsr:#x}" if self.cfsr is not None else ""
        hf = f" HFSR={self.hfsr:#x}" if self.hfsr is not None else ""
        return f"{self.kind} {self.core}{pc}{cf}{hf} {self.message}".rstrip()


@dataclass
class Image:
    """Une image à charger : ELF (segments par adresse de chargement) ou .bin brut."""

    core: str                 # m55_hp | m55_he
    path: Path
    boot: bool = True         # démarre le cœur
    load_address: int | None = None   # obligatoire pour un .bin ; ELF : déduit des segments
    vtor: int | None = None   # base de la table des vecteurs (MRAM) ; défaut : adresse de chargement mini
    force_core: bool = False  # impose `core` : pas de déduction par slot ATOC (ELF lié hors slot, ex. 0x80008000)

    @property
    def is_elf(self) -> bool:
        return self.path.suffix.lower() in (".elf", ".axf", "")


# ------------------------------------------------------------------ lecture ELF / ATOC

def _elf_segments(path: Path) -> list[tuple[int, int]]:
    """[(paddr, filesz)] des segments PT_LOAD non vides (adresse de CHARGEMENT, pas d'exécution)."""
    from elftools.elf.elffile import ELFFile

    with path.open("rb") as f:
        elf = ELFFile(f)
        return [(s["p_paddr"], s["p_filesz"]) for s in elf.iter_segments()
                if s["p_type"] == "PT_LOAD" and s["p_filesz"] > 0]


def _elf_symbol(path: Path, name: str) -> int | None:
    from elftools.elf.elffile import ELFFile

    with path.open("rb") as f:
        sec = ELFFile(f).get_section_by_name(".symtab")
        if sec is None:
            return None
        for sym in sec.get_symbol_by_name(name) or []:
            return sym["st_value"] & ~1
    return None


def _elf_func(path: Path, name: str) -> tuple[int, int, int] | None:
    """(adresse d'exécution, taille, adresse de CHARGEMENT) d'une fonction ; None si absente ou sans segment.

    La LMA sert à patcher une fonction copiée en TCM par le Reset_Handler du SDK (le patch doit être fait
    dans l'image en MRAM : la copie se produit après le dé-halt)."""
    from elftools.elf.elffile import ELFFile

    with path.open("rb") as f:
        elf = ELFFile(f)
        sec = elf.get_section_by_name(".symtab")
        if sec is None:
            return None
        for sym in sec.get_symbol_by_name(name) or []:
            va = sym["st_value"] & ~1
            for seg in elf.iter_segments():
                if seg["p_type"] == "PT_LOAD" and seg["p_vaddr"] <= va < seg["p_vaddr"] + seg["p_filesz"]:
                    return va, sym["st_size"], seg["p_paddr"] + (va - seg["p_vaddr"])
    return None


def _elf_initial_sp(path: Path, base: int) -> int | None:
    """Mot 0 de la table des vecteurs (SP initial) lu à l'adresse de CHARGEMENT `base`."""
    from elftools.elf.elffile import ELFFile

    with path.open("rb") as f:
        for s in ELFFile(f).iter_segments():
            if s["p_type"] == "PT_LOAD" and s["p_filesz"] >= 4 and s["p_paddr"] <= base < s["p_paddr"] + s["p_filesz"]:
                data = s.data()[base - s["p_paddr"]:base - s["p_paddr"] + 4]
                return int.from_bytes(data, "little") if len(data) == 4 else None
    return None


def assign_core(path: str | Path, b: boardmod.Board | None = None, *, core: str | None = None) -> tuple[str, int]:
    """(cœur, base de l'image) d'un ELF : slot MRAM/OSPI HP ou HE d'après l'adresse de chargement.

    La base est le plus petit paddr tombant dans le slot (là où se trouve la table des vecteurs).
    Si l'ELF n'est pas entièrement dans un seul slot (lié au début de la MRAM, plus gros que le slot...), on
    départage par le SP initial de la table des vecteurs : il doit tomber dans une mémoire visible du cœur
    (ex. 0x20100000 = DTCM 1 Mio, que seul le HP possède). `core=` impose le cœur ; la base est alors le plus
    petit paddr en MRAM/XIP.
    """
    b = b or boardmod.load()
    path = Path(path)
    if not path.is_file():
        raise SimError("sim.elf_missing", path=path)
    segs = _elf_segments(path)
    rom = [a for a, _ in segs if (r := b.region_at(a, "m55_hp") or b.region_at(a, "m55_he")) is not None
           and r.kind in ("mram", "xip")]
    hits: dict[str, list[int]] = {}
    overflow = 0  # segments qui débordent de leur slot (image plus grosse que le slot : liée ailleurs que prévu)
    for paddr, size in segs:
        for s in b.atoc_slots:
            if s.base <= paddr < s.end:
                hits.setdefault(s.core, []).append(paddr)
                overflow += paddr + size > s.end
    if core is not None:
        if not rom:
            raise SimError("sim.no_nvm_segment", name=path.name)
        return core, min(rom)
    outside = len(rom) - sum(len(v) for v in hits.values()) + overflow  # hors de tout slot, ou débordant du slot
    if len(hits) == 1 and outside == 0:
        c = next(iter(hits))
        return c, min(hits[c])
    if rom:
        base = min(rom)
        sp = _elf_initial_sp(path, base)
        cands = [c.id for c in b.cores if c.executable and sp is not None and any(
            r.base <= sp <= r.end for r in b.regions_for(c.id))]
        if len(cands) == 1:
            return cands[0], base
    if not hits:
        raise SimError("sim.no_atoc_slot", name=path.name, slots=', '.join(f'{s.name}@{s.base:#x}' for s in b.atoc_slots))
    if len(hits) > 1:
        raise SimError("sim.multi_slot", name=path.name, cores=sorted(hits))
    c = next(iter(hits))
    return c, min(hits[c])


def parse_atoc(path: str | Path, b: boardmod.Board | None = None) -> list[Image]:
    """Lit un JSON ATOC (format SETOOLS, docs/E7_FAITS.md § Packaging ATOC).

    Chaque entrée : {"binary", "mramAddress" | "loadAddress", "cpu_id", "flags": ["boot", "load"]}.
    Les entrées A32 (inertes en v1) sont ignorées. Les `binary` sont relatifs au dossier du JSON ;
    un `.elf` est chargé par segments, un `.bin` à `mramAddress`/`loadAddress`.
    """
    b = b or boardmod.load()
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise SimError("sim.atoc_unreadable", path=path, error=e) from e
    entries = data.get("entries", data) if isinstance(data, dict) else {}
    if not isinstance(entries, dict) or not entries:
        raise SimError("sim.atoc_empty", path=path)
    images: list[Image] = []
    for name, e in entries.items():
        if not isinstance(e, dict) or "cpu_id" not in e:
            continue
        core = str(e["cpu_id"]).lower()
        if core not in ("m55_hp", "m55_he"):
            continue  # A32 / SE : non exécutés en v1
        binary = path.parent / str(e.get("binary", ""))
        if not binary.is_file():
            raise SimError("sim.atoc_bin_missing", name=name, binary=binary)
        addr_s = e.get("mramAddress", e.get("loadAddress"))
        addr = int(addr_s, 0) if isinstance(addr_s, str) else addr_s
        flags = [str(f).lower() for f in e.get("flags", [])]
        img = Image(core, binary, boot="boot" in flags, load_address=addr, vtor=addr)
        if not img.is_elf and addr is None:
            raise SimError("sim.atoc_no_addr", name=name)
        images.append(img)
    if not images:
        raise SimError("sim.atoc_no_m55", path=path)
    return images


# Remplaçant de `uart_send(const char *str, uint32_t len)` du SDK (mlek/platform/source/uart_tracelib.c) : écrit chaque
# octet dans THR de l'UART console et rend 0. Thumb-2 (assemblé avec arm-none-eabi-as -mcpu=cortex-m33) :
#   ldr r3,lit ; 1: cbz r1,2f ; ldrb r2,[r0],#1 ; str r2,[r3] ; subs r1,#1 ; b 1b ; 2: movs r0,#0 ; bx lr ; nop ; lit:
# Les 4 derniers octets (le littéral, adresse de THR) sont ajoutés à l'exécution. La fonction doit être alignée sur 4.
UART_TX_BYPASS_CODE = bytes.fromhex("044b21b110f8012b1a600139f9e70020704700bf")

MPU_REGIONS = 8           # DREGION du MPU de tlib (Renode 1.17 : MPU_TYPE = 0x800, pas 16 comme le M55 réel)
PERIPH_BLOCK = 0x0FFFFFFF         # granularité d'ouverture des fenêtres de périphériques (256 Mio)
PPB = (0xE0000000, 0xE00FFFFF)  # Private Peripheral Bus : constante d'architecture ARMv8-M (SCB, NVIC, MPU, SysTick)


def mpu_spans(b: boardmod.Board, core: str, limit: int = MPU_REGIONS) -> list[tuple[int, int]]:
    """Plages [début, fin] (alignées 32 o) que le MPU simulé doit laisser accessibles à `core`.

    Dérivées du modèle de carte : mémoires visibles du cœur (TCM locales, SRAM, MRAM, XIP, alias), fenêtres de
    périphériques, PPB. Les plages contiguës ou qui se recouvrent sont fusionnées ; au-delà de `limit`, on fusionne
    d'abord les plus proches (cela ouvre aussi les trous entre elles : le bus signale toujours les accès non mappés).
    """
    iv = [(r.base, r.end - 1) for r in b.regions_for(core)]
    # Périphériques : fenêtre élargie au bloc de 256 Mio qui la contient (comme la table du SDK : 0x1A.., 0x4..).
    # Un périphérique NON modélisé reste ainsi signalé par le bus (« accès non mappé ») au lieu de lever MemManage.
    iv += [(p.base & ~PERIPH_BLOCK, (p.base + p.size - 1) | PERIPH_BLOCK) for p in b.peripherals_for(core)]
    iv.append(PPB)
    iv = sorted((lo & ~0x1F, hi | 0x1F) for lo, hi in iv)
    merged: list[list[int]] = []
    for lo, hi in iv:
        if merged and lo <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])
    while len(merged) > limit:
        i = min(range(len(merged) - 1), key=lambda k: merged[k + 1][0] - merged[k][1])
        merged[i][1] = merged[i + 1][1]
        del merged[i + 1]
    return [(lo, hi) for lo, hi in merged]


def mpu_prime(b: boardmod.Board, cpu: str, core: str | None = None) -> list[str]:
    """Commandes monitor armant le MPU d'un cœur : toute la carte accessible en RWX (mémoires + périphériques + PPB).

    tlib (Renode 1.17) interdit l'exécution à toute adresse >= 0x80000000 tant qu'aucune région MPU ne la
    permet (IACCVIOL à la 1re instruction), alors que la carte exécute depuis la MRAM avec le MPU éteint.
    Comme `MPU_Setup()` du SDK est court-circuité (voir `Session._boot`), sa table n'est jamais chargée ; or
    `platform_init` fait ensuite `MPU_CTRL = ENABLE | HFNMIENA` (PRIVDEFENA à 0) : tout ce qui n'est pas dans une
    région est alors refusé (MemManage dès le 1er accès DTCM). La carte armée ici couvre donc tout ce que le modèle
    de carte connaît, dérivée de `mpu_spans` (aucune constante d'adresse). Attributs : Normal WB, RW tout niveau,
    exécutable partout (le XN et les attributs du SDK ne sont PAS reproduits : docs/FIDELITE.md).
    Final : ENABLE | PRIVDEFENA.
    """
    def w(addr: int, val: int) -> str:
        return f"sysbus WriteDoubleWord {addr:#x} {val:#x} {cpu}"

    ctrl, rnr, rbar, rlar, mair0 = 0xE000ED94, 0xE000ED98, 0xE000ED9C, 0xE000EDA0, 0xE000EDC0
    if core is None:
        core = next((c.id for c in b.cores if c.executable and boardmod.renode_cpu_name(c.id) == cpu), "m55_hp")
    cmds = [w(mair0, 0xFF)]
    for i, (lo, hi) in enumerate(mpu_spans(b, core)):
        cmds += [w(rnr, i), w(rbar, lo | (0b01 << 1)), w(rlar, (hi & ~0x1F) | 1)]
    cmds.append(w(ctrl, 0b101))
    return cmds


# ------------------------------------------------------------------ pilotage Renode

_LIVE: set["Monitor"] = set()


def _kill_tree(proc) -> None:
    """Tue Renode (et ses enfants sous POSIX : groupe SIGTERM puis SIGKILL). Windows : `kill()`."""
    if os.name == "nt":
        proc.kill()
        return
    import signal
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(3)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _kill_live() -> None:
    """Filet de sécurité à la sortie de l'interpréteur : aucun Renode orphelin si `close()` n'a pas eu lieu."""
    for m in list(_LIVE):
        try:
            _kill_tree(m.proc)
        except OSError:
            pass


atexit.register(_kill_live)

_JOB: object = None


def _assign_kill_on_close_job(proc: subprocess.Popen) -> bool:
    """Windows : rattache `proc` à un Job Object (KILL_ON_JOB_CLOSE) propre à ce process Python. Si Python est tué
    brutalement (console fermée, kill -f), Windows ferme le handle du job et tue nos Renode, et eux seuls."""
    global _JOB
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        if _JOB is None:
            job = k32.CreateJobObjectW(None, None)
            if not job:
                return False

            class _BASIC(ctypes.Structure):
                _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", wintypes.DWORD),
                            ("MinWS", ctypes.c_size_t), ("MaxWS", ctypes.c_size_t), ("ActiveLimit", wintypes.DWORD),
                            ("Aff", ctypes.c_size_t), ("Prio", wintypes.DWORD), ("Sched", wintypes.DWORD)]

            class _IO(ctypes.Structure):
                _fields_ = [("c", ctypes.c_uint64 * 6)]

            class _EXT(ctypes.Structure):
                _fields_ = [("Basic", _BASIC), ("Io", _IO), ("ProcMem", ctypes.c_size_t),
                            ("JobMem", ctypes.c_size_t), ("PeakProc", ctypes.c_size_t), ("PeakJob", ctypes.c_size_t)]

            info = _EXT()
            info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                return False
            _JOB = job
        return bool(k32.AssignProcessToJobObject(_JOB, int(proc._handle)))
    except Exception:
        return False


def format_lost(err: object, exit_code: int | None, journal: Path) -> str:
    """« connexion au monitor perdue : <err> ; Renode … — journal : <chemin> »."""
    state = "processus Renode encore vivant" if exit_code is None else f"processus Renode terminé (code {exit_code})"
    return f"connexion au monitor perdue : {err} ; {state} — journal : {journal}"


def _new_journal(port: int, keep: int = 10) -> Path:
    """build/logs/renode_<AAAAMMJJ_HHMMSS>_<port>.log ; ne garde que les `keep` derniers fichiers."""
    d = REPO / "build" / "logs"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"renode_{time.strftime('%Y%m%d_%H%M%S')}_{port}.log"
    for old in sorted(d.glob("renode_*.log"), key=lambda p: p.stat().st_mtime)[:-(keep - 1) or None]:
        try:
            old.unlink()
        except OSError:
            pass  # encore ouvert par une autre session
    return path


class Monitor:
    """Client du monitor Renode (telnet). `cmd()` renvoie le texte affiché, sans écho ni prompt."""

    def __init__(self, renode: Path, port: int, log: Path, journal: Path | None = None) -> None:
        self.port = port
        self.lock = threading.Lock()
        # `journal` (build/logs/renode_<date>.log) reçoit stdout+stderr de Renode ET la transcription des commandes ;
        # `log` ne sert plus qu'à situer le répertoire de travail (config, historique).
        self.log_path = journal or log
        self.log = self.log_path.open("wb")
        # Renode réécrit TOUT l'historique des commandes (%APPDATA%\renode\history, partagé entre instances) à
        # chaque commande monitor ; sous un sondage soutenu, l'écriture finit par échouer (IOException « fichier
        # utilisé par un autre processus ») et Renode meurt. Config propre à la session => historique propre.
        args = [str(renode), "--disable-gui", "--plain", "-P", str(port)]
        if not os.environ.get("E7TWIN_SHARED_HISTORY"):  # interrupteur de debug : reproduit le bug d'origine
            cfg = log.parent / "renode.config"
            cfg.write_text(f"[general]\nhistory-path = {log.parent / 'history'}\n", encoding="utf-8")
            args[3:3] = ["--config", str(cfg)]
        try:
            extra = {"start_new_session": True} if os.name != "nt" else {}
            self.proc = subprocess.Popen(args, cwd=REPO, stdout=self.log, stderr=subprocess.STDOUT, **extra)
        except OSError as e:
            self.log.close()
            raise SimError("sim.renode_launch", renode=renode, error=e) from e
        _LIVE.add(self)
        _assign_kill_on_close_job(self.proc)
        self.sock: socket.socket | None = None
        for _ in range(200):
            if self.proc.poll() is not None:
                break
            try:
                self.sock = socket.create_connection(("127.0.0.1", port), timeout=2)
                break
            except OSError:
                time.sleep(0.1)
        if self.sock is None:
            self.close()
            raise SimError("sim.monitor_unreachable", port=port, log=log)
        try:
            self._read_prompt(60.0)  # bannière + prompt : Renode est prêt (et c'est bien lui qui répond)
        except SimError:
            self.close()
            raise

    def lost_message(self, err: object) -> str:
        """Message de `SimError` « connexion perdue » : cause, état du processus Renode et chemin du journal."""
        return format_lost(err, self.proc.poll(), self.log_path)

    def _read_prompt(self, timeout: float) -> str:
        buf = b""
        end = time.time() + timeout
        self.sock.settimeout(1.0)
        while time.time() < end:
            try:
                c = self.sock.recv(65536)
            except socket.timeout:
                if self.proc.poll() is not None:
                    raise SimError("sim.renode_stopped")
                continue
            except OSError as e:
                raise SimError(self.lost_message(e)) from e
            if not c:
                raise SimError("sim.monitor_closed")
            buf += c
            if _PROMPT.search(buf):
                break
        else:
            raise SimError("sim.prompt_timeout", timeout=f"{timeout:.0f}")
        return _TELNET_IAC.sub(b"", buf).decode("utf-8", "replace")

    def cmd(self, line: str, timeout: float = 120.0) -> str:
        with self.lock:
            if self.sock is None:
                raise SimError("session fermée")
            self.sock.sendall(line.encode("utf-8") + b"\n")
            raw = self._read_prompt(timeout)
        self.log.write(f">>> {line}\n{raw}\n".encode("utf-8", "replace"))
        self.log.flush()
        lines = raw.replace("\r", "").split("\n")
        body = "\n".join(lines[1:-1]).strip()  # 1re ligne = écho, dernière = prompt
        if "There was an error executing command" in body or "Error E" in body:
            raise SimError(f"{line!r} -> {body}")
        return body

    def close(self) -> None:
        _LIVE.discard(self)
        try:
            if self.sock is not None:
                try:
                    self.sock.sendall(b"quit\n")
                except OSError:
                    pass
                self.sock.close()
                self.sock = None
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                _kill_tree(self.proc)
                self.proc.wait(5)
        finally:
            self.log.close()


class _UartReader(threading.Thread):
    def __init__(self, session: "Session", name: str, port: int) -> None:
        super().__init__(daemon=True, name=f"uart-{name}")
        self.session, self.uart, self.port = session, name, port
        self.sock: socket.socket | None = None
        for _ in range(50):
            try:
                self.sock = socket.create_connection(("127.0.0.1", port), timeout=2)
                break
            except OSError:
                time.sleep(0.1)
        if self.sock is None:
            raise SimError(f"terminal socket {name} (port {port}) injoignable")
        self.sock.settimeout(0.2)
        self.partial = ""
        self.stopped = False

    def run(self) -> None:
        pending = b""
        while not self.stopped:
            try:
                chunk = self.sock.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not chunk:
                break
            pending += chunk
            # retire la négociation telnet, garde un éventuel début de séquence IAC pour le tour suivant
            tail = b""
            i = pending.rfind(b"\xff")
            if i != -1 and len(pending) - i < 3:
                pending, tail = pending[:i], pending[i:]
            text = _TELNET_IAC.sub(b"", pending).decode("utf-8", "replace")
            pending = tail
            self.session._on_uart_text(self, text)

    def stop(self) -> None:
        self.stopped = True
        try:
            self.sock.close()
        except OSError:
            pass


class Session:
    """Une machine Renode E7 pilotable (contrat docs/INTERFACES.md)."""

    def __init__(self, board: boardmod.Board | None = None, *, renode: Path | None = None,
                 port: int | None = None, skip_busy_loops: bool = True, advance_immediately: bool = False,
                 uart_tx_bypass: str | None = None, console_uart: str | None = None, se_mock: bool = False,
                 camera_image: str | Path | None = None, stub_fn: list[str] | str | None = None) -> None:
        """`stub_fn` : fonctions du firmware (noms ELF) dont la 1re instruction devient `bx lr` (ex. une fonction FP16
        MVE que Renode 1.17 ne sait pas exécuter). Opt-in, avertissement à l'exécution ; nom inconnu : SimError.
        `skip_busy_loops` : court-circuite `sys_busy_loop_us` du SDK (les délais ne durent plus en temps virtuel ;
        elle scrute le compteur 32 kHz, stub Python : ~90 % du temps réel du boot de display_hp). 
        `advance_immediately` : le temps virtuel n'est plus calé sur le temps réel (`emulation SetAdvanceImmediately`) :
        supprime le palier de boot d'environ 5 s, mais la simulation court alors à 30-40x le temps réel pendant les
        WFI. Mesures : docs/SPIKE_ECRAN.md §6.
        `uart_tx_bypass` : nom de la fonction d'émission console du firmware (ex. "uart_send" du SDK mlek/AIDGE) à
        remplacer par une écriture directe dans THR. Nécessaire quand le pilote UART du firmware émet par DMA
        (RTE_UARTx_DMA_ENABLE) : le DMA-330 n'est pas modélisé, la fin de transfert n'arrive jamais et le cœur reste
        en `__WFE`. None (défaut) : aucun patch. `console_uart` : UART visée (défaut : `printf_uart` de la carte).
        `camera_image` : image (.npy, ou .png si Pillow est installé) écrite par le CPI simulé dans le frame buffer du
        firmware à chaque capture ; None : gris uni 0x80. Voir `load_camera_image` et docs/FIDELITE.md.
        `se_mock` : Secure Enclave factice (liens MHU `<cœur>_secpu_n` / `secpu_<cœur>_n` en écho : la requête revient
        comme réponse). Sans lui, les `SERVICES_*` du SDK Alif n'ont pas de réponse (timeout). Voir docs/FIDELITE.md."""
        self.se_mock = se_mock
        if isinstance(stub_fn, str):
            stub_fn = stub_fn.split(",")
        self.stub_fn = [n.strip() for n in (stub_fn or []) if n.strip()]
        self.stubbed_fns: list[str] = []
        self.camera_image = load_camera_image(camera_image) if camera_image else None
        self.uart_tx_bypass = uart_tx_bypass
        self.skip_busy_loops = skip_busy_loops
        self.advance_immediately = advance_immediately
        self.board = board or boardmod.load()
        self.console_uart = console_uart or self.board_default_console(self.board)
        self._renode = Path(renode) if renode else toolchain.renode_binary()
        self._port = port
        self._images: list[Image] = []
        self._mon: Monitor | None = None
        self._readers: dict[str, _UartReader] = {}
        self._lines: list[UartLine] = []
        self._text: dict[str, str] = {}
        self._lock = threading.Lock()
        self._vtime = 0.0
        self._booted = False
        self._running = False
        self._painted: dict[str, tuple[int, int]] = {}
        self._wm_low: dict[str, int] = {}
        self._wm_full_at: dict[str, float] = {}   # dernier balayage complet (horloge monotone)
        self._log_off = 0
        self._scan_lock = threading.Lock()
        self._mhu_q: list[MhuEvent] = []
        self._npu_q: list[dict] = []
        self._aborts: list[str] = []
        self._unmapped_q: list[UnmappedAccess] = []
        self._unmapped_faults: list[UnmappedAccess] = []
        self._periph_blocks: set[int] | None = None
        self._t0 = 0.0  # temps virtuel (brut) au dé-halt : la machine tourne à vide pendant l'armement du MPU
        self._workdir: Path | None = None
        self._profiles: dict[str, Path] = {}  # cœur -> fichier CollapsedStack du profiler Renode
        self._cpus = {c.id: boardmod.renode_cpu_name(c.id) for c in self.board.cores if c.executable}

    @staticmethod
    def board_default_console(b: boardmod.Board) -> str:
        return b.info.get("printf_uart") or "uart4"

    # -- cycle de vie
    def __enter__(self) -> "Session":
        try:
            self._open()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _open(self) -> None:
        if self._mon is not None:
            return
        if self._renode is None or not Path(self._renode).is_file():
            raise SimError("sim.renode_missing")
        # Démarrage du monitor : le port libre choisi peut être pris entre-temps (autre session/processus) ; on
        # réessaie avec un autre port (3 essais) sauf si l'appelant en impose un. Seul le DÉMARRAGE est rejoué :
        # une commande qui échoue ensuite (vrai échec fonctionnel) n'est jamais rejouée.
        last: SimError | None = None
        for attempt in range(1 if self._port else 3):
            port = self._port or _free_port()
            self._workdir = WORK / f"s{os.getpid()}_{port}"
            self._workdir.mkdir(parents=True, exist_ok=True)
            try:
                self._mon = Monitor(Path(self._renode), port, self._workdir / "renode.log", _new_journal(port))
                break
            except SimError as e:
                last = e
        else:
            raise last
        m = self._mon
        m.cmd('mach create "e7"')
        m.cmd(f"machine LoadPlatformDescription @{self._rel(REPL)}")
        m.cmd(f"machine LoadPlatformDescription @{self._rel(stubs.write(self.board, self._workdir / 'stubs', self.se_mock, self._start_npu_worker(), self.camera_image))}")
        if self.advance_immediately:
            m.cmd("emulation SetAdvanceImmediately true")
        # Lecture d'un stub avant le boot. Cycle 4 : mesurée SANS effet sur le palier de ~5 s (voir SPIKE_RENODE.md
        # « Palier de boot ») ; conservée, inoffensive (quelques ms).
        warm = next((p for p in self.board.peripherals if p.type == "counter" and p.attrs.get("role") == "read"), None)
        if warm is not None:
            m.cmd(f"sysbus ReadDoubleWord {warm.base:#x}")
        for cid, cpu in self._cpus.items():
            # approximation CPI = 1 : 1 instruction par cycle à la fréquence du modèle (400 / 160 MHz).
            # Renode vaut 100 MIPS par défaut, sans lien avec la fréquence.
            m.cmd(f"{cpu} PerformanceInMips {self.board.core(cid).freq_hz // 1_000_000}")
            m.cmd(f"{cpu} IsHalted true")  # rien ne s'exécute avant l'armement du MPU / le dé-halt
        for p in self.board.peripherals:
            if p.type == "uart16550":
                port_u = self._create_terminal(p.name)
                m.cmd(f"connector Connect sysbus.{p.name} term_{p.name}")
                r = _UartReader(self, p.name, port_u)
                r.start()
                self._readers[p.name] = r

    def _create_terminal(self, uart: str) -> int:
        """Crée le terminal socket de l'UART sur un port libre ; si Renode ne peut pas s'y lier (port pris
        entre le choix et la liaison), nouvel essai avec un autre port (5 essais)."""
        err: SimError | None = None
        for _ in range(5):
            port = _free_port()
            try:
                self._mon.cmd(f'emulation CreateServerSocketTerminal {port} "term_{uart}"')
                return port
            except SimError as e:
                err = e
                try:  # le terminal a pu être créé à moitié : on le retire avant de réessayer
                    self._mon.cmd(f'emulation RemoveTerminal "term_{uart}"')
                except SimError:
                    pass
        raise SimError("sim.uart_no_port", uart=uart, error=err)

    def _start_npu_worker(self) -> int | None:
        """Worker Ethos-U55 (e7twin.npu_exec.worker) ; None si numpy/Vela manquent (le NPU reste alors non mappé)."""
        try:
            import numpy  # noqa: F401
            import ethosu.mlw_codec  # noqa: F401
            from e7twin.npu_exec.worker import WorkerClient
            self._npu_worker = WorkerClient()
            self._npu_worker.start()
            return self._npu_worker.sock.getpeername()[1]
        except Exception as e:  # noqa: BLE001 - extra optionnel `npu`
            self._npu_worker = None
            print(f"NPU Ethos-U55 non émulé (worker indisponible : {e})", file=sys.stderr)
            return None

    def close(self) -> None:
        if getattr(self, "_npu_worker", None) is not None:
            self._npu_worker.close()
            self._npu_worker = None
        if self._mon is not None:
            self._disable_profilers()
        for r in self._readers.values():
            r.stop()
        self._readers.clear()
        if self._mon is not None:
            self._mon.close()
            self._mon = None
        self._running = False

    # -- chemins
    def _rel(self, p: Path) -> str:
        p = Path(p).resolve()
        try:
            return p.relative_to(REPO).as_posix()
        except ValueError:  # hors dépôt : copie dans le dossier de travail (chemin relatif sans espace)
            dst = self._workdir / p.name
            shutil.copyfile(p, dst)
            return dst.relative_to(REPO).as_posix()

    # -- chargement
    def load_elf(self, core: str, path: str | Path, *, force_core: bool = False) -> None:
        """`force_core` : charge l'ELF sur `core` même si son adresse de liaison désigne un autre slot ATOC."""
        self.load_image(Image(core, Path(path), force_core=force_core))

    def load_image(self, img: Image) -> None:
        if img.core not in self._cpus:
            raise SimError("sim.core_not_exec", core=img.core, allowed=sorted(self._cpus))
        if not Path(img.path).is_file():
            raise SimError("sim.image_missing", path=img.path)
        self._open()
        if self._booted:
            # machine déjà démarrée : recharger par-dessus ferait redémarrer le cœur sur un état sale (RAM, périphériques,
            # temps virtuel non remis à zéro). On repart d'une machine remise à zéro, comme pour un premier chargement.
            self.reset()
        cpu = self._cpus[img.core]
        m = self._mon
        if img.is_elf:
            core, base = assign_core(img.path, self.board, core=img.core if img.force_core else None)
            if core != img.core:
                raise SimError("sim.linked_other_core", name=Path(img.path).name, core=core, img_core=img.core)
            # useVirtualAddress=false : adresses de CHARGEMENT (LMA) ; les ELF du SDK sont liés en TCM
            m.cmd(f"sysbus LoadELF @{self._rel(Path(img.path))} false {cpu}")
            img.vtor = img.vtor if img.vtor is not None else base
        else:
            if img.load_address is None:
                raise SimError("sim.bin_no_addr", path=img.path)
            m.cmd(f"sysbus LoadBinary @{self._rel(Path(img.path))} {img.load_address:#x} {cpu}")
            img.vtor = img.vtor if img.vtor is not None else img.load_address
        m.cmd(f"{cpu} VectorTableOffset {img.vtor:#x}")
        self._images = [i for i in self._images if i.core != img.core] + [img]
        self._booted = False
        self._painted.pop(img.core, None)
        if img.is_elf:
            self.paint_stack(img.core)  # motif 0xDEADBEEF pour mesurer le watermark de pile

    # -- profiler Renode (CollapsedStack ; chemin absolu entre guillemets, sans « @ »)
    def enable_profiler(self, core: str) -> Path:
        self._open()
        path = self._workdir / f"prof_{core}.txt"
        self._mon.cmd(f'{self._cpus[core]} EnableProfiler CollapsedStack "{path.as_posix()}"')
        self._profiles[core] = path
        return path

    def flush_profiler(self, core: str) -> Path | None:
        """Vide le tampon du profiler dans le fichier et le renvoie (None si non activé)."""
        path = self._profiles.get(core)
        if path is not None:
            self._mon.cmd(f"{self._cpus[core]} FlushProfiler")
        return path

    def disable_profiler(self, core: str) -> None:
        if self._profiles.pop(core, None) is not None:
            self._mon.cmd(f"{self._cpus[core]} DisableProfiler")

    def _disable_profilers(self) -> None:
        """DisableProfiler sur tous les cœurs profilés ; erreurs ignorées (moniteur mort, profiler déjà arrêté)."""
        for core in list(self._profiles):
            try:
                self.disable_profiler(core)
            except Exception:
                self._profiles.pop(core, None)

    # -- exécution
    def _boot(self) -> None:
        """MPU armé, contournements SDK, puis dé-halt des cœurs `boot` (SP/PC lus dans la table des vecteurs)."""
        m = self._mon
        m.cmd("start")  # cœurs encore halted : la machine tourne mais rien ne s'exécute
        started = [i for i in self._images if i.boot]
        for img in started:
            cpu = self._cpus[img.core]
            for line in mpu_prime(self.board, cpu, img.core):
                m.cmd(line)
            if img.is_elf:
                # MPU_Setup() du SDK commence par désarmer le MPU puis continue d'exécuter en MRAM : fault dans
                # tlib (cf. mpu_prime). On le court-circuite : sa 1re instruction (en MRAM simulée) devient `bx lr`
                # (0x4770). Pas de hook Python : le 1er hook initialisait IronPython pendant ~5 s réelles, avec le
                # temps virtuel figé, au milieu du boot. FIDELITE.md.
                addr = _elf_symbol(Path(img.path), "MPU_Setup")
                if addr is not None:
                    m.cmd(f"sysbus WriteWord {addr:#x} 0x4770")
                # sys_busy_loop_us() : `movs r0, #0 ; bx lr` (0x2000 0x4770). Même technique que MPU_Setup.
                addr = _elf_symbol(Path(img.path), "sys_busy_loop_us") if self.skip_busy_loops else None
                if addr is not None:
                    m.cmd(f"sysbus WriteDoubleWord {addr & ~1:#x} 0x47702000")
                if self.uart_tx_bypass:
                    self._patch_uart_tx(m, Path(img.path))
        if self.stub_fn:
            self._patch_stub_fns(m, [Path(i.path) for i in started if i.is_elf])
        self._t0 = 0.0
        self._t0 = self.virtual_time()  # origine du temps virtuel = instant du dé-halt
        self._vtime = 0.0
        for img in started:
            m.cmd(f"{self._cpus[img.core]} IsHalted false")
        self._booted = True

    def _patch_stub_fns(self, m: "Monitor", paths: list[Path]) -> None:
        """`stub_fn` : 1re instruction de chaque fonction nommée → `bx lr` (0x4770), dans la LMA (la fonction peut être
        copiée en TCM après le dé-halt). Fonction introuvable dans toutes les images : SimError. Avertissement visible."""
        missing = []
        done: list[str] = []
        for name in self.stub_fn:
            hit = False
            for p in paths:
                f = _elf_func(p, name)
                if f is None:
                    continue
                m.cmd(f"sysbus WriteWord {f[2]:#x} 0x4770")
                hit = True
            (done if hit else missing).append(name)
        if missing:
            raise SimError("sim.stub_fn_missing", names=', '.join(missing))
        self.stubbed_fns = done
        print(f"AVERTISSEMENT : fonctions neutralisées (bx lr) : {', '.join(done)} - ne reflète pas la carte "
              f"(contournement --stub-fn, voir docs/FIDELITE.md)", file=sys.stderr, flush=True)

    def _patch_uart_tx(self, m: "Monitor", path: Path) -> None:
        """Remplace la fonction `uart_tx_bypass` de l'image (dans sa LMA, avant la copie en TCM) par `UART_TX_BYPASS_CODE`."""
        f = _elf_func(path, self.uart_tx_bypass)
        if f is None:
            return
        va, size, lma = f
        uart = next((p for p in self.board.peripherals if p.name == self.console_uart and p.type == "uart16550"), None)
        if uart is None:
            raise SimError("sim.console_uart_unknown", uart=self.console_uart)
        code = UART_TX_BYPASS_CODE + uart.base.to_bytes(4, "little")
        if va % 4 or (size and size < len(code)):
            raise SimError("sim.bypass_too_short", fn=self.uart_tx_bypass, va=va, size=size)
        for i in range(0, len(code), 4):
            m.cmd(f"sysbus WriteDoubleWord {lma + i:#x} {int.from_bytes(code[i:i + 4], 'little'):#x}")

    def start(self) -> None:
        self._open()
        if not self._images:
            raise SimError("sim.no_image")
        if not self._booted:
            self._boot()
        else:
            self._mon.cmd("start")
        self._running = True
        self._started_at = time.monotonic()

    def pause(self) -> None:
        if self._mon is not None:
            self._mon.cmd("pause")
            self._running = False

    def set_advance_immediately(self, on: bool) -> None:
        """Bascule à chaud le mode « accéléré » (temps virtuel non calé sur le temps réel). Valable en marche
        comme en pause ; la valeur survit à `reset()` (la machine Renode n'est pas recréée)."""
        on = bool(on)
        if self._mon is not None:
            self._mon.cmd(f"emulation SetAdvanceImmediately {'true' if on else 'false'}")
        self.advance_immediately = on

    def reset(self) -> None:
        """Remet la machine à zéro et recharge les images (état identique à un premier `start`)."""
        self._open()
        m = self._mon
        m.cmd("pause")
        self._disable_profilers()
        m.cmd("machine Reset")
        self._booted = False
        for cpu in self._cpus.values():
            m.cmd(f"{cpu} IsHalted true")
        imgs, self._images = self._images, []
        for img in imgs:
            self.load_image(img)
        with self._lock:
            self._lines.clear()
            self._text = {k: "" for k in self._text}
        self._running = False

    def _settle(self) -> None:
        """Attend `MEM_SETTLE_S` après `start` avant toute pause/lecture mémoire : un accès monitor dans les premiers
        ms d'exécution fige définitivement le temps virtuel de Renode 1.17 (cause du test_real_ui_sequence_...)."""
        if self._running:
            left = self.MEM_SETTLE_S - (time.monotonic() - getattr(self, "_started_at", 0.0))
            if left > 0:
                time.sleep(left)

    def read_mem(self, addr: int, size: int, core: str | None = None) -> bytes:
        """Lit `size` octets à `addr`. Sans `core` : vue du bus système (adresses globales, y compris les
        alias des TCM) ; avec `core` : vue de ce cœur (TCM locales à 0x0 / 0x20000000)."""
        self._open()
        ctx = f" {self._cpus[core]}" if core else ""
        out = bytearray()
        # Émulation en marche : pause le temps de la lecture. Des `ReadBytes` sur une machine qui tourne, dans les
        # premières centaines de ms du boot, figent durablement le temps virtuel de Renode 1.17 (vu via SimSource :
        # stack_watermark au 1er échantillon, avant la bascule en mode accéléré).
        self._settle()
        pause = self._running
        if pause:
            self._mon.cmd("pause")
        try:
            while len(out) < size:
                n = min(4096, size - len(out))
                txt = self._mon.cmd(f"sysbus ReadBytes {addr + len(out):#x} {n}{ctx}")
                got = bytes(int(x, 16) for x in re.findall(r"0x[0-9A-Fa-f]{1,2}\b", txt))
                if len(got) != n:
                    raise SimError(f"lecture mémoire invalide à {addr + len(out):#x} ({len(got)}/{n} octets)")
                out += got
        finally:
            if pause:
                self._mon.cmd("start")
        return bytes(out)

    _FB_BPP = {"ARGB8888": 4, "RGBA8888": 4, "RGB888": 3, "RGB565": 2, "ARGB1555": 2, "ARGB4444": 2, "AL44": 1, "AL8": 1}

    def set_camera_frame(self, w: int, h: int, data: bytes) -> None:
        """Remplace l'image de la caméra simulée à chaud : le CPI la relit à la capture suivante (date de modification).
        `data` : w*h octets RAW8 (mosaïque Bayer GRBG). Écriture atomique (temporaire + `os.replace`, quelques essais
        sur PermissionError : Renode peut lire le fichier au même moment). Avant `start`, devient l'image de départ."""
        w, h = int(w), int(h)
        data = bytes(data)
        if w <= 0 or h <= 0 or len(data) != w * h:
            raise ValueError(f"trame caméra : {len(data)} octets reçus, {w}x{h} = {w * h} attendus")
        self.camera_image = (w, h, data)
        if self._workdir is None:
            return
        d = self._workdir / "stubs"
        d.mkdir(parents=True, exist_ok=True)
        dst = d / stubs.CAMERA_FRAME_FILE
        tmp = d / f"{stubs.CAMERA_FRAME_FILE}.{os.getpid()}.{threading.get_ident()}.tmp"
        tmp.write_bytes(w.to_bytes(4, "big") + h.to_bytes(4, "big") + data)
        try:
            for i in range(10):
                try:
                    os.replace(tmp, dst)
                    return
                except PermissionError:
                    if i == 9:
                        raise
                    time.sleep(0.02 * (i + 1))
        finally:
            tmp.unlink(missing_ok=True)

    def read_framebuffer(self, coherent: bool = True) -> dict | None:
        """Image affichée par le CDC200 simulé, ou None si l'écran n'est pas actif.

        Lit dans le stub CDC200 (`board.display`) GLB_CTRL.EN, puis le premier calque dont L_CTRL.EN est levé ;
        renvoie {"width", "height", "format", "pitch", "address", "data"} : `format` = nom du format du calque
        (RGB565 pour l'AppKit), `pitch` = bits 31:16 de CFB_LENGTH, `width` = pitch / octets par pixel,
        `height` = CFB_LINES, `data` = pitch × height octets copiés de `address` (voie `python` du monitor,
        ~5 ms). `coherent` : si l'émulation tourne, elle est mise en pause le temps de la copie puis reprise
        (sinon la copie, non atomique, chevauche les écritures du firmware). Même en pause, l'état copié peut
        être un dessin en cours (comme sur carte sans double tampon). Un seul calque, sans mélange ni fenêtre."""
        self._open()
        d = self.board.display
        if not d or "controller" not in d:
            return None
        base, regs = d["controller"]["base"], d["controller"]["registers"]

        def rd(a: int) -> int:
            return int(self._mon.cmd(f"sysbus ReadDoubleWord {a:#x}").strip().split()[-1], 0)

        if not rd(base + regs["glb_ctrl"]["offset"]) >> regs["glb_ctrl"]["enable_bit"] & 1:
            return None
        for n in range(d["controller"]["layers"]):
            lb = base + regs["layer_base"] + n * regs["layer_stride"]
            if rd(lb + regs["layer_ctrl"]["offset"]) >> regs["layer_ctrl"]["enable_bit"] & 1:
                break
        else:
            return None
        fmt = d["controller"]["pixel_formats"].get(rd(lb + regs["layer_pix_format"]))
        bpp = self._FB_BPP.get(fmt)
        addr = rd(lb + regs["layer_cfb_addr"])
        pitch = rd(lb + regs["layer_cfb_length"]) >> 16
        height = rd(lb + regs["layer_cfb_lines"])
        if bpp is None or not pitch or not height:
            return None
        size = pitch * height
        f = (self._workdir / "fb_capture.bin").resolve()
        self._settle()
        pause = coherent and self._running
        if pause:
            self._mon.cmd("pause")
        try:
            # chemin ABSOLU (le répertoire courant de l'interpréteur `python` est celui de Renode), guillemets simples
            self._mon.cmd(f'python "System.IO.File.WriteAllBytes(\'{f.as_posix()}\', '
                          f'self.Machine.SystemBus.ReadBytes({addr:#x}, {size}))"')
        finally:
            if pause:
                self._mon.cmd("start")
        data = f.read_bytes()
        f.unlink()
        if len(data) != size:
            raise SimError(f"capture framebuffer invalide ({len(data)}/{size} octets à {addr:#x})")
        return {"width": pitch // bpp, "height": height, "format": fmt, "pitch": pitch, "address": addr, "data": data}

    # -- mesures (agent 05) : instructions, pile, MHU, fautes
    def executed_instructions(self, core: str) -> int:
        """ExecutedInstructions seul (1 commande monitor) : lecture légère pour le sondage des métriques."""
        self._open()
        return int(self._mon.cmd(f"{self._cpus[core]} ExecutedInstructions"), 0)

    def cpu_stats(self, core: str) -> dict:
        """{instructions, halted_or_wfi, pc} d'un cœur, d'après l'état du CPU Renode.

        `instructions` = ExecutedInstructions (ne croît pas en WFI) ; `halted_or_wfi` = cœur halted, ou PC sur/juste
        après un WFI/WFE (heuristique : Renode 1.17 n'expose pas l'état WFI en lecture)."""
        self._open()
        cpu, m = self._cpus[core], self._mon
        instr = int(m.cmd(f"{cpu} ExecutedInstructions"), 0)
        pc = int(m.cmd(f"{cpu} PC"), 0)
        halted = m.cmd(f"{cpu} IsHalted").strip().lower() == "true"
        if not halted:
            for a in (pc, pc - 2):
                try:
                    hw = int(m.cmd(f"sysbus ReadWord {a:#x} {cpu}"), 0)
                except SimError:
                    continue
                if hw in (0xBF30, 0xBF20):  # WFI / WFE
                    halted = True
        return {"instructions": instr, "halted_or_wfi": halted, "pc": pc}

    STACK_PATTERN = 0xDEADBEEF
    WM_FULL_SCAN_S = 10.0  # période du balayage complet du watermark de pile (temps réel)
    MEM_SETTLE_S = 0.5  # délai après `start` avant toute lecture mémoire en marche (cf. read_mem)

    def _stack_bounds(self, core: str) -> tuple[int, int] | None:
        """(__StackLimit, SP initial) du cœur, lus dans l'ELF et la table des vecteurs ; None si absents."""
        img = next((i for i in self._images if i.core == core), None)
        if img is None or not img.is_elf:
            return None
        limit = _elf_symbol(Path(img.path), "__StackLimit")
        if limit is None:
            return None
        sp = int.from_bytes(self.read_mem(img.vtor, 4), "little")
        return (limit, sp) if limit < sp else None

    def paint_stack(self, core: str) -> bool:
        """Écrit 0xDEADBEEF entre `__StackLimit` et le SP initial (appelé au chargement). False si l'ELF
        n'a pas de `__StackLimit` (ex. firmwares du spike)."""
        b = self._stack_bounds(core)
        if b is None:
            return False
        limit, sp = b
        f = self._workdir / f"stack_{core}.bin"
        f.write_bytes(self.STACK_PATTERN.to_bytes(4, "little") * ((sp - limit) // 4))
        self._mon.cmd(f"sysbus LoadBinary @{self._rel(f)} {limit:#x} {self._cpus[core]}")
        self._painted[core] = (limit, sp)
        self._wm_low.pop(core, None)
        self._wm_full_at.pop(core, None)
        return True

    def stack_watermark(self, core: str) -> int | None:
        """Octets de pile utilisés (plus haute profondeur atteinte) depuis la peinture, ou None si non peinte."""
        if core not in self._painted:
            return None
        limit, sp = self._painted[core]
        pat = self.STACK_PATTERN.to_bytes(4, "little")
        # Incrémental : la pile ne fait que descendre ; `low` = plus bas mot déjà vu utilisé. On ne relit que la
        # fenêtre juste sous `low` (1 lecture de 1 Kio au lieu de toute la pile) et on l'étend tant qu'elle est entamée.
        low = self._wm_low.get(core)
        if low is None:  # première lecture : pile entière
            self._wm_full_at[core] = time.monotonic()
            data = self.read_mem(limit, sp - limit, core)
            for i in range(0, len(data), 4):
                if data[i:i + 4] != pat:
                    self._wm_low[core] = limit + i
                    return sp - (limit + i)
            self._wm_low[core] = sp
            return 0
        # Balayage complet de [limit, low) : fenêtre de 1 Kio insuffisante si la pile saute de plus (grand tableau local
        # peu écrit : la zone juste sous `low` reste intacte, la descente est plus bas). Fait en un seul read_mem (une
        # pause), à l'arrêt/pause (gratuit : pas de pause à poser) et au plus toutes les WM_FULL_SCAN_S s réelles.
        now = time.monotonic()
        if low > limit and (not self._running or now - self._wm_full_at.get(core, 0.0) >= self.WM_FULL_SCAN_S):
            self._wm_full_at[core] = now
            data = self.read_mem(limit, low - limit, core)
            hit = next((i for i in range(0, len(data), 4) if data[i:i + 4] != pat), None)
            if hit is not None:
                low = limit + hit
                self._wm_low[core] = low
            return sp - low
        while low > limit:
            lo = max(limit, low - 1024)
            data = self.read_mem(lo, low - lo, core)
            hit = next((i for i in range(0, len(data), 4) if data[i:i + 4] != pat), None)
            if hit is None:
                break
            low = lo + hit
            self._wm_low[core] = low
            if hit != 0:
                break
        return sp - low

    def _scan_log(self) -> None:
        """Lit les lignes NOUVELLES du log Renode (incrémental) et en extrait événements MHU, aborts CPU et accès
        non mappés. Le log peut devenir très gros (récursion folle) : on ne le relit jamais en entier."""
        try:
            log = self._mon.log_path if self._mon is not None else self._workdir / "renode.log"
            with log.open("rb") as f:
                with self._scan_lock:
                    f.seek(self._log_off)
                    chunk = f.read()
                    end = chunk.rfind(b"\n") + 1  # n'avale que des lignes complètes
                    self._log_off += end
                    text = chunk[:end].decode("utf-8", "replace")
                    for ln in text.splitlines():
                        if "MHU_EVT" in ln:
                            m = _MHU_EVT.search(ln)
                            if m:
                                self._mhu_q.append(MhuEvent(int(m["t"]) / 1e6 - self._t0, m["kind"], m["link"], m["src"],
                                                            m["dst"], int(m["ch"]), int(m["val"], 16)))
                        elif "NPU_JOB" in ln:
                            m = _NPU_JOB.search(ln)
                            if m and len(self._npu_q) < 100_000:
                                self._npu_q.append({
                                    "core": m["core"], "t_start": round(int(m["t0"]) / 1e6 - self._t0, 6),
                                    "t_end": round(int(m["t1"]) / 1e6 - self._t0, 6), "ok": m["ok"] == "1",
                                    "ops": int(m["ops"]), "real_ms": float(m["ms"]),
                                    "cycles_placeholder": int(m["cyc"]),
                                    # job synchrone : le temps NPU est nul en temps virtuel, t_end - t_start n'est pas la durée sur carte
                                    "duree_virtuelle_fidele": False})
                        elif "CPU abort" in ln:
                            self._aborts.append(ln.strip())
                        elif "non existing peripheral" in ln:
                            u = self._parse_unmapped(ln)
                            if u is not None:
                                if len(self._unmapped_q) < 100_000:
                                    self._unmapped_q.append(u)
                                if u.fault and len(self._unmapped_faults) < 1000:
                                    self._unmapped_faults.append(u)
        except (OSError, TypeError):
            return

    def _is_peripheral_space(self, addr: int) -> bool:
        """Adresse dans un espace où des registres existent sur la carte sans être tous modélisés : zone système
        ARM (>= 0xE0000000), région « Peripheral » du plan mémoire par défaut Armv8-M (0x40000000-0x5FFFFFFF),
        ou bloc de 16 Mo contenant un périphérique du modèle de carte (ex. 0x1A... : horloges/PINMUX)."""
        if self._periph_blocks is None:
            self._periph_blocks = {p.base >> 24 for p in self.board.peripherals}
        return addr >= 0xE000_0000 or 0x4000_0000 <= addr < 0x6000_0000 or (addr >> 24) in self._periph_blocks

    def _parse_unmapped(self, ln: str) -> UnmappedAccess | None:
        m = _UNMAPPED.search(ln)
        if m is None:
            return None
        addr = int(m["addr"], 16)
        core = next((c for c, n in self._cpus.items() if n == m["cpu"]), m["cpu"])
        return UnmappedAccess(core, int(m["pc"], 16), m["acc"].lower(), _SIZES[m["sz"]], addr,
                              int(m["val"], 16) if m["val"] else None, not self._is_peripheral_space(addr))

    def mhu_events(self) -> list[MhuEvent]:
        """Messages MHU journalisés depuis le dernier appel (la file est vidée)."""
        self._scan_log()
        with self._scan_lock:
            out, self._mhu_q = self._mhu_q, []
        return out

    def npu_jobs(self) -> list[dict]:
        """Jobs Ethos-U55 journalisés (NPU_JOB) depuis le dernier appel (file vidée, lecture incrémentale du log)."""
        self._scan_log()
        with self._scan_lock:
            out, self._npu_q = self._npu_q, []
        return out

    def unmapped_events(self) -> list[UnmappedAccess]:
        """Accès à une adresse non mappée vus depuis le dernier appel (file vidée) : source des événements
        `unmapped` de la timeline. Seuls ceux hors espace périphériques/système (`fault=True`) comptent comme faute."""
        self._scan_log()
        with self._scan_lock:
            out, self._unmapped_q = self._unmapped_q, []
        return out

    def virtual_time(self) -> float:
        """Temps virtuel écoulé (s), interrogé via `machine GetTimeSourceInfo`."""
        if self._mon is None:
            return self._vtime
        mt = _VTIME.search(self._mon.cmd("machine GetTimeSourceInfo"))
        if mt:
            h, mi, s, ns = mt.groups()
            self._vtime = int(h) * 3600 + int(mi) * 60 + int(s) + int(ns.ljust(9, "0")[:9]) / 1e9 - self._t0
        return self._vtime

    # -- UART
    def _core_of(self, uart: str) -> str:
        """Cœur auquel attribuer une ligne : LPUART -> m55_he ; sinon le cœur démarré (HP si les deux)."""
        if uart == "lpuart":
            return "m55_he"
        booted = [i.core for i in self._images if i.boot]
        return "m55_hp" if (not booted or "m55_hp" in booted) else booted[0]

    def _on_uart_text(self, reader: _UartReader, text: str) -> None:
        with self._lock:
            self._text[reader.uart] = self._text.get(reader.uart, "") + text
            buf = reader.partial + text
            *done, reader.partial = buf.split("\n")
            for ln in done:
                self._lines.append(UartLine(self._vtime, self._core_of(reader.uart), reader.uart,
                                            ln.rstrip("\r")))

    def uart_lines(self) -> list[UartLine]:
        with self._lock:
            return list(self._lines)

    def uart_text(self, uart: str | None = None) -> str:
        """Texte brut reçu (toutes les UART, ou une seule), y compris la ligne en cours."""
        with self._lock:
            if uart:
                return self._text.get(uart, "")
            return "".join(self._text.values())

    def _aborted(self) -> list[str]:
        """Aborts CPU et accès non mappés fatals vus dans le log (peu coûteux : lecture incrémentale du log)."""
        self._scan_log()
        with self._scan_lock:
            return self._aborts + [str(u) for u in self._unmapped_faults[:1]]

    def faults(self) -> list[Fault]:
        """Fautes détectées : abort Renode (code hors mémoire), lockup, ou HardFault/fautes de bus-usage-mémoire
        (CFSR / HFSR non nuls, lus à `0xE000ED28` / `0xE000ED2C` dans la vue de chaque cœur démarré)."""
        self._scan_log()
        out = []
        with self._scan_lock:
            aborts, unm = list(self._aborts), list(self._unmapped_faults)
        for u in unm[:1]:  # le premier accès fautif suffit ; les suivants sont des conséquences
            out.append(Fault(u.core, "unmapped", u.pc, message=f"{u.access}{u.size * 8} à {u.addr:#010x} "
                             f"(hors mémoire/périphériques ; BusFault sur la carte, {len(unm)} accès journalisés)"))
        for ln in aborts:
            m = re.search(r"\] (\w+): CPU abort \[PC=(0x[0-9A-Fa-f]+)\]: (.*)", ln)
            core = next((c for c, n in self._cpus.items() if m and n == m[1]), "?")
            out.append(Fault(core, "abort", int(m[2], 16) if m else None, message=m[3] if m else ln))
        if self._mon is not None and self._booted:
            for img in self._images:
                if not img.boot:
                    continue
                cpu = self._cpus[img.core]
                try:
                    cfsr = int(self._mon.cmd(f"sysbus ReadDoubleWord 0xE000ED28 {cpu}"), 0)
                    hfsr = int(self._mon.cmd(f"sysbus ReadDoubleWord 0xE000ED2C {cpu}"), 0)
                    pc = int(self._mon.cmd(f"{cpu} PC"), 0)
                except SimError:
                    continue
                if cfsr or hfsr:
                    out.append(Fault(img.core, "hardfault", pc, cfsr, hfsr))
        return out

    def run_until(self, pattern: str, timeout: float) -> bool:
        """True si `pattern` (regex, sinon texte littéral) apparaît sur une UART avant `timeout` s réelles."""
        try:
            rx = re.compile(pattern)
        except re.error:
            rx = re.compile(re.escape(pattern))
        end = time.time() + timeout
        while True:
            with self._lock:
                texts = list(self._text.values())
            if any(rx.search(t) for t in texts):
                return True
            if time.time() >= end or self._aborted():
                return False
            time.sleep(0.05)


_PORT_LOCK = threading.Lock()
_PORTS_GIVEN: set[int] = set()


def _free_port() -> int:
    """Port TCP libre. Jamais deux fois le même dans ce processus (le port est libéré avant d'être réutilisé par
    Renode : sans cette garde, deux appels rapprochés peuvent renvoyer le même numéro) ; la course avec un AUTRE
    processus est traitée par les nouveaux essais de `Session._open` / `_create_terminal`."""
    with _PORT_LOCK:
        for _ in range(50):
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
            if port not in _PORTS_GIVEN:
                _PORTS_GIVEN.add(port)
                return port
    raise SimError("aucun port TCP libre")


# ------------------------------------------------------------------ image caméra

def load_camera_image(path: str | Path) -> tuple[int, int, bytes]:
    """Image -> (largeur, hauteur, niveaux de gris 8 bits) pour le CPI simulé. `.npy` (2D, ou 3D : moyenne des canaux ;
    flottants dans [0, 1] mis à l'échelle) ; `.png` seulement si Pillow est installé."""
    import numpy as np
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"image caméra introuvable : {p}")
    if p.suffix.lower() == ".npy":
        a = np.load(p)
    else:
        try:
            from PIL import Image as _PILImage
        except ImportError as e:
            raise RuntimeError("--camera-image : seuls les .npy sont lisibles sans Pillow (pip install pillow)") from e
        a = np.asarray(_PILImage.open(p).convert("L"))
    if a.ndim == 3:
        a = a[..., :3].mean(axis=2)
    if a.ndim != 2:
        raise ValueError(f"image caméra : forme {a.shape} non gérée (2D ou HxWxC attendu)")
    if a.dtype.kind == "f":
        a = a * 255.0 if a.max() <= 1.0 else a
    a = np.clip(a, 0, 255).astype(np.uint8)
    return int(a.shape[1]), int(a.shape[0]), a.tobytes()


# ------------------------------------------------------------------ point d'entrée CLI

def main(elfs: list[str], hp: str | None, he: str | None, atoc: str | None,
         headless: bool, expect: str | None, timeout: float, *, uart_tx_bypass: str | None = None,
         console_uart: str | None = None, se_mock: bool = False, camera_image: str | None = None,
         stub_fn: str | None = None) -> int:
    """`e7twin run` : 0 si `expect` apparaît sur une UART avant `timeout`, 1 sinon (ou abort CPU),
    2 en cas d'erreur d'environnement (Renode absent, ELF introuvable, image invalide)."""
    out = sys.stdout
    if hasattr(out, "reconfigure"):
        out.reconfigure(encoding="utf-8", errors="replace")
    try:
        b = boardmod.load()
        images: list[Image] = []
        if atoc:
            images += parse_atoc(atoc, b)
        for core, p in (("m55_hp", hp), ("m55_he", he)):
            if p:
                images.append(Image(core, Path(p), force_core=True))  # cœur choisi par l'utilisateur : pas de déduction
        for p in elfs or []:
            core, _ = assign_core(p, b)
            images.append(Image(core, Path(p)))
        if not images:
            print("erreur : aucune image (elfs, --hp, --he ou --atoc)", file=sys.stderr)
            return 2
        if not headless:
            print("note : seul le mode headless est disponible (pas d'interface Renode)", file=sys.stderr)
        seen = {}
        for img in images:
            if img.core in seen:
                print(f"erreur : deux images pour {img.core}", file=sys.stderr)
                return 2
            seen[img.core] = img
        with Session(b, uart_tx_bypass=uart_tx_bypass, console_uart=console_uart, se_mock=se_mock,
                     camera_image=camera_image, stub_fn=stub_fn) as s:
            for img in images:
                s.load_image(img)
            s.start()
            shown = 0
            end = time.time() + timeout
            found = False
            while time.time() < end:
                lines = s.uart_lines()
                for ln in lines[shown:]:
                    print(f"[{ln.uart}] {ln.text}", flush=True)
                shown = len(lines)
                if expect is not None and s.run_until(expect, 0):
                    found = True
                    break
                if s._aborted():
                    break
                time.sleep(0.05)
            time.sleep(0.15)  # laisse arriver la fin de la ligne en cours
            lines = s.uart_lines()
            for ln in lines[shown:]:
                print(f"[{ln.uart}] {ln.text}", flush=True)
            for uart, r in sorted(s._readers.items()):
                if r.partial.strip():  # ligne non terminée par un saut de ligne
                    print(f"[{uart}] {r.partial.rstrip()}", flush=True)
            for f in s.faults():
                print(f"FAULT : {f}", file=sys.stderr)
            if expect is None:
                return 1 if s.faults() else 0
            return 0 if (found or s.run_until(expect, 0)) else 1
    except (SimError, boardmod.BoardError, FileNotFoundError) as e:
        print(f"erreur : {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main([], None, None, None, True, None, 5))
