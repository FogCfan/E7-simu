"""Worker NPU (e7twin.npu_exec.worker) de bout en bout : sous-processus réel, protocole TCP, fausse mémoire.

Le périphérique IronPython `e7twin/renode/py/e7_ethosu.py` n'est PAS testé ici (il exige Renode ; pas encore branché).
"""
import importlib.util
import json
import struct
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("ethosu.mlw_codec", reason="extra optionnel `npu` (ethos-u-vela) absent")

from e7twin.npu_exec import cms as cmsmod  # noqa: E402
from e7twin.npu_exec.worker import WorkerClient, WorkerError  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "npu" / "exec"
MRAM, SRAM = 0x8000_0000, 0x0800_0000
AIDGE_MODEL = Path(r"C:\Dev\AIDGE\alif_aidge_sdk\examples\mobilenetv2\export_hp\output\model_vela.tflite")


class FakeMem:
    """Fausse mémoire du simulateur : régions {base: bytearray}, lecture/écriture par adresse."""

    def __init__(self, regions):
        self.r = regions

    def _find(self, a, n):
        for base, buf in self.r.items():
            if base <= a and a + n <= base + len(buf):
                return buf, a - base
        raise KeyError(hex(a))

    def read(self, a, n):
        buf, o = self._find(a, n)
        return bytes(buf[o:o + n])

    def write(self, a, data):
        buf, o = self._find(a, len(data))
        buf[o:o + len(data)] = data


@pytest.fixture(scope="module")
def worker():
    with WorkerClient() as w:
        yield w
        pid = w.proc.pid
    assert w.proc is None            # fermé proprement
    try:
        import psutil
        assert not psutil.pid_exists(pid)
    except ImportError:
        pass


def _case(name):
    d = np.load(FIX / f"{name}.npz")
    return d, json.loads(d["meta"].tobytes())


def _job(w, d, m, k, raw_cms=False, cop=None):
    mem = FakeMem({MRAM: bytearray(d["weights"].tobytes()), SRAM: bytearray(m["arena_size"] + 64)})
    x = d["x"][k]
    mem.write(SRAM + m["in_off"], x.tobytes())
    payload = cop if cop is not None else d["cop"].tobytes()
    if raw_cms:
        words = cmsmod.parse_cop(payload).cms
        payload = struct.pack(f"<{len(words)}I", *words)
    res = w.run(payload, [MRAM, SRAM] + [0] * 6, [(0, len(d["weights"].tobytes()), True), (1, m["arena_size"] + 64, False)],
                mem.read)
    for a, b in res.writes:
        mem.write(a, b)
    y = d["y"][k]
    return res, np.frombuffer(mem.read(SRAM + m["out_off"], y.size), dtype=np.int8).reshape(y.shape)


@pytest.mark.parametrize("name", ["conv3x3_s2_pad", "dw3x3_s2", "add_residual"])
def test_fixture_through_worker_is_bit_exact(worker, name):
    d, m = _case(name)
    for k in range(len(d["x"])):
        res, y = _job(worker, d, m, k)
        assert np.array_equal(y, d["y"][k])
    assert res.cycles > 0 and res.writes
    assert all(a >= SRAM for a, _ in res.writes)          # seules des plages de l'arena sont renvoyées


def test_raw_command_stream_without_cop_header(worker):
    d, m = _case("conv1x1")
    _, y = _job(worker, d, m, 0, raw_cms=True)             # comme QBASE sur le matériel : flux brut
    assert np.array_equal(y, d["y"][0])


def test_ro_region_cached_by_cms_hash(worker):
    d, m = _case("conv1x1")
    calls = []
    mem = FakeMem({MRAM: bytearray(d["weights"].tobytes()), SRAM: bytearray(m["arena_size"] + 64)})

    def read(a, n):
        calls.append(a)
        return mem.read(a, n)
    args = (d["cop"].tobytes(), [MRAM, SRAM] + [0] * 6, [(0, len(d["weights"].tobytes()), True), (1, m["arena_size"] + 64, False)], read)
    worker.run(*args)
    worker.run(*args)
    assert calls.count(MRAM) <= 1                          # les poids ne sont relus qu'une fois (ou déjà en cache)


def test_corrupt_command_stream_returns_error_and_worker_survives(worker):
    d, m = _case("conv1x1")
    with pytest.raises(WorkerError) as e:
        worker.run(b"\xff" * 64, [MRAM, SRAM] + [0] * 6, [(1, 256, False)], lambda a, n: bytes(n))
    assert e.value.kind in ("Decode", "Unsupported", "Internal", "Bus")
    _, y = _job(worker, d, m, 0)                           # le worker répond encore
    assert np.array_equal(y, d["y"][0])


def test_corrupt_weights_do_not_kill_the_caller(worker):
    d, m = _case("conv3x3_s1")
    w = bytearray(d["weights"].tobytes())
    for i in range(0, len(w), 3):
        w[i] ^= 0xA5                                       # flux de poids corrompu : erreur OU plantage natif du décodeur
    d2 = {"weights": np.frombuffer(bytes(w), dtype=np.uint8), "cop": d["cop"] ^ 0, "x": d["x"], "y": d["y"]}
    try:
        _job(worker, d2, m, 0)
    except WorkerError as e:
        assert e.kind in ("Decode", "Unsupported", "Internal", "Bus", "WorkerCrash")
    _, y = _job(worker, d, m, 0)                           # worker vivant ou relancé automatiquement
    assert np.array_equal(y, d["y"][0])


def test_worker_killed_is_restarted():
    with WorkerClient() as w:
        w.start()
        w.proc.kill()
        w.proc.wait()
        d, m = _case("conv1x1")
        _, y = _job(w, d, m, 0)                            # relance transparente avant le job
        assert np.array_equal(y, d["y"][0]) and w.restarts >= 1


def test_worker_dying_mid_job_is_reported_then_restarted():
    d, m = _case("conv1x1")
    with WorkerClient() as w:
        w.start()
        real = w._call
        def dying(text):
            w.proc.kill(); w.proc.wait(); w.proc.poll = lambda: None   # meurt pendant l échange (poll() trompé)
            return real(text)
        w._call = dying
        with pytest.raises(WorkerError) as e:
            _job(w, d, m, 0)
        assert e.value.kind == "WorkerCrash"
        w._call = real
        _, y = _job(w, d, m, 0)
        assert np.array_equal(y, d["y"][0])


@pytest.mark.skipif(not AIDGE_MODEL.exists(), reason="SDK AIDGE absent")
def test_mobilenetv2_job_matches_in_process_executor(worker):
    spec = importlib.util.spec_from_file_location("run_npu_model", Path(__file__).parents[1] / "scripts" / "run_npu_model.py")
    try:
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        cop, weights, arena, in_off, out_off, in_shape, out_shape = mod.load_vela(AIDGE_MODEL)
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"lecture du modèle Vela impossible : {e}")
    from e7twin.npu_exec.engine import Executor
    from e7twin.npu_exec.memory import Regions, SparseBus
    x = np.random.default_rng(3).integers(-128, 128, size=in_shape).astype(np.int8)
    bus = SparseBus()
    bus.map(MRAM, weights)
    ref = bus.map(SRAM, arena + 64)
    ref[in_off:in_off + x.size] = x.tobytes()
    Executor(Regions(bus, [MRAM, SRAM])).run_cop(cop)
    mem = FakeMem({MRAM: bytearray(weights), SRAM: bytearray(arena + 64)})
    mem.write(SRAM + in_off, x.tobytes())
    res = worker.run(cop, [MRAM, SRAM] + [0] * 6, [(0, len(weights), True), (1, arena + 64, False)], mem.read)
    for a, b in res.writes:
        mem.write(a, b)
    n = int(np.prod(out_shape))
    assert mem.read(SRAM + out_off, n) == bytes(ref[out_off:out_off + n])


# --- Périphérique e7_ethosu.py SOUS RENODE (valide IronPython, ReadBytes/WriteBytes, OnGPIO, offsets) ---------------

@pytest.mark.skipif(__import__("e7twin.toolchain", fromlist=["find"]).find("renode") is None, reason="Renode absent")
def test_ethosu_peripheral_in_renode_runs_conv_bit_exact(tmp_path):
    from e7twin import board as boardmod, sim
    d, m = _case("conv1x1")
    words = cmsmod.parse_cop(d["cop"].tobytes()).cms
    work = Path(__file__).parents[1] / "build" / "npu_periph_test"
    work.mkdir(parents=True, exist_ok=True)
    (work / "w.bin").write_bytes(d["weights"].tobytes())
    (work / "x.bin").write_bytes(d["x"][0].tobytes())
    (work / "cms.bin").write_bytes(struct.pack(f"<{len(words)}I", *words))
    CMS, NPU = 0x0810_0000, 0x400E_1000
    with sim.Session(boardmod.load()) as s:
        s._open()
        mon, cpu = s._mon, s._cpus["m55_hp"]
        wr = lambda off, v: mon.cmd(f"sysbus WriteDoubleWord {NPU + off:#x} {v:#x} {cpu}")   # noqa: E731
        rd = lambda off: int(mon.cmd(f"sysbus ReadDoubleWord {NPU + off:#x} {cpu}"), 0)       # noqa: E731
        assert rd(0) == 0x10066001 and rd(0x28) == 0x3008
        for f, a in (("w", MRAM), ("x", SRAM + m["in_off"]), ("cms", CMS)):
            mon.cmd(f"sysbus LoadBinary @{s._rel(work / (f + '.bin'))} {a:#x}")
        wr(0x10, CMS); wr(0x20, len(words) * 4); wr(0x80, MRAM); wr(0x88, SRAM)
        wr(0x08, 1)
        assert rd(4) & 0x22 == 0x22 and rd(4) & 0x10 == 0       # irq_raised + cmd_end_reached, pas d'erreur
        assert rd(0x1A0) > 0
        y = d["y"][0]
        assert np.array_equal(np.frombuffer(s.read_mem(SRAM + m["out_off"], y.size), dtype=np.int8).reshape(y.shape), y)
        wr(0x08, 2)                                               # clear_irq
        assert rd(4) & 0x2 == 0


def test_npu_dump_env_writes_first_and_last_job(tmp_path, monkeypatch):
    """`E7TWIN_NPU_DUMP=<dossier>` : job_first (RW avant) et job_last (RW après) ; le sous-processus hérite de la variable."""
    monkeypatch.setenv("E7TWIN_NPU_DUMP", str(tmp_path))
    d, m = _case("conv3x3_s2_pad")
    with WorkerClient() as w:
        _job(w, d, m, 0)
        _job(w, d, m, 0)
    first, last = np.load(tmp_path / "job_first.npz"), np.load(tmp_path / "job_last.npz")
    assert int(first["job"]) == 0 and int(last["job"]) == 1
    x = d["x"][0].tobytes()
    assert first["rw1"][m["in_off"]:m["in_off"] + len(x)].tobytes() == x
    assert first["cms"].size == last["cms"].size > 0


def test_npu_job_log_line_is_parsed_into_job_dict():
    from e7twin import sim
    m = sim._NPU_JOB.search("12:00 [INFO] ethos: NPU_JOB core=m55_hp t_start_us=1500000 t_end_us=1500000 ok=1 ops=204 real_ms=80.5 cycles=408000")
    assert m and m["core"] == "m55_hp" and int(m["ops"]) == 204 and float(m["ms"]) == 80.5


def test_worker_reports_ops_and_real_ms(worker):
    d, m = _case("conv1x1")
    res, _ = _job(worker, d, m, 0)
    assert res.ops >= 1 and res.real_ms > 0
