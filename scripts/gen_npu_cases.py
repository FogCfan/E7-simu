"""Génère les fixtures de l'exécuteur Ethos-U55 (agent 08, tâche T2).

Pour chaque cas : ONNX à un opérateur → quantification aidge → TOSA → Vela
(U55-256, Shared_Sram, comme le SDK AIDGE) → entrée/sortie de la RÉFÉRENCE TOSA.
Résultat : tests/fixtures/npu/exec/<cas>.npz, lisible avec numpy seul :

    cop      uint8   payload « COP1 » du tenseur ethos-u (command stream)
    weights  uint8   tenseur BASEP0 (poids et échelles encodés, en MRAM)
    x, y     int8    [K,H,W,C] entrées et sorties de référence TOSA (NHWC)
    meta     uint8   JSON : décalages arena de l'entrée/sortie, taille d'arena, nom

À lancer dans le venv AIDGE (Python 3.12 avec aidge_*, onnx, ethos-u-vela, tosa) :

    C:\\Dev\\AIDGE\\alif_aidge_sdk\\.venv\\Scripts\\python.exe -I scripts/gen_npu_cases.py [--only cas] [--sdk DIR]
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

import numpy as np

SDK = Path(r"C:\Dev\AIDGE\alif_aidge_sdk")
OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "npu" / "exec"

# nom : (H, W, Cin, Cout, kernel, stride, pad, activation) pour CONV (T2) ;
# nom : dict(kind=..., h, w, c, ...) pour les autres opérateurs (T3, voir make_onnx_op).
# Non générables par aidge → tests écrits à la main dans tests/test_npu_exec.py : ADD/SUB avec constante
# (échec du PTQ aidge « CLE: unexpected dimensions » / forme non transposée ; SUB devient ADD+SUB+MUL en int32,
# T5), MIN/MAX (« node type Max is not supported »).
CASES = {
    "conv1x1": (8, 8, 16, 20, 1, 1, 0, None),
    "conv1x1_c3": (6, 6, 3, 8, 1, 1, 0, None),
    "conv3x3_s1": (8, 8, 8, 16, 3, 1, 0, None),
    "conv3x3_s2": (9, 9, 8, 12, 3, 2, 0, None),
    "conv3x3_pad": (8, 8, 4, 8, 3, 1, 1, None),
    "conv3x3_s2_pad": (8, 8, 3, 8, 3, 2, 1, None),
    "conv3x3_deep": (6, 6, 40, 20, 3, 1, 1, None),
    "conv3x3_relu": (8, 8, 8, 16, 3, 1, 1, "relu"),
    # --- T3 : DEPTHWISE, POOL, ELEMENTWISE
    "dw3x3_s1": dict(kind="dw", h=8, w=8, c=16, k=3, s=1, p=1),
    "dw3x3_s2": dict(kind="dw", h=9, w=9, c=24, k=3, s=2, p=1),
    "dw3x3_relu": dict(kind="dw", h=8, w=8, c=8, k=3, s=1, p=0, act="relu"),
    "maxpool2x2_s2": dict(kind="maxpool", h=8, w=8, c=16, k=2, s=2, p=0),
    "maxpool3x3_s2_pad": dict(kind="maxpool", h=9, w=9, c=8, k=3, s=2, p=1),
    "avgpool2x2_s2": dict(kind="avgpool", h=8, w=8, c=16, k=2, s=2, p=0),
    "gap7x7": dict(kind="gap", h=7, w=7, c=40),
    "mul_scalar": dict(kind="mulc", h=6, w=6, c=16, const=(1, 1, 1, 1)),
    "mul_channel": dict(kind="mulc", h=6, w=6, c=16, const=(1, 16, 1, 1)),
    "add_residual": dict(kind="residual", h=8, w=8, c=16, k=1),
    "add_residual_relu": dict(kind="residual", h=8, w=8, c=16, k=3, act="relu"),
    # T5 : activations LUT (SiLU de la tête YOLO wildlife). Sigmoid quantifiée → TABLE int8 par aidge_tosa
    # (pass_quantized_sigmoid_to_table, actif avec ethos_be=True transmis par aidge_export_arm_ethos) — §11
    "sigmoid_lut": dict(kind="sigmoid", h=6, w=6, c=16),
    "silu_lut": dict(kind="silu", h=6, w=6, c=16),
    # T5 : Resize ×2 nearest (2 dans le cou FPN du détecteur) → POOL 1x1 avec NPU_SET_IFM_UPSCALE=NEAREST
    "resize_nearest": dict(kind="resize", h=5, w=6, c=16),
}


def make_onnx(path, h, w, cin, cout, k, s, p, act, seed):
    import onnx
    from onnx import TensorProto, helper, numpy_helper

    rng = np.random.default_rng(seed)
    wgt = (rng.standard_normal((cout, cin, k, k)) * (1.0 / np.sqrt(cin * k * k))).astype(np.float32)
    bias = (rng.standard_normal(cout) * 0.1).astype(np.float32)
    inits = [numpy_helper.from_array(wgt, "W"), numpy_helper.from_array(bias, "B")]
    nodes = [helper.make_node("Conv", ["x", "W", "B"], ["c"], kernel_shape=[k, k], strides=[s, s],
                              pads=[p, p, p, p], name="conv")]
    last = "c"
    if act == "relu":
        nodes.append(helper.make_node("Relu", ["c"], ["y"], name="relu"))
        last = "y"
    oh, ow = (h + 2 * p - k) // s + 1, (w + 2 * p - k) // s + 1
    g = helper.make_graph(nodes, "g", [helper.make_tensor_value_info("x", TensorProto.FLOAT, [1, cin, h, w])],
                          [helper.make_tensor_value_info(last, TensorProto.FLOAT, [1, cout, oh, ow])], inits)
    m = helper.make_model(g, opset_imports=[helper.make_opsetid("", 13)])
    m.ir_version = 8
    onnx.save(m, str(path))


def make_onnx_op(path, sp: dict, seed):
    """ONNX à un opérateur (T3) : dw, maxpool, avgpool, gap, addc/subc/mulc/maxc/minc (constante), residual."""
    import onnx
    from onnx import TensorProto, helper, numpy_helper

    rng = np.random.default_rng(seed)
    kind, h, w, c = sp["kind"], sp["h"], sp["w"], sp["c"]
    k, st, p = sp.get("k", 1), sp.get("s", 1), sp.get("p", 0)
    inits, nodes, cout = [], [], c
    src = "x"
    if kind in ("maxpool", "avgpool", "gap", "addc", "subc", "residual", "sigmoid", "silu", "resize"):
        # le PTQ d'aidge exige un parent quantifiable (convolution 1x1 d'amorce) : la command stream contient
        # alors CONV + l'opérateur visé ; MIN/MAX ne sont pas quantifiables par aidge (« node type Max not supported »)
        w0 = (rng.standard_normal((c, c, 1, 1)) * (1.0 / np.sqrt(c))).astype(np.float32)
        inits.append(numpy_helper.from_array(w0, "W0"))
        inits.append(numpy_helper.from_array((rng.standard_normal(c) * 0.1).astype(np.float32), "B0"))
        nodes.append(helper.make_node("Conv", ["x", "W0", "B0"], ["t"], kernel_shape=[1, 1], name="pre"))
        src = "t"
    if kind == "dw":
        wgt = (rng.standard_normal((c, 1, k, k)) * 0.4).astype(np.float32)
        bias = (rng.standard_normal(c) * 0.1).astype(np.float32)
        inits = [numpy_helper.from_array(wgt, "W"), numpy_helper.from_array(bias, "B")]
        nodes = [helper.make_node("Conv", ["x", "W", "B"], ["o"], kernel_shape=[k, k], strides=[st, st],
                                  pads=[p] * 4, group=c, name="dw")]
    elif kind == "maxpool":
        nodes += [helper.make_node("MaxPool", [src], ["o"], kernel_shape=[k, k], strides=[st, st], pads=[p] * 4,
                                  name="pool")]
    elif kind == "avgpool":
        nodes += [helper.make_node("AveragePool", [src], ["o"], kernel_shape=[k, k], strides=[st, st],
                                  pads=[p] * 4, name="pool")]
    elif kind == "gap":
        nodes += [helper.make_node("GlobalAveragePool", [src], ["o"], name="gap")]
    elif kind in ("addc", "subc", "mulc"):
        cst = (rng.standard_normal(sp["const"]) * 0.7).astype(np.float32)
        inits.append(numpy_helper.from_array(cst, "K"))
        op = {"addc": "Add", "subc": "Sub", "mulc": "Mul"}[kind]
        nodes += [helper.make_node(op, [src, "K"] if kind != "subc" else [src, "K"], ["o"], name="ew")]
    elif kind == "residual":                       # x + conv(x) : ADD à deux IFM de même forme
        wgt = (rng.standard_normal((c, c, k, k)) * (1.0 / np.sqrt(c * k * k))).astype(np.float32)
        bias = (rng.standard_normal(c) * 0.1).astype(np.float32)
        inits += [numpy_helper.from_array(wgt, "W"), numpy_helper.from_array(bias, "B")]
        pad = k // 2
        nodes += [helper.make_node("Conv", [src, "W", "B"], ["cv"], kernel_shape=[k, k], strides=[1, 1],
                                   pads=[pad] * 4, name="conv"),
                  helper.make_node("Add", [src, "cv"], ["o"], name="res")]
    elif kind == "sigmoid":
        # Conv 1x1 en aval : en sortie de graphe, le PTQ d'aidge donne à la Sigmoid une échelle de sortie
        # ~1.2 (sortie int8 réduite à {0, 1}) ; interne, elle est requantifiée sur toute la plage int8.
        w1 = (rng.standard_normal((c, c, 1, 1)) * (1.0 / np.sqrt(c))).astype(np.float32)
        inits += [numpy_helper.from_array(w1, "W1"),
                  numpy_helper.from_array((rng.standard_normal(c) * 0.1).astype(np.float32), "B1")]
        nodes += [helper.make_node("Sigmoid", [src], ["sg"], name="sig"),
                  helper.make_node("Conv", ["sg", "W1", "B1"], ["o"], kernel_shape=[1, 1], name="post")]
    elif kind == "silu":                           # motif Conv → Sigmoid → Mul d'Ultralytics
        nodes += [helper.make_node("Sigmoid", [src], ["sg"], name="sig"),
                  helper.make_node("Mul", [src, "sg"], ["o"], name="silu")]
    elif kind == "resize":                         # comme l'export Ultralytics : asymmetric + floor
        inits.append(numpy_helper.from_array(np.array([1, 1, 2, 2], np.float32), "S"))
        nodes += [helper.make_node("Resize", [src, "", "S"], ["o"], mode="nearest",
                                   coordinate_transformation_mode="asymmetric", nearest_mode="floor",
                                   name="up")]
    else:
        raise ValueError(kind)
    last = "o"
    if sp.get("act") == "relu":
        nodes.append(helper.make_node("Relu", ["o"], ["y"], name="relu"))
        last = "y"
    oh, ow = h, w
    if kind in ("dw", "maxpool", "avgpool"):
        oh, ow = (h + 2 * p - k) // st + 1, (w + 2 * p - k) // st + 1
    elif kind == "gap":
        oh = ow = 1
    elif kind == "resize":
        oh, ow = 2 * h, 2 * w
    g = helper.make_graph(nodes, "g", [helper.make_tensor_value_info("x", TensorProto.FLOAT, [1, c, h, w])],
                          [helper.make_tensor_value_info(last, TensorProto.FLOAT, [1, cout, oh, ow])], inits)
    m = helper.make_model(g, opset_imports=[helper.make_opsetid("", 13)])
    m.ir_version = 8
    onnx.save(m, str(path))


def extract(tflite: Path):
    """(cop, weights, in_off, out_off, arena_size) depuis un .tflite Vela à un opérateur ethos-u."""
    from ethosu.vela.tflite.Model import Model

    buf = tflite.read_bytes()
    m = Model.GetRootAsModel(buf, 0)
    sg = m.Subgraphs(0)
    assert sg.OperatorsLength() == 1, f"{sg.OperatorsLength()} opérateurs TFLite (attendu 1)"
    op = sg.Operators(0)
    ins = op.InputsAsNumpy()

    def data(t):
        b = m.Buffers(sg.Tensors(t).Buffer())
        return b.DataAsNumpy().tobytes() if b.DataLength() else b""

    meta = {m.Metadata(i).Name().decode(): m.Buffers(m.Metadata(i).Buffer()).DataAsNumpy().tobytes()
            for i in range(m.MetadataLength())}
    off = np.frombuffer(meta["OfflineMemoryAllocation"], dtype="<i4")
    off = off[3:3 + off[2]]
    tin, tout = int(sg.InputsAsNumpy()[0]), int(sg.OutputsAsNumpy()[0])
    arena = int(np.prod(sg.Tensors(int(ins[2])).ShapeAsNumpy()))
    return data(int(ins[0])), data(int(ins[1])), int(off[tin]), int(off[tout]), arena


def build_case(name, spec, seed, tmp: Path):
    sys.path.insert(0, str(SDK))
    from alif_aidge_sdk import export as ex
    from aidge_tosa.unit_tests.utils import reference_model

    onnx_path = tmp / f"{name}.onnx"
    if isinstance(spec, dict):
        h, w, cin = spec["h"], spec["w"], spec["c"]
        make_onnx_op(onnx_path, spec, seed)
    else:
        h, w, cin, cout, k, s, p, act = spec
        make_onnx(onnx_path, h, w, cin, cout, k, s, p, act, seed)
    dims = [1, cin, h, w]
    model = ex.load_model(onnx_path, dims)
    rng = np.random.default_rng(seed + 1)
    ex.quantize(model, ex.calibration_tensors([], dims, 8, rng), "MSE")
    out_dir = tmp / name
    out_dir.mkdir()
    tosa, tflite = ex.export_ethos(model, out_dir, dims, target="hp")
    cop, wgt, in_off, out_off, arena = extract(tflite)

    xs = [rng.integers(-128, 128, size=(1, h, w, cin)).astype(np.int8),
          np.where(rng.random((1, h, w, cin)) < 0.5, 127, -128).astype(np.int8),  # saturation
          rng.integers(-20, 21, size=(1, h, w, cin)).astype(np.int8)]
    ys = []
    for x in xs:
        outs, status = reference_model.run(tosa.read_bytes(), x, verbosity="NONE")
        assert status == "TOSA_VALID", f"{name}: {status}"
        ys.append(np.asarray(outs[0]).astype(np.int8))
    meta = {"name": name, "spec": spec if isinstance(spec, dict) else dict(zip("h w cin cout k stride pad act".split(), spec)),
            "in_off": in_off, "out_off": out_off, "arena_size": arena, "accelerator": "ethos-u55-256",
            "in_shape": list(xs[0].shape[1:]), "out_shape": list(ys[0].shape[1:]),
            "reference": "tosa_reference_model (aidge_tosa 0.0.1)"}
    OUT.mkdir(parents=True, exist_ok=True)
    dest = OUT / f"{name}.npz"
    np.savez_compressed(dest, cop=np.frombuffer(cop, np.uint8), weights=np.frombuffer(wgt, np.uint8),
                        x=np.concatenate(xs), y=np.concatenate(ys),
                        meta=np.frombuffer(json.dumps(meta).encode(), np.uint8))
    from collections import Counter
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from e7twin.npu_exec import cms
    ops = Counter(o.name[3:] + (f":{o.param}" if o.name in ("OP_POOL", "OP_ELEMENTWISE") else "")
                  for o in cms.iter_ops(cms.parse_cop(cop).cms) if o.name in
                  ("OP_CONV", "OP_DEPTHWISE", "OP_POOL", "OP_ELEMENTWISE", "OP_DMA_START"))
    print(f"{name}: ops={dict(ops)} cop={len(cop)} o, weights={len(wgt)} o, in@{in_off} out@{out_off} arena={arena} "
          f"-> {dest.name} ({dest.stat().st_size} o)")


def main():
    global SDK
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", action="append")
    ap.add_argument("--sdk", type=Path, default=SDK)
    a = ap.parse_args()
    SDK = a.sdk
    sys.stdout.reconfigure(errors="replace")
    ok = True
    for i, (name, spec) in enumerate(CASES.items()):
        if a.only and name not in a.only:
            continue
        with tempfile.TemporaryDirectory(prefix="e7npu_") as t:
            try:
                build_case(name, spec, 100 + i, Path(t))
            except Exception as e:  # un cas raté ne bloque pas les autres
                ok = False
                print(f"{name}: ÉCHEC {type(e).__name__}: {e}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
