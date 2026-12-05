"""Exécuteur Ethos-U55 (e7twin.npu_exec) contre la référence TOSA.

Les fixtures `tests/fixtures/npu/exec/*.npz` sont produites par `scripts/gen_npu_cases.py`
(venv AIDGE) : ce test ne lit qu'elles, il n'exige ni AIDGE ni TOSA. Il exige `numpy` et
`ethos-u-vela` (extra `npu`, pour `mlw_codec`) ; sans eux il est sauté.
"""
import json
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("ethosu.mlw_codec", reason="extra optionnel `npu` (ethos-u-vela) absent")

from e7twin.npu_exec import cms, formats, weights  # noqa: E402
from e7twin.npu_exec.engine import Executor, UnsupportedOp  # noqa: E402
from e7twin.npu_exec.memory import BusFault, Regions, SparseBus  # noqa: E402
from e7twin.npu_exec import ops_conv  # noqa: E402
from e7twin.npu_exec.ops_conv import rescale  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "npu" / "exec"
CASES = sorted(p.stem for p in FIX.glob("*.npz"))
MRAM, SRAM = 0x8000_0000, 0x0800_0000   # adresses de la carte (docs/E7_FAITS.md) : BASEP0 poids, BASEP1 arena


def load(name):
    d = np.load(FIX / f"{name}.npz")
    return d, json.loads(d["meta"].tobytes())


def setup(d, m, weights_bytes=None):
    bus = SparseBus()
    bus.map(MRAM, weights_bytes if weights_bytes is not None else d["weights"].tobytes())
    arena = bus.map(SRAM, m["arena_size"] + 64)
    return Executor(Regions(bus, [MRAM, SRAM])), arena


def infer(ex, arena, d, m, k):
    x = d["x"][k]
    arena[m["in_off"]:m["in_off"] + x.size] = x.tobytes()
    ex.run_cop(d["cop"].tobytes())
    y = d["y"][k]
    return np.frombuffer(bytes(arena[m["out_off"]:m["out_off"] + y.size]), dtype=np.int8).reshape(y.shape)


def test_fixtures_present_and_small():
    assert {"conv1x1", "conv3x3_s1", "conv3x3_s2", "conv3x3_pad", "dw3x3_s1", "dw3x3_s2", "maxpool2x2_s2",
            "avgpool2x2_s2", "gap7x7", "mul_scalar", "mul_channel", "add_residual"} <= set(CASES)
    assert sum(p.stat().st_size for p in FIX.glob("*.npz")) < 150_000
    assert max(p.stat().st_size for p in FIX.glob("*.npz")) < 15_000           # quelques ko chacune


@pytest.mark.parametrize("name", CASES)
def test_op_bit_exact_with_tosa(name):
    d, m = load(name)
    ex, arena = setup(d, m)
    for k in range(len(d["x"])):               # entrée aléatoire, saturation, petites valeurs
        got = infer(ex, arena, d, m, k)
        assert np.array_equal(got, d["y"][k]), f"{name}[{k}] : écart max {np.abs(got.astype(int) - d['y'][k]).max()}"


@pytest.mark.parametrize("name", CASES)
def test_reference_is_not_trivial(name):
    """Garde-fou : une référence constante ou nulle ne prouverait rien."""
    d, _ = load(name)
    y = d["y"]
    assert len(np.unique(y)) > 8 and y.std() > 1
    assert (y != 0).mean() > 0.2 or "relu" in name


@pytest.mark.parametrize("name", ["dw3x3_s1", "add_residual", "gap7x7"])
def test_corrupted_scale_is_detected_t3(name):
    """Garde-fou T3 : la comparaison voit une échelle/biais altéré (octet 1 du flux d'échelles, hors mlw)."""
    d, m = load(name)
    w = bytearray(d["weights"].tobytes())
    ops = [o for o in cms.iter_ops(cms.parse_cop(d["cop"].tobytes()).cms) if o.name in ("OP_CONV", "OP_DEPTHWISE")]
    off = ops[0].a("SET_SCALE_BASE")
    w[off + 1] ^= 0x7F
    ex, arena = setup(d, m, bytes(w))
    assert not np.array_equal(infer(ex, arena, d, m, 0), d["y"][0])


def test_corrupted_bias_is_detected():
    """Garde-fou : le test compare bien des valeurs. (On ne corrompt pas le flux mlw : le
    décodeur natif de Vela plante le processus sur un flux invalide, voir docs/SPIKE_NPU.md.)"""
    d, m = load("conv3x3_s1")
    w = bytearray(d["weights"].tobytes())
    w[1] ^= 0x7F                                # biais du canal 0 (flux d'échelles en tête)
    ex, arena = setup(d, m, bytes(w))
    got = infer(ex, arena, d, m, 0)
    assert not np.array_equal(got, d["y"][0])


def test_features_covered():
    """Les cas couvrent bien 1x1, 3x3 s1/s2, remplissage, part-kernel et depth-first."""
    seen = {"k": set(), "stride": set(), "pad": False, "part": set()}
    for name in CASES:
        d, _ = load(name)
        for op in cms.iter_ops(cms.parse_cop(d["cop"].tobytes()).cms):
            if op.name != "OP_CONV":
                continue
            k = __import__("e7twin.npu_exec.ops_conv", fromlist=["x"]).kernel_params(op)
            seen["k"].add((k["kh"], k["kw"]))
            seen["stride"].add(k["stride_y"])
            seen["part"].add(k["partkernel"])
            seen["pad"] |= any(op.p(f"SET_IFM_PAD_{s}") for s in ("TOP", "LEFT", "BOTTOM", "RIGHT"))
    assert {(1, 1), (3, 3)} <= seen["k"] and seen["stride"] == {1, 2} and seen["pad"] and seen["part"] == {True, False}


def test_t3_operators_covered_by_fixtures():
    """DEPTHWISE (s1/s2, remplissage), POOL max/avg (remplissage, 7x7), ELEMENTWISE ADD/MUL (scalaire, diffusion HW,
    deux IFM) sont couverts par des fixtures TOSA."""
    seen = set()
    for name in CASES:
        d, _ = load(name)
        for op in cms.iter_ops(cms.parse_cop(d["cop"].tobytes()).cms):
            if op.name == "OP_DEPTHWISE":
                seen.add(("dw", ops_conv.kernel_params(op)["stride_y"]))
            elif op.name == "OP_POOL":
                seen.add(("pool", op.param, op.p("SET_IFM_PAD_TOP") > 0, op.p("SET_KERNEL_WIDTH_M1") + 1))
            elif op.name == "OP_ELEMENTWISE":
                bc = op.p("SET_IFM2_BROADCAST")
                seen.add(("ew", op.param, "scalar" if bc & 0x80 else "hw" if bc & 3 == 3 else "full"))
    assert {("dw", 1), ("dw", 2), ("pool", 0, False, 2), ("pool", 0, True, 3), ("pool", 1, False, 2),
            ("pool", 1, False, 7), ("ew", 1, "full"), ("ew", 0, "scalar"), ("ew", 0, "hw")} <= seen


def test_cop_header_and_decoder():
    d, _ = load("conv1x1")
    cop = cms.parse_cop(d["cop"].tobytes())
    assert cop.config == 0x3008 and cop.id == 0x10066001          # U55-256, ID émis par Vela
    ops = list(cms.iter_ops(cop.cms))
    assert [o.name for o in ops][-1] == "OP_STOP" and any(o.name == "OP_CONV" for o in ops)
    with pytest.raises(cms.CmsError):
        cms.parse_cop(b"\0" * 16)


def test_scale_stream_layout():
    stream = bytearray(20)
    stream[0:5] = (-3 & ((1 << 40) - 1)).to_bytes(5, "little")      # biais -3 (40 bits signé)
    stream[5:9] = (0x40000000).to_bytes(4, "little")
    stream[9] = 0x3F & 33
    stream[10:15] = (123456).to_bytes(5, "little")
    stream[15:19] = (7).to_bytes(4, "little")
    stream[19] = 0xC0 | 5                                            # bits hauts réservés ignorés
    b, s, sh = weights.decode_scales(bytes(stream), 2)
    assert list(b) == [-3, 123456] and list(s) == [0x40000000, 7] and list(sh) == [33, 5]


def test_rescale_rounding_modes():
    acc = np.array([[5, -5, 6, -6, 7, -7]], dtype=np.int64).T.reshape(1, 6)
    one = np.int64(1) << 30                                          # échelle 0,5 avec décalage 31
    s, sh = np.full(6, one), np.full(6, 31)
    nat = rescale(acc, s, sh, 2)[0]       # x/2 arrondi au plus proche, égalités vers +inf
    assert list(nat) == [3, -2, 3, -3, 4, -3]
    trunc = rescale(acc, s, sh, 1)[0]     # plancher
    assert list(trunc) == [2, -3, 3, -3, 3, -4]
    big = rescale(np.array([[1 << 39]], np.int64), np.array([(1 << 32) - 1]), np.array([60]), 2)   # > int64 : repli entiers Python
    assert int(big[0, 0]) == ((1 << 39) * ((1 << 32) - 1) + (1 << 59)) >> 60


@pytest.mark.parametrize("layout", ["NHWC", "NHCWB16"])
def test_feature_map_roundtrip_with_tiles(layout):
    rng = np.random.default_rng(3)
    h, w, c = 5, 7, 21
    fm = formats.FeatureMap(region=1, bases=(0, 0, 0, 0), height0=h, height1=h, width0=w, stride_x=c,
                            stride_y=w * c, stride_c=1, layout="NHWC", elem=1, signed=True, zero_point=0)
    if layout == "NHCWB16":
        fm.stride_x, fm.stride_c, fm.stride_y = 16, 16 * w, w * 32
        fm.layout = layout
    bus = SparseBus()
    bus.map(SRAM, 4096)
    mem = Regions(bus, [0, SRAM])
    v = rng.integers(-128, 128, (h, w, c)).astype(np.int8)
    fm.write(mem, v)
    assert np.array_equal(fm.read(mem, h, w, c), v.astype(np.int64))
    # Ecritures voisines préservées
    bus.write(SRAM + 4000, b"\xaa" * 16)
    fm.write(mem, v)
    assert bus.read(SRAM + 4000, 16) == b"\xaa" * 16


def test_second_tile_addressing():
    """Largeur0/hauteur0 : au-delà, la tuile suivante (BASE1/BASE2) est utilisée."""
    fm = formats.FeatureMap(region=0, bases=(100, 200, 300, 400), height0=2, height1=2, width0=2,
                            stride_x=1, stride_y=2, stride_c=1, layout="NHWC", elem=1, signed=True, zero_point=0)
    a = fm.addresses(4, 4, 1)[:, :, 0]
    assert a[0, 0] == 100 and a[0, 2] == 200 and a[2, 0] == 300 and a[2, 2] == 400


def test_dma_and_unsupported_ops():
    from e7twin.npu_exec.cms import OpContext
    from e7twin.npu_exec.engine import run_dma
    bus = SparseBus()
    bus.map(MRAM, bytes(range(64)))
    bus.map(SRAM, 64)
    mem = Regions(bus, [MRAM, SRAM])
    ctx = OpContext("OP_DMA_START", 0, {"SET_DMA0_SRC_REGION": 0, "SET_DMA0_DST_REGION": 1},
                    {"SET_DMA0_SRC": 8, "SET_DMA0_DST": 4, "SET_DMA0_LEN": 16})
    assert run_dma(ctx, mem) == 16 and bus.read(SRAM + 4, 16) == bytes(range(8, 24))
    with pytest.raises(BusFault):
        mem.read(1, 60, 16)
    ex = Executor(mem)
    lrelu = 0x006 | (5 << 16)       # OP_ELEMENTWISE, mode LRELU : tâche T5
    with pytest.raises(UnsupportedOp):
        ex.run_cms([lrelu, 0x000 | (0xFFFF << 16)])


# --- ELEMENTWISE écrit à la main : aidge ne sait pas quantifier ADD/SUB avec constante ni MIN/MAX, donc pas de
# fixture TOSA pour ces cas. L'oracle ci-dessous est un calcul numpy indépendant de l'exécuteur, d'après la
# formule documentée dans ops_elementwise.py : il vérifie adressage, diffusion, scalaire, inversion et bornes,
# pas la conformité matérielle (voir docs/SPIKE_NPU.md §10).

def _ew_run(mode, a, b, *, bc=0, scalar=0, zps=(0, 0, 0), opa=1, opb=1, scale=(1 << 30, 31), amin=-128, amax=127,
            prec_a=0x1):
    from e7twin.npu_exec.cms import OpContext
    from e7twin.npu_exec.ops_elementwise import run_elementwise
    h, w, c = a.shape
    bus = SparseBus()
    mem_buf = bus.map(SRAM, 4096)
    mem_buf[0:a.size] = a.astype(np.int8).tobytes()
    if b is not None:
        mem_buf[1024:1024 + b.size] = b.astype(np.int8).tobytes()
    r0 = {"SET_IFM_PRECISION": prec_a, "SET_IFM2_PRECISION": 1, "SET_OFM_PRECISION": 0x8101,
          "SET_IFM_REGION": 1, "SET_IFM2_REGION": 1, "SET_OFM_REGION": 1,
          "SET_IFM_DEPTH_M1": c - 1, "SET_OFM_DEPTH_M1": c - 1, "SET_OFM_HEIGHT_M1": h - 1, "SET_OFM_WIDTH_M1": w - 1,
          "SET_IFM_HEIGHT0_M1": h - 1, "SET_IFM_HEIGHT1_M1": h - 1, "SET_IFM_WIDTH0_M1": w - 1,
          "SET_OFM_HEIGHT0_M1": h - 1, "SET_OFM_HEIGHT1_M1": h - 1, "SET_OFM_WIDTH0_M1": w - 1,
          "SET_IFM2_HEIGHT0_M1": h - 1, "SET_IFM2_HEIGHT1_M1": h - 1, "SET_IFM2_WIDTH0_M1": w - 1,
          "SET_IFM_ZERO_POINT": zps[0] & 0xFFFF, "SET_IFM2_ZERO_POINT": zps[1] & 0xFFFF,
          "SET_OFM_ZERO_POINT": zps[2] & 0xFFFF, "SET_IFM2_BROADCAST": bc, "SET_IFM2_SCALAR": scalar & 0xFFFF,
          "SET_ACTIVATION_MIN": amin & 0xFFFF, "SET_ACTIVATION_MAX": amax & 0xFFFF}
    bh, bw, bcc = (1 if bc & 1 else h), (1 if bc & 2 else w), (1 if bc & 4 else c)
    r1 = {"SET_IFM_BASE0": 0, "SET_IFM_STRIDE_X": c, "SET_IFM_STRIDE_Y": w * c, "SET_IFM_STRIDE_C": 1,
          "SET_IFM2_BASE0": 1024, "SET_IFM2_STRIDE_X": bcc, "SET_IFM2_STRIDE_Y": bw * bcc, "SET_IFM2_STRIDE_C": 1,
          "SET_OFM_BASE0": 2048, "SET_OFM_STRIDE_X": c, "SET_OFM_STRIDE_Y": w * c, "SET_OFM_STRIDE_C": 1,
          "SET_OPA_SCALE": opa, "SET_OPB_SCALE": opb, "SET_OFM_SCALE": (scale[1] << 32) | scale[0]}
    run_elementwise(OpContext("OP_ELEMENTWISE", mode, r0, r1), Regions(bus, [0, SRAM]))
    return np.frombuffer(bytes(mem_buf[2048:2048 + a.size]), dtype=np.int8).reshape(a.shape).astype(np.int64)


def _ref_round(v, mult=1 << 30, shift=31):
    return (v * mult + (1 << (shift - 1))) >> shift          # NATURAL, entiers Python/numpy int64


@pytest.fixture
def rnd():
    rng = np.random.default_rng(11)
    return (rng.integers(-128, 128, (5, 6, 7)), rng.integers(-128, 128, (5, 6, 7)))


def test_elementwise_add_full(rnd):
    a, b = rnd
    got = _ew_run(1, a, b, scale=(1 << 30, 30))                                  # ×1 : somme saturée
    assert np.array_equal(got, np.clip(a + b, -128, 127))
    assert (np.abs(a + b) > 127).any()             # la saturation est bien sollicitée


def test_elementwise_add_scalar_zero_points_and_bounds(rnd):
    a, _ = rnd
    got = _ew_run(1, a, None, bc=0x80, scalar=-5, zps=(3, -2, 4), amin=-20, amax=60)
    ref = np.clip(_ref_round((a - 3) + (-5 - -2)) + 4, -20, 60)
    assert np.array_equal(got, ref) and got.min() == -20 and got.max() == 60


def test_elementwise_sub_reverse_and_broadcast(rnd):
    a, _ = rnd
    row = np.random.default_rng(5).integers(-100, 100, (1, 1, 7))                 # diffusion H et W
    assert np.array_equal(_ew_run(2, a, row, bc=3), np.clip(_ref_round(a - row), -128, 127))
    assert np.array_equal(_ew_run(2, a, row, bc=3 | 0x40), np.clip(_ref_round(row - a), -128, 127))
    col = np.random.default_rng(6).integers(-100, 100, (5, 6, 1))                 # diffusion C
    assert np.array_equal(_ew_run(1, a, col, bc=4), np.clip(_ref_round(a + col), -128, 127))


def test_elementwise_mul_min_max(rnd):
    a, b = rnd
    mult, sh = 1 << 30, 38                                                         # ×2^-8
    assert np.array_equal(_ew_run(0, a, b, scale=(mult, sh)), np.clip(_ref_round(a * b, mult, sh), -128, 127))
    assert np.array_equal(_ew_run(3, a, b), np.minimum(a, b))
    assert np.array_equal(_ew_run(4, a, b), np.maximum(a, b))
    assert np.array_equal(_ew_run(4, a, None, bc=0x80, scalar=0, amin=0), np.maximum(a, 0))   # ReLU = MAX(x, 0)


def test_elementwise_advanced_scaling_is_refused(rnd):
    from e7twin.npu_exec.engine import UnsupportedOp  # noqa: F401
    from e7twin.npu_exec.ops_elementwise import UnsupportedElementwise
    a, b = rnd
    with pytest.raises(UnsupportedElementwise):
        _ew_run(1, a, b, prec_a=0x1 | 0x100)


# --- MobileNetV2 complet (opt-in : TOSA + SDK AIDGE requis, ~40 s) -------------------------------------------

AIDGE_PY = Path(r"C:\Dev\AIDGE\alif_aidge_sdk\.venv\Scripts\python.exe")
AIDGE_MODEL = Path(r"C:\Dev\AIDGE\alif_aidge_sdk\examples\mobilenetv2\export_hp\output\model_vela.tflite")


@pytest.mark.skipif(not (AIDGE_PY.exists() and AIDGE_MODEL.exists()) or not __import__("os").environ.get("E7TWIN_NPU_FULL"),
                    reason="opt-in : E7TWIN_NPU_FULL=1 et SDK AIDGE (python + model_vela.tflite) présents")
def test_mobilenetv2_full_matches_tosa(tmp_path):
    import subprocess
    out = tmp_path / "r.json"
    script = Path(__file__).parent.parent / "scripts" / "run_npu_model.py"
    r = subprocess.run([str(AIDGE_PY), "-I", str(script), "--n", "2", "--json", str(out)],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr[-500:]
    rows = json.loads(out.read_text(encoding="utf-8"))
    assert len(rows) == 2 and all(x["status"] == "TOSA_VALID" and x["ecart_max"] == 0 for x in rows)


# --- Détecteur wildlife complet (opt-in : TOSA + SDK AIDGE + artefacts de scripts/export_wildlife.py, ~3 min) --

WILDLIFE_DIR = Path(__file__).parent.parent / "build" / "wildlife"


@pytest.mark.skipif(not (AIDGE_PY.exists() and (WILDLIFE_DIR / "export_hp" / "output" / "model_vela.tflite").exists()
                         and any((WILDLIFE_DIR / "calib").glob("*.npy")))
                    or not __import__("os").environ.get("E7TWIN_NPU_FULL"),
                    reason="opt-in : E7TWIN_NPU_FULL=1, SDK AIDGE et build/wildlife/ (scripts/export_wildlife.py)")
def test_wildlife_detector_full_matches_tosa(tmp_path):
    import subprocess
    out = tmp_path / "r.json"
    script = Path(__file__).parent.parent / "scripts" / "run_npu_model.py"
    r = subprocess.run([str(AIDGE_PY), "-I", str(script), "--dir", str(WILDLIFE_DIR / "export_hp"),
                        "--npy", str(WILDLIFE_DIR / "calib"), "--n", "1", "--json", str(out)],
                       capture_output=True, text=True, timeout=900)
    assert r.returncode == 0, r.stderr[-500:]
    rows = json.loads(out.read_text(encoding="utf-8"))
    assert len(rows) == 1 and rows[0]["status"] == "TOSA_VALID" and rows[0]["ecart_max"] == 0
    assert len(rows[0]["sorties"]) == 2                       # boîtes (1,64,8400) et scores (1,3,8400)
