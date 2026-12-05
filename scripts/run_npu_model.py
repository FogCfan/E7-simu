r"""Exécute un modèle Vela COMPLET sur l'exécuteur hôte `e7twin.npu_exec` et le compare à TOSA (agent 08, T3).

À lancer dans le venv AIDGE (il fournit `tosa_reference_model`) ; rien n'est versionné :

    C:\Dev\AIDGE\alif_aidge_sdk\.venv\Scripts\python.exe -I scripts/run_npu_model.py \
        [--dir examples/mobilenetv2/export_hp] [--n 8] [--images DIR] [--json sortie.json]

Entrées : images (redimensionnées en HxW, int8 = pixel − 128) puis complément aléatoire, plus une entrée saturée.
Sortie : écart max / nombre d'octets différents / top-1 accord, et temps hôte par inférence (exécuteur, TOSA).
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
SDK = Path(r"C:\Dev\AIDGE\alif_aidge_sdk")
IMAGES = Path(r"C:\Dev\AIDGE\AIDGE-MountAIn\data\samples")

from e7twin.npu_exec import cms  # noqa: E402
from e7twin.npu_exec.engine import Executor  # noqa: E402
from e7twin.npu_exec.memory import Regions, SparseBus  # noqa: E402

MRAM, SRAM = 0x8000_0000, 0x0800_0000


def load_vela(tflite: Path):
    """(cop, poids, arena_size, in_off, out_off, in_shape, out_shape) du premier opérateur ethos-u (1re sortie)."""
    cop, weights, arena, in_off, outs, in_shape = load_vela_outputs(tflite)
    return cop, weights, arena, in_off, outs[0][0], in_shape, outs[0][1]


def load_vela_outputs(tflite: Path):
    """(cop, poids, arena_size, in_off, [(out_off, out_shape)...], in_shape) : toutes les sorties."""
    from ethosu.vela.tflite.Model import Model
    m = Model.GetRootAsModel(tflite.read_bytes(), 0)
    sg = m.Subgraphs(0)
    op = sg.Operators(0)
    ins = op.InputsAsNumpy()

    def data(t):
        b = m.Buffers(sg.Tensors(int(t)).Buffer())
        return b.DataAsNumpy().tobytes() if b.DataLength() else b""

    meta = {m.Metadata(i).Name().decode(): m.Buffers(m.Metadata(i).Buffer()).DataAsNumpy().tobytes()
            for i in range(m.MetadataLength())}
    off = np.frombuffer(meta["OfflineMemoryAllocation"], dtype="<i4")
    off = off[3:3 + off[2]]
    tin = int(ins[4])
    shp = lambda t: [int(v) for v in sg.Tensors(t).ShapeAsNumpy()]  # noqa: E731
    arena = int(np.prod(shp(int(ins[2]))))
    outs = [(int(off[int(t)]), shp(int(t))) for t in op.OutputsAsNumpy()]     # (décalage, forme) par sortie
    return data(ins[0]), data(ins[1]), arena, int(off[tin]), outs, shp(tin)


def npy_inputs(n: int, shape, npy_dir: Path):
    """Tableaux float NCHW [0, 1] déjà prétraités (ex. letterbox de scripts/export_wildlife.py) → codes int8
    NHWC, avec la quantification d'entrée du SDK AIDGE (`quantize_input` : round(x·127) saturé)."""
    xs, names = [], []
    for p in sorted(npy_dir.glob("*.npy"))[:n]:
        a = np.load(p).astype(np.float32)
        q = np.clip(np.round(a * 127.0), -128, 127).astype(np.int8)
        xs.append(np.ascontiguousarray(q.transpose(0, 2, 3, 1)).reshape(shape))
        names.append(p.stem)
    return xs, names


def make_inputs(n: int, shape, images: Path):
    h, w = shape[1], shape[2]
    xs, names = [], []
    try:
        from PIL import Image
        for p in sorted(images.glob("*.jp*g"))[:n]:
            im = Image.open(p).convert("RGB").resize((w, h))
            xs.append((np.asarray(im, dtype=np.int16) - 128).astype(np.int8)[None])
            names.append(p.name)
    except ImportError:
        pass
    rng = np.random.default_rng(7)
    while len(xs) < n:
        k = len(xs)
        if k == n - 1:
            x = np.where(rng.random(shape) < 0.5, 127, -128).astype(np.int8)
            names.append("saturé ±")
        else:
            x = rng.integers(-128, 128, size=shape).astype(np.int8)
            names.append(f"aléatoire {k}")
        xs.append(x.reshape(shape))
    return xs, names


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", type=Path, default=SDK / "examples" / "mobilenetv2" / "export_hp")
    ap.add_argument("--n", type=int, default=8)
    ap.add_argument("--images", type=Path, default=IMAGES)
    ap.add_argument("--json", type=Path)
    ap.add_argument("--skip-tosa", action="store_true")
    ap.add_argument("--npy", type=Path, help="entrées float NCHW [0,1] prétraitées (.npy) au lieu des images")
    a = ap.parse_args()
    sys.stdout.reconfigure(errors="replace")

    cop, weights, arena, in_off, outs_meta, in_shape = load_vela_outputs(a.dir / "output" / "model_vela.tflite")
    tosa = (a.dir / "model.tosa").read_bytes()
    xs, names = npy_inputs(a.n, in_shape, a.npy) if a.npy else make_inputs(a.n, in_shape, a.images)
    bus = SparseBus()
    bus.map(MRAM, weights)
    mem = bus.map(SRAM, arena + 64)
    ex = Executor(Regions(bus, [MRAM, SRAM]))
    opcount = collections.Counter(c.name for c in cms.iter_ops(cms.parse_cop(cop).cms))
    print(f"modèle {a.dir.name} : {len(weights)} o de poids, arena {arena} o, ops {dict(opcount)}")
    if not a.skip_tosa:
        from aidge_tosa.unit_tests.utils import reference_model

    rows = []
    for k, (x, name) in enumerate(zip(xs, names)):
        mem[in_off:in_off + x.size] = x.tobytes()
        t0 = time.perf_counter()
        st = ex.run_cop(cop)
        t_exec = time.perf_counter() - t0
        gots = [np.frombuffer(bytes(mem[o:o + int(np.prod(sh))]), dtype=np.int8) for o, sh in outs_meta]
        row = {"entrée": name, "t_exec_s": round(t_exec, 2), "stopped": st.stopped}
        if not a.skip_tosa:
            t0 = time.perf_counter()
            outs, status = reference_model.run(tosa, x.reshape(1, *in_shape[1:]), verbosity="NONE")
            row["t_tosa_s"] = round(time.perf_counter() - t0, 2)
            refs = [np.asarray(r).astype(np.int8) for r in outs]
            # sorties TOSA et Vela appariées par forme (l'ordre des deux fichiers peut différer)
            d_all, per = [], []
            for got, (_, sh) in zip(gots, outs_meta):
                ref = next(r for r in refs if list(r.shape) == list(sh)).reshape(-1)
                d = np.abs(got.astype(int) - ref.astype(int))
                d_all.append(d)
                per.append({"forme": sh, "distinct": int(len(np.unique(ref))), "ecart_max": int(d.max()),
                            "octets_diff": int((d != 0).sum())})
            d = np.concatenate(d_all)
            row.update(status=status, distinct=per[0]["distinct"], ecart_max=int(d.max()),
                       octets_diff=int((d != 0).sum()), n=int(d.size))
            if len(outs_meta) == 1:
                row.update(top1_exec=int(gots[0].argmax()), top1_tosa=int(ref.argmax()))
            else:
                row["sorties"] = per
        rows.append(row)
        print(row, flush=True)
    if a.json:
        a.json.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
