"""Génère l'overlay Renode des périphériques Python (stubs) de E7 Twin (agent 04).

`write(board, outdir)` produit `<outdir>/stubs.repl`, à charger APRÈS `e7.repl` (généré par l'agent 01) :
  * un `Python.PythonPeripheral` « regfile » par bloc `sysctrl` global du modèle de carte
    (CLKCTL, CGU, PINMUX, AON, VBAT, ANA, …) : lecture = dernière valeur écrite (| bits ready) ;
  * un MHU fonctionnel par lien (e7_mhu.py, voir `mhu_links`) : TX d'un cœur -> IRQ du RX de l'autre ;
  * un stub « uartdw » par UART : registres DesignWare au-delà du 16550 standard (USR : TX FIFO vide) ;
  * un HWSEM (REQ/REL) : verrou matériel à propriétaire (`platform_init` y attend `GetCount()`) ;
  * un `Python.PythonPeripheral` « counter » par bloc `counter` (S32K, REFCLK) : base de temps des
    `sys_busy_loop_*` du SDK, adossée au temps virtuel de Renode.
Aucune adresse ici : tout vient de `board.load()`. Les bits « ready/locked » découverts à l'exécution
sont dans `READY` ci-dessous (clé = nom du bloc -> {offset: masque}) et documentés dans
docs/SPIKE_RENODE.md / docs/FIDELITE.md.
"""

from __future__ import annotations

import re
from pathlib import Path

from e7twin.board import NS16550_WINDOW, Board, renode_cpu_name

STUB_SCRIPT = Path(__file__).resolve().parent / "py" / "e7_stub.py"
MHU_SCRIPT = Path(__file__).resolve().parent / "py" / "e7_mhu.py"
ETHOSU_SCRIPT = Path(__file__).resolve().parent / "py" / "e7_ethosu.py"
I2C_SCRIPT = Path(__file__).resolve().parent / "py" / "e7_i2c.py"
CPI_SCRIPT = Path(__file__).resolve().parent / "py" / "e7_cpi.py"
CAMERA_FRAME_FILE = "camera_frame.bin"
CAMERA_BPP = 1   # octets/pixel du frame buffer CPI : RAW8 SUPPOSE (non sourcé ; voir FIDELITE.md)
NPU_ID = 0x10066001            # SPIKE_NPU.md §2.3 : valeur de l'OPTIMIZER_CONFIG émise par Vela dans le modèle
NPU_ARENA_MAX = 0x200000       # arena TFLM du SDK AIDGE (2 Mio)
# registre CONFIG : macs_per_cc (bits 3:0 = log2(MAC/2 par cycle) : 256 MAC -> 8, 128 MAC -> 7)... U55-256 = 0x3008 (§2.3) ;
# le HE (128 MAC) est DEDUIT (macs 7, SHRAM 24 Ko = 0x1807), non sourcé : voir E7_FAITS.md
NPU_CONFIG = {256: 0x00003008, 128: 0x00001807}

# bloc -> {offset: bits forcés à 1 en lecture}. Rempli au fil des blocages du SDK (voir SPIKE_RENODE.md).
READY: dict[str, dict[int, int]] = {}


def _script_file(name: str, params: dict, outdir: Path, body: Path | None = None) -> Path:
    """Écrit `<outdir>/<bloc>.py` = paramètres + corps de e7_stub.py.

    Un fichier par bloc plutôt qu'un `exec` : dans Renode, le code `exec`é perd les méthodes
    d'extension de `self` (WarningLog, Log), et `filename:` exige un chemin absolu.
    """
    head = "".join(f"{k} = {v!r}\n" for k, v in params.items())
    path = outdir / f"{name}.py"
    path.write_text(
        # IronPython 2.7 (Renode 1.17) exige la déclaration d'encodage dès qu'il y a du non-ASCII
        "# -*- coding: utf-8 -*-\n# GENERE par e7twin/renode/stubs.py : ne pas editer.\n" + head
        + (body or STUB_SCRIPT).read_text(encoding="utf-8"),
        encoding="utf-8", newline="\n",
    )
    return path


def mhu_links(board: Board) -> dict[str, dict]:
    """Appariement des MHU par attribut `link` du modèle de carte.

    Renvoie {lien: {"tx": Peripheral | None, "rx": Peripheral | None}}. Un lien complet a son TX sur un
    cœur et son RX sur l'autre (ex. `m55hp_m55he_0` : TX HP 0x40090000, RX HE 0x40080000) ; les liens vers
    les A32 et le SE n'ont qu'une extrémité (l'autre cœur n'est pas simulé).
    """
    links: dict[str, dict] = {}
    for p in board.peripherals:
        if p.type in ("mhu_tx", "mhu_rx"):
            slot = links.setdefault(p.attrs["link"], {"tx": None, "rx": None})
            role = p.type[4:]
            if slot[role] is not None:
                raise ValueError(f"lien MHU {p.attrs['link']} : deux extrémités {role}")
            slot[role] = p
    return links


def _se_mock_links(links: dict[str, dict]) -> dict[str, dict]:
    """Fusionne, par cœur et par numéro, le lien TX vers le SE (`<cœur>_secpu_<n>`) et le lien RX depuis le SE
    (`secpu_<cœur>_<n>`) en UN lien « écho » `se_<cœur>_<n>` : la requête écrite par le cœur revient comme réponse
    (même valeur = adresse du paquet) et acquitte l'émetteur. SE factice : voir docs/FIDELITE.md."""
    out: dict[str, dict] = {}
    used: set[str] = set()
    for name, ends in links.items():
        m = re.fullmatch(r"(m55_?\w+?)_secpu_(\d+)", name)
        peer_name = f"secpu_{m[1]}_{m[2]}" if m else None
        if m and ends["tx"] is not None and peer_name in links and links[peer_name]["rx"] is not None:
            out[f"se_{m[1]}_{m[2]}"] = {"tx": ends["tx"], "rx": links[peer_name]["rx"], "se": True}
            used |= {name, peer_name}
    return {**{k: v for k, v in links.items() if k not in used}, **out}


def _mhu_overlay(board: Board, outdir: Path, se_mock: bool = False) -> list[str]:
    L: list[str] = []
    links = mhu_links(board)
    if se_mock:
        links = _se_mock_links(links)
    for link, ends in links.items():
        eps, peer = [], {"tx": None, "rx": None}
        for role in ("tx", "rx"):
            p = ends[role]
            if p is None:
                continue
            core = p.visible_to[0]
            peer[role] = core
            eps.append({"role": role, "base": p.base, "core": core,
                        "nvic": "nvic_" + core.split("_", 1)[1], "irq": p.irq[core], "cpu": renode_cpu_name(core)})
        if ends.get("se"):
            peer = {"tx": peer["tx"], "rx": "se"}  # événements : <cœur> -> se (envoi), se -> <cœur> (acquittement)
        script = _script_file("mhu_" + link, {"LINK": link, "ENDPOINTS": eps, "PEER": peer}, outdir, MHU_SCRIPT)
        regs = ";\n".join(f"    sysbus new Bus.BusPointRegistration {{ address: 0x{e['base']:08x}; cpu: {e['cpu']} }}"
                          for e in eps)
        L += [f"mhu_{link}: Python.PythonPeripheral @ {{", regs, "}",
              "    size: 0x1000", "    initable: true", f'    filename: "{script.resolve().as_posix()}"', ""]
    return L


def _npu_overlay(board: Board, outdir: Path, port: int) -> list[str]:
    """Ethos-U55 de chaque M55 : périphérique Python local au cœur, qui délègue au worker `e7twin.npu_exec.worker`."""
    mems = [(r.base, r.end) for r in board.memories if not r.local and not r.alias_of]
    L: list[str] = []
    for p in board.peripherals:
        if p.type != "ethos-u55":
            continue
        for core in p.visible_to:
            if core not in {c.id for c in board.cores if c.executable}:
                continue
            nvic = "nvic_" + core.split("_", 1)[1]
            params = {"NPU_CONFIG": NPU_CONFIG[p.attrs.get("macs", 256)], "NPU_ID": NPU_ID, "WORKER_PORT": port,
                      "MEMS": mems, "ARENA_MAX": NPU_ARENA_MAX, "NPU_CORE": core, "NVIC": nvic, "IRQ_NUMBER": p.irq[core]}
            script = _script_file(p.name, params, outdir, ETHOSU_SCRIPT)
            L += [f"{p.name}: Python.PythonPeripheral @ {{",
                  f"    sysbus new Bus.BusPointRegistration {{ address: 0x{p.base:08x}; cpu: {renode_cpu_name(core)} }}",
                  "}", f"    size: 0x{p.size:x}", "    initable: true", f'    filename: "{script.resolve().as_posix()}"', ""]
    return L


# Capteur caméra simulé sur l'I2C1 (SDK AIDGE : third_party/cmsis-alif/components/Source/arx3A0_camera_sensor.c)
ARX3A0_I2C_ADDR = 0x36            # L42 ARX3A0_CAMERA_SENSOR_SLAVE_ADDR
ARX3A0_CHIP_ID_REG = 0x3000       # L45 ARX3A0_CHIP_ID_REGISTER
ARX3A0_CHIP_ID = 0x0353           # L46 ARX3A0_CHIP_ID_REGISTER_VALUE (lu sur 2 octets, grand-boutiste)


def _i2c_overlay(board: Board, outdir: Path) -> list[str]:
    """I2C1 DesignWare (maître) avec le capteur ARX3A0 en esclave : FIFO/IRQ cohérents, NACK pour toute autre adresse."""
    L: list[str] = []
    execs = {c.id for c in board.cores if c.executable}
    for p in board.peripherals:
        if p.type != "i2c":
            continue
        cores = [c for c in p.irq if c in execs]
        params = {"BLOCK": p.name, "SLAVES": {ARX3A0_I2C_ADDR: "arx3a0"},
                  "SENSOR_REGS": {ARX3A0_CHIP_ID_REG: ARX3A0_CHIP_ID >> 8, ARX3A0_CHIP_ID_REG + 1: ARX3A0_CHIP_ID & 0xFF},
                  "NVICS": ["nvic_" + c.split("_", 1)[1] for c in cores],
                  "IRQ_NUMBER": p.irq[cores[0]] if cores else 0}  # même ligne sur HP et HE (soc.h)
        script = _script_file(p.name, params, outdir, I2C_SCRIPT)
        L += [f"{p.name}: Python.PythonPeripheral @ sysbus 0x{p.base:08x}",
              f"    size: 0x{p.size:x}", "    initable: true", f'    filename: "{script.resolve().as_posix()}"', ""]
    return L


def _cpi_overlay(board: Board, outdir: Path, camera_image: tuple[int, int, bytes] | None) -> list[str]:
    """CPI : capture instantanée d'une image fixe dans le frame buffer programmé par le firmware (voir e7_cpi.py)."""
    L: list[str] = []
    execs = {c.id for c in board.cores if c.executable}
    for p in board.peripherals:
        if p.type != "cpi":
            continue
        cores = [c for c in p.irq if c in execs]
        # Chemin de trame toujours passé : le CPI le relit si sa date change (Session.set_camera_frame) ;
        # fichier absent = gris uni.
        f = outdir / CAMERA_FRAME_FILE
        if camera_image:
            w, h, data = camera_image
            f.write_bytes(w.to_bytes(4, "big") + h.to_bytes(4, "big") + bytes(data))
        elif f.exists():
            f.unlink()
        img = f.resolve().as_posix()
        params = {"BLOCK": p.name, "NVICS": ["nvic_" + c.split("_", 1)[1] for c in cores],
                  "IRQ_NUMBER": p.irq[cores[0]] if cores else 0, "IMAGE": img, "BPP": CAMERA_BPP}
        script = _script_file(p.name, params, outdir, CPI_SCRIPT)
        L += [f"{p.name}: Python.PythonPeripheral @ sysbus 0x{p.base:08x}",
              f"    size: 0x{p.size:x}", "    initable: true", f'    filename: "{script.resolve().as_posix()}"', ""]
    return L


CDC_HW_VER = 0x00010000  # valeur inventée non nulle : le vrai CDC_HW_VER n'est pas sourcé (voir FIDELITE.md)


def _display_overlay(board: Board, outdir: Path) -> list[str]:
    """CDC200 (regfile : le pilote SDK n'attend rien) et DSI (regfile + DSI_PHY_STATUS prêt), depuis `board.display`.

    Lus par l'hôte via `Session.read_framebuffer()` ; aucun pixel n'est émulé ici (pas de balayage ni de mélange).
    """
    d = board.display
    if not d or "controller" not in d or "dsi" not in d:
        return []
    cdc, dsi = d["controller"], d["dsi"]
    regs = cdc["registers"]
    L: list[str] = []
    specs = [
        ("cdc200", cdc, {"FIXED": {regs["hw_ver"]: CDC_HW_VER, regs["lcnt"]: cdc["layers"]}, "READY": {}}),
        ("dsi", dsi, {"FIXED": {}, "READY": {dsi["registers"]["phy_status"]["offset"]:
                                             dsi["registers"]["phy_status"]["ready_bits"]}}),
    ]
    for name, blk, extra in specs:
        script = _script_file(name, {"KIND": "regfile", "BLOCK": name, **extra}, outdir)
        L += [f"{name}: Python.PythonPeripheral @ sysbus 0x{blk['base']:08x}",
              f"    size: 0x{blk['size']:x}", "    initable: true", f'    filename: "{script.resolve().as_posix()}"', ""]
    return L


def generate(board: Board, outdir: Path, se_mock: bool = False, npu_port: int | None = None,
             camera_image: tuple[int, int, bytes] | None = None) -> str:
    """Texte de l'overlay .repl ; écrit au passage les scripts Python par bloc dans `outdir`."""
    outdir.mkdir(parents=True, exist_ok=True)
    L = [
        "// GÉNÉRÉ par e7twin/renode/stubs.py depuis board/ensemble_e7.yaml : ne pas éditer.",
        "// À charger après e7.repl. Voir docs/FIDELITE.md pour ce que ces stubs approximent.",
        "",
    ]
    L += _mhu_overlay(board, outdir, se_mock)
    L += _display_overlay(board, outdir)
    L += _i2c_overlay(board, outdir)
    L += _cpi_overlay(board, outdir, camera_image)
    if npu_port:
        L += _npu_overlay(board, outdir, npu_port)
    for p in board.peripherals:
        if p.type == "uart16550":
            # registres DesignWare au-delà du 16550 standard (USR, TFL, SRR, DLF, ...)
            base, size = p.base + NS16550_WINDOW, p.size - NS16550_WINDOW
            script = _script_file(p.name + "_dw", {"KIND": "uartdw", "BLOCK": p.name + "_dw",
                                                   "WINDOW": NS16550_WINDOW}, outdir)
            L += [
                f"{p.name}_dw: Python.PythonPeripheral @ sysbus 0x{base:08x}",
                f"    size: 0x{size:x}",
                "    initable: true",
                f'    filename: "{script.resolve().as_posix()}"',
                "",
            ]
            continue
        if p.type == "csi":
            # CSI-2 hôte : regfile ; PHY_STOPSTATE (lanes en état stop) levé pour que DPHY_CSI2.c termine son attente
            ps = p.attrs["phy_stopstate"]
            params = {"KIND": "regfile", "BLOCK": p.name, "READY": {ps["offset"]: ps["ready_bits"]}, "FIXED": {}}
        elif p.type == "hwsem":
            params = {"KIND": "hwsem", "BLOCK": p.name}
        elif p.type in ("gpio", "dma") and not p.local:
            # GPIO4/6/7, LPGPIO, DMA0_SEC : regfile (config de direction/masques écrite par board_gpios_config ;
            # aucune broche ni canal DMA n'est émulé). Journalisés par e7_stub (« pas de zéro silencieux »).
            params = {"KIND": "regfile", "BLOCK": p.name, "READY": READY.get(p.name, {}), "FIXED": {}}
        elif p.type == "sysctrl" and not p.local:
            params = {"KIND": "regfile", "BLOCK": p.name, "READY": READY.get(p.name, {}), "FIXED": {}}
        elif p.type == "counter":
            params = {"KIND": "counter", "BLOCK": p.name, "ROLE": p.attrs["role"],
                      "FREQ": p.attrs["freq_hz"]}
        else:
            continue
        script = _script_file(p.name, params, outdir)
        L += [
            f"{p.name}: Python.PythonPeripheral @ sysbus 0x{p.base:08x}",
            f"    size: 0x{p.size:x}",
            "    initable: true",
            f'    filename: "{script.resolve().as_posix()}"',
            "",
        ]
    return "\n".join(L)


def write(board: Board, outdir: Path, se_mock: bool = False, npu_port: int | None = None,
          camera_image: tuple[int, int, bytes] | None = None) -> Path:
    """Génère `<outdir>/stubs.repl` (+ scripts) et renvoie son chemin."""
    repl = outdir / "stubs.repl"
    repl.write_text(generate(board, outdir, se_mock, npu_port, camera_image), encoding="utf-8", newline="\n")
    return repl
