"""Compare l'entrée/sortie NPU du firmware (dump `E7TWIN_NPU_DUMP`) à la référence TOSA sur le même tenseur.

Venv AIDGE :  python -I scripts/check_firmware_npu.py <dossier_dump> [--dir export_hp]
Entrée = IFM de la 1re convolution du job_first ; sortie du firmware = OFM de la dernière opération du job_last.
"""
import argparse
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from e7twin.npu_exec import cms  # noqa: E402
from e7twin.npu_exec.formats import ifm_from_regs, ofm_from_regs  # noqa: E402
from e7twin.npu_exec.memory import Regions, SparseBus  # noqa: E402
from run_npu_model import SDK, load_vela  # noqa: E402


def load(path: Path):
    z = np.load(path)
    bases = [int(b) for b in z["bases"]]
    bus = SparseBus()
    for k in z.files:
        if k.startswith("rw"):
            bus.map(bases[int(k[2:])], z[k].tobytes())
    ops = list(cms.iter_ops(np.frombuffer(z["cms"].tobytes(), dtype="<u4").tolist()))
    return Regions(bus, bases), ops, int(z["job"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dump", type=Path)
    ap.add_argument("--dir", type=Path, default=SDK / "examples" / "mobilenetv2" / "export_hp")
    a = ap.parse_args()
    sys.stdout.reconfigure(errors="replace")
    _, _, _, _, _, in_shape, out_shape = load_vela(a.dir / "output" / "model_vela.tflite")
    h, w, c = in_shape[1:4]
    mem0, ops0, j0 = load(a.dump / "job_first.npz")
    mem1, ops1, j1 = load(a.dump / "job_last.npz")
    conv = next(o for o in ops0 if o.name == "OP_CONV")
    x = ifm_from_regs(conv).read(mem0, h, w, c).astype(np.int8).reshape(1, h, w, c)
    x_last = ifm_from_regs(next(o for o in ops1 if o.name == "OP_CONV")).read(mem1, h, w, c).astype(np.int8).reshape(1, h, w, c)
    n = int(np.prod(out_shape))
    last = [o for o in ops1 if o.name in ("OP_CONV", "OP_DEPTHWISE", "OP_POOL", "OP_ELEMENTWISE")][-1]
    got = ofm_from_regs(last).read(mem1, 1, 1, n).astype(np.int8).reshape(-1)
    print(f"jobs : first={j0} last={j1} ; entrée {x.shape} identique first/last : {bool((x == x_last).all())} ; "
          f"min/max/moy entrée {x.min()}/{x.max()}/{x.mean():.1f} ; dernière op {last.name}")
    from aidge_tosa.unit_tests.utils import reference_model
    outs, status = reference_model.run((a.dir / "model.tosa").read_bytes(), x, verbosity="NONE")
    ref = np.asarray(outs[0]).astype(np.int8).reshape(-1)
    d = np.abs(got.astype(int) - ref.astype(int))
    print(f"TOSA {status} ; sorties {ref.size} ; octets différents {int((d != 0).sum())} ; écart max {int(d.max())}")
    print("top5 firmware (indices) :", np.argsort(-got.astype(int), kind="stable")[:5].tolist(), got[np.argsort(-got.astype(int), kind="stable")[:5]].tolist())
    print("top5 TOSA     (indices) :", np.argsort(-ref.astype(int), kind="stable")[:5].tolist(), ref[np.argsort(-ref.astype(int), kind="stable")[:5]].tolist())
    np.save(a.dump / "input_int8.npy", x)


main()
