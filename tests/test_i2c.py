"""Stub I2C1 DesignWare + capteur ARX3A0 (agent 04) : logique pure, sans Renode (le script est exécuté hors Renode)."""

from __future__ import annotations

from pathlib import Path

import pytest

from e7twin import board as B
from e7twin.renode import stubs

SCRIPT = Path(stubs.I2C_SCRIPT)
TAR, DATA, ENABLE, RAW, MASK, STAT, RXFLR, ENSTAT, RX_TL = 0x04, 0x10, 0x6C, 0x34, 0x30, 0x2C, 0x78, 0x9C, 0x38
CLR_INTR, CLR_ABRT, CLR_STOP, ABRT_SRC = 0x40, 0x54, 0x60, 0x80
READ, STOP = 1 << 8, 1 << 9


def _dev(warns=None):
    ns = {"BLOCK": "i2c1"}
    exec(compile(SCRIPT.read_text(encoding="utf-8"), str(SCRIPT), "exec"), ns)
    return ns["DwI2c"]({0x36: "arx3a0"}, {0x3000: 0x03, 0x3001: 0x53}, warns.append if warns is not None else None)


def _chip_id(d):
    d.write(TAR, 0x36)
    for b in (0x30, 0x00):
        d.write(DATA, b)                  # écriture de l'adresse de registre, sans STOP (restart)
    d.write(DATA, READ)
    d.write(DATA, READ | STOP)


def test_enable_status_follows_enable():
    d = _dev()
    assert d.read(ENSTAT) == 0            # c'est ce que la boucle de i2c_master_init() voyait : 0 pour toujours
    d.write(ENABLE, 1)
    assert d.read(ENSTAT) == 1
    d.write(ENABLE, 0)
    assert d.read(ENSTAT) == 0


def test_chip_id_read_returns_0x0353_big_endian():
    d = _dev()
    d.write(ENABLE, 1)
    _chip_id(d)
    assert d.read(RXFLR) == 2
    assert d.read(0x70) & 0x08            # STATUS.RFNE
    assert (d.read(DATA) << 8 | d.read(DATA)) == 0x0353
    assert d.read(RXFLR) == 0
    assert d.read(RAW) & (1 << 9)         # STOP_DET latché


def test_write_then_read_back_with_auto_increment():
    d = _dev()
    d.write(ENABLE, 1)
    d.write(TAR, 0x36)
    for b in (0x01, 0x03, 0xAA, 0xBB):    # registre 0x0103 <- AA BB
        d.write(DATA, b)
    d.write(DATA, 0xCC | STOP)
    assert [d.mem[0x0103], d.mem[0x0104], d.mem[0x0105]] == [0xAA, 0xBB, 0xCC]
    for b in (0x01, 0x04):
        d.write(DATA, b)
    d.write(DATA, READ | STOP)
    assert d.read(DATA) == 0xBB


def test_irq_is_level_from_raw_and_mask_and_cleared_by_clr():
    d = _dev()
    assert d.intr_stat() == 0
    d.write(ENABLE, 1)
    d.write(MASK, 1 << 4)                 # TX_EMPTY démasqué : FIFO TX toujours vide -> ligne levée
    assert d.intr_stat() == 1 << 4
    d.write(MASK, (1 << 2) | (1 << 9))    # RX_FULL | STOP_DET : rien à signaler
    assert d.intr_stat() == 0
    _chip_id(d)                           # 2 octets reçus, RX_TL = 0 -> RX_FULL ; STOP_DET latché
    assert d.intr_stat() == (1 << 2) | (1 << 9)
    d.read(CLR_STOP)
    d.read(DATA); d.read(DATA)
    assert d.intr_stat() == 0
    d.write(RX_TL, 5)
    _chip_id(d)
    assert not d.intr_stat() & (1 << 2)   # 2 octets <= seuil : pas de RX_FULL


def test_unknown_address_is_nacked_with_tx_abrt():
    d = _dev()
    d.write(ENABLE, 1)
    d.write(TAR, 0x5D)                    # GT911 : absent de ce stub
    d.write(DATA, 0x80)
    d.write(DATA, READ | STOP)
    assert d.read(RAW) & (1 << 6) and d.read(ABRT_SRC) == 1
    assert d.read(RXFLR) == 0
    d.read(CLR_ABRT)
    assert not d.read(RAW) & (1 << 6)
    _chip_id(d)                           # le bus se rétablit ensuite
    assert d.read(RXFLR) == 2


def test_unmodelled_register_is_logged_once_not_silent():
    warns: list[str] = []
    d = _dev(warns)
    d.read(0xF4)
    d.read(0xF4)
    assert len(warns) == 1 and "0xF4" in warns[0]


def test_overlay_generated_from_board(tmp_path):
    b = B.load()
    text = stubs.generate(b, tmp_path)
    p = next(x for x in b.peripherals if x.name == "i2c1")
    assert f"i2c1: Python.PythonPeripheral @ sysbus 0x{p.base:08x}" in text and p.base == 0x49011000
    body = (tmp_path / "i2c1.py").read_text(encoding="utf-8")
    assert "IRQ_NUMBER = 133" in body and "NVICS = ['nvic_hp', 'nvic_he']" in body
    assert f"{stubs.ARX3A0_CHIP_ID_REG}: {stubs.ARX3A0_CHIP_ID >> 8}" in body


# --- CPI (caméra) : capture instantanée dans le frame buffer programmé par le firmware -----------------------

CPI_SCRIPT = Path(stubs.CPI_SCRIPT)


def _cpi(image=None, bpp=1):
    ns = {"BLOCK": "cpi"}
    exec(compile(CPI_SCRIPT.read_text(encoding="utf-8"), str(CPI_SCRIPT), "exec"), ns)
    mem: dict[int, bytes] = {}
    return ns["Cpi"](bpp, image, lambda a, d: mem.__setitem__(a, bytes(d))), mem


def _program(c, addr=0x2000_0000, w=8, h=4):
    c.write(0x08, 1 | (1 << 16))                 # CAM_INTR_ENA : STOP | VSYNC
    c.write(0x28, w | ((h - 1) << 16))           # CAM_VIDEO_FCFG : largeur, lignes - 1 (Driver_CPI.c L705-706)
    c.write(0x30, addr)                          # CAM_FRAME_ADDR


def test_cpi_snapshot_writes_grey_frame_and_raises_stop():
    c, mem = _cpi()
    _program(c)
    assert not c.level()
    c.write(0x00, (1 << 12) | (1 << 4) | 1)       # FIFO_CLK_SEL | SNAPSHOT | START
    assert mem[0x2000_0000] == b"\x80" * 32 and c.last == (0x2000_0000, 8, 4)
    assert c.read(0x04) == 1 and c.level() and not c.read(0x00) & 4   # STOP levé, BUSY retombé
    c.write(0x04, 1)                              # acquittement
    assert c.read(0x04) == 0 and not c.level()


def test_cpi_resamples_image_and_video_mode_raises_vsync():
    c, mem = _cpi(image=(2, 2, bytes([10, 20, 30, 40])))
    _program(c, w=4, h=4)
    c.write(0x00, 1)                              # pas de SNAPSHOT : vidéo
    assert mem[0x2000_0000] == bytes([10, 10, 20, 20] * 2 + [30, 30, 40, 40] * 2)
    assert c.read(0x04) == 1 << 16


def test_cpi_start_without_frame_address_is_logged_not_silent():
    warns = []
    ns = {"BLOCK": "cpi"}
    exec(compile(CPI_SCRIPT.read_text(encoding="utf-8"), str(CPI_SCRIPT), "exec"), ns)
    c = ns["Cpi"](1, None, lambda a, d: None, warns.append)
    c.write(0x00, 1)
    assert c.frames == 0 and warns


def test_overlay_cpi_and_csi_generated_from_board(tmp_path):
    b = B.load()
    text = stubs.generate(b, tmp_path, camera_image=(2, 1, b"\x01\x02"))
    assert "cpi: Python.PythonPeripheral @ sysbus 0x49030000" in text
    assert "csi2: Python.PythonPeripheral @ sysbus 0x49033000" in text
    assert "IRQ_NUMBER = 345" in (tmp_path / "cpi.py").read_text(encoding="utf-8")
    assert "READY = {76: 65539}" in (tmp_path / "csi2.py").read_text(encoding="utf-8")
    assert (tmp_path / "camera_frame.bin").read_bytes() == (2).to_bytes(4, "big") + (1).to_bytes(4, "big") + b"\x01\x02"


def test_load_camera_image_npy(tmp_path):
    import numpy as np
    from e7twin import sim
    np.save(tmp_path / "a.npy", np.array([[0.0, 1.0], [0.5, 0.0]]))
    assert sim.load_camera_image(tmp_path / "a.npy") == (2, 2, bytes([0, 255, 127, 0]))
    np.save(tmp_path / "rgb.npy", np.full((3, 5, 3), 90, np.uint8))
    assert sim.load_camera_image(tmp_path / "rgb.npy")[:2] == (5, 3)


def test_make_bayer_npy_miroir_horizontal_et_motif_grbg():
    """Image asymétrique : le tampon caméra est miroité en horizontal, le motif GRBG est conservé."""
    import importlib.util
    import numpy as np
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("mkbayer", Path(__file__).resolve().parents[1] / "scripts" / "make_bayer_npy.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    rgb = np.zeros((4, 8, 3), np.uint8)
    rgb[:, 0, :] = 200            # colonne blanche à gauche seulement
    plain = mod.to_bayer_grbg(rgb, mirror=False)
    mir = mod.to_bayer_grbg(rgb, mirror=True)
    assert plain[:, 0].min() == 200 and plain[:, 7].max() == 0
    assert mir[:, 7].min() == 200 and mir[:, 0].max() == 0          # à droite après miroir
    assert np.array_equal(mod.mirror_bayer(plain)[:, 1:], mir[:, 1:]) or mod.mirror_bayer(plain)[:, 6].min() == 200
    # le motif GRBG est conservé : un canal rouge pur n'apparaît qu'en (ligne paire, colonne impaire)
    red = np.zeros((4, 8, 3), np.uint8); red[..., 0] = 255
    mr = mod.to_bayer_grbg(red, mirror=True)
    assert (mr[0::2, 1::2] == 255).all() and mr.sum() == 255 * (mr[0::2, 1::2].size)


def _cpi_ns():
    ns = {"BLOCK": "cpi"}
    exec(compile(CPI_SCRIPT.read_text(encoding="utf-8"), str(CPI_SCRIPT), "exec"), ns)
    return ns


def _frame_file(w, h, data):
    return w.to_bytes(4, "big") + h.to_bytes(4, "big") + bytes(data)


def test_cpi_recharge_image_modifiee_et_garde_l_ancienne_si_tronquee(tmp_path):
    import os
    ns = _cpi_ns()
    f = tmp_path / "frame.bin"
    f.write_bytes(_frame_file(2, 1, b"\x01\x02"))

    def mtime(p):
        return os.stat(p).st_mtime_ns if os.path.exists(p) else None

    imgf = ns["ImageFile"](str(f), mtime, lambda p: open(p, "rb").read())
    written = []
    c = ns["Cpi"](1, imgf.poll(), lambda a, d: written.append(bytes(d)), None, imgf.poll)
    c.write(0x28, 2 | (0 << 16)); c.write(0x30, 0x1000); c.write(0x00, 1 | 16)
    assert written[-1] == b"\x01\x02"
    f.write_bytes(_frame_file(2, 1, b"\x09\x08"))
    os.utime(f, ns=(1, os.stat(f).st_mtime_ns + 10**9))
    c.write(0x00, 1 | 16)
    assert written[-1] == b"\x09\x08"
    f.write_bytes(_frame_file(2, 1, b"\x05"))           # tronqué : on garde la précédente, sans lever
    os.utime(f, ns=(1, os.stat(f).st_mtime_ns + 10**9))
    c.write(0x00, 1 | 16)
    assert written[-1] == b"\x09\x08" and c.frames == 3
    f.unlink()                                           # fichier absent : image conservée
    c.write(0x00, 1 | 16)
    assert written[-1] == b"\x09\x08"


def test_set_camera_frame_taille_et_atomicite(tmp_path):
    from e7twin import sim
    s = sim.Session.__new__(sim.Session)
    s._workdir = tmp_path
    s.camera_image = None
    with pytest.raises(ValueError):
        s.set_camera_frame(2, 2, b"\x00\x01\x02")
    s.set_camera_frame(2, 1, b"\x01\x02")
    dst = tmp_path / "stubs" / stubs.CAMERA_FRAME_FILE
    assert dst.read_bytes() == _frame_file(2, 1, b"\x01\x02")
    s.set_camera_frame(2, 1, b"\x03\x04")
    assert dst.read_bytes() == _frame_file(2, 1, b"\x03\x04")
    assert [p.name for p in dst.parent.iterdir()] == [stubs.CAMERA_FRAME_FILE]      # aucun temporaire résiduel
    # PermissionError transitoire : réessayé
    import os
    real, n = os.replace, [0]

    def flaky(a, b):
        n[0] += 1
        if n[0] < 3:
            raise PermissionError("verrou")
        return real(a, b)
    os.replace = flaky
    try:
        s.set_camera_frame(2, 1, b"\x05\x06")
    finally:
        os.replace = real
    assert dst.read_bytes() == _frame_file(2, 1, b"\x05\x06") and n[0] == 3


def test_cpi_met_en_cache_la_trame_reechantillonnee():
    ns = _cpi_ns()
    calls, written = [], []
    real = ns["make_frame"]
    ns["make_frame"] = lambda *a: (calls.append(1), real(*a))[1]      # Cpi résout make_frame dans ns
    c = ns["Cpi"](1, (2, 1, bytearray(b"\x01\x02")), lambda a, d: written.append(bytes(d)))
    c.write(0x28, 4); c.write(0x30, 0x1000)
    c.write(0x00, 1 | 16); c.write(0x00, 1 | 16)
    assert len(calls) == 1 and written[0] == written[1] == b"\x01\x01\x02\x02"
    c.image = (2, 1, bytearray(b"\x07\x08"))                          # nouvelle image : recalcul
    c.write(0x00, 1 | 16)
    assert len(calls) == 2 and written[2] == b"\x07\x07\x08\x08"
