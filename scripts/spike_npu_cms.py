"""Spike NPU (agent 08) : décode la command stream Ethos-U55 d'un .tflite Vela.

Preuve de faisabilité pour docs/SPIKE_NPU.md, pas un outil livré.
À lancer avec un Python qui a `ethos-u-vela` (et `tosa_reference_model` pour --tosa) :

    <venv>/python -I scripts/spike_npu_cms.py model_vela.tflite [--tosa model.tosa]

Sortie : opérateurs TFLite, payload du driver (COP1), opérations NPU de la
command stream (types, régions, plages d'adresses), et si --tosa est donné :
opérateurs TOSA du modèle de référence + une inférence int8 sur l'hôte (durée).
"""
from __future__ import annotations

import argparse
import collections
import struct
import sys
import time
from pathlib import Path

import numpy as np
from ethosu.vela.ethos_u55_regs import ethos_u55_regs as regs
from ethosu.vela.tflite.Model import Model

CMD0 = {e.value: e.name for e in regs.cmd0}
CMD1 = {e.value: e.name for e in regs.cmd1}


def _enum_names(name):
    e = getattr(regs, name, None)
    return {m.value: m.name for m in e} if e else {}


ELTWISE = _enum_names("elementwise_mode")
POOL = _enum_names("pooling_mode")
ACT = _enum_names("activation")


def parse_tflite(path: Path):
    buf = path.read_bytes()
    m = Model.GetRootAsModel(buf, 0)
    sg = m.Subgraphs(0)
    print(f"== {path.name} : {len(buf)} o, {m.SubgraphsLength()} sous-graphe(s), "
          f"{sg.OperatorsLength()} opérateur(s) TFLite")
    meta = {}
    for i in range(m.MetadataLength()):
        md = m.Metadata(i)
        meta[md.Name().decode()] = m.Buffers(md.Buffer()).DataAsNumpy()
    print("   métadonnées :", ", ".join(meta) or "-")
    offline = None
    if "OfflineMemoryAllocation" in meta:
        offline = np.frombuffer(meta["OfflineMemoryAllocation"].tobytes(), dtype="<i4")
        offline = offline[3:3 + offline[2]]
    cop = None
    for i in range(sg.OperatorsLength()):
        op = sg.Operators(i)
        oc = m.OperatorCodes(op.OpcodeIndex())
        name = oc.CustomCode().decode() if oc.CustomCode() else f"builtin#{oc.BuiltinCode()}"
        print(f"   op{i} {name}")
        for kind, idxs in (("in", op.InputsAsNumpy()), ("out", op.OutputsAsNumpy())):
            for j, t in enumerate(idxs):
                tt = sg.Tensors(t)
                b = m.Buffers(tt.Buffer())
                const = b.DataLength() if b is not None else 0
                off = offline[t] if offline is not None and t < len(offline) else None
                region = j if kind == "in" else len(op.InputsAsNumpy()) + j
                role = ("cms", "weights/flash", "scratch(arena)", "scratch_fast")[j] if kind == "in" and j < 4 else kind
                print(f"     {kind}[{j}] t{t} {tt.Name().decode()!r:40.40} shape={list(tt.ShapeAsNumpy()) if tt.ShapeLength() else []}"
                      f" type={tt.Type()} const={const} offline_off={off}"
                      f"{'' if (kind == 'in' and j == 0) else f' -> base_addrs[{region - 1}]'} ({role})")
                if kind == "in" and j == 0:
                    cop = b.DataAsNumpy().tobytes()
    return cop


def parse_cop(cop: bytes):
    words = struct.unpack(f"<{len(cop) // 4}I", cop)
    assert words[0] == 0x31504F43, "pas de FourCC COP1"
    i, cms = 1, None
    while i < len(words):
        w = words[i]
        action, reserved, data = w & 0xFF, (w >> 8) & 0xFF, w >> 16
        if action == 1:
            print(f"   OPTIMIZER_CONFIG v{data & 0xF}.{(data >> 4) & 0xF} : CONFIG=0x{words[i + 1]:08x} ID=0x{words[i + 2]:08x}")
            i += 3
        elif action == 2:
            n = (reserved << 16) | data
            cms = words[i + 1:i + 1 + n]
            print(f"   COMMAND_STREAM : {n} mots ({4 * n} o)")
            i += 1 + n
        elif action == 5:
            i += 1
        else:
            raise ValueError(f"action driver inconnue {action}")
    return cms


def decode_cms(cms):
    state0, state1 = {}, {}
    ops = []
    i = 0
    while i < len(cms):
        w = cms[i]
        code, param = w & 0x3FF, w >> 16
        if w & 0x4000:
            payload = cms[i + 1]
            state1[CMD1.get(code, f"cmd1_{code:#x}")] = (param << 32) | payload
            i += 2
            continue
        name = CMD0.get(code, f"cmd0_{code:#x}")
        i += 1
        if name.startswith("NPU_OP_"):
            ops.append((name, param, dict(state0), dict(state1)))
        else:
            state0[name] = param
    return ops


def describe(ops):
    kinds = collections.Counter()
    regions = collections.defaultdict(lambda: [1 << 62, 0])
    acts = collections.Counter()
    feats = collections.Counter()

    def use(region, base, size):
        r = regions[region]
        r[0], r[1] = min(r[0], base), max(r[1], base + size)

    for name, param, s0, s1 in ops:
        label = name
        if name == "NPU_OP_ELEMENTWISE":
            label += ":" + ELTWISE.get(param, str(param))
        elif name == "NPU_OP_POOL":
            label += ":" + POOL.get(param, str(param))
        kinds[label] += 1
        if name in ("NPU_OP_STOP", "NPU_OP_IRQ", "NPU_OP_DMA_WAIT", "NPU_OP_KERNEL_WAIT", "NPU_OP_PMU_MASK"):
            continue
        if name == "NPU_OP_DMA_START":
            n = s1.get("NPU_SET_DMA0_LEN", 0)
            use(s0.get("NPU_SET_DMA0_SRC_REGION", 0) & 7, s1.get("NPU_SET_DMA0_SRC", 0), n)
            use(s0.get("NPU_SET_DMA0_DST_REGION", 0) & 7, s1.get("NPU_SET_DMA0_DST", 0), n)
            continue
        acts[ACT.get(s0.get("NPU_SET_ACTIVATION", 0) & 0xF, "?")] += 1
        ip, op_ = s0.get("NPU_SET_IFM_PRECISION", 0), s0.get("NPU_SET_OFM_PRECISION", 0)
        fmt = ("NHWC", "NHCWB16", "?", "?")
        feats[f"IFM {fmt[(ip >> 6) & 3]} prec{ip & 0xF} -> OFM {fmt[(op_ >> 6) & 3]} prec{op_ & 7}"
              f" round{(op_ >> 14) & 3}"] += 1
        if name in ("NPU_OP_CONV", "NPU_OP_DEPTHWISE", "NPU_OP_POOL"):
            st = s0.get("NPU_SET_KERNEL_STRIDE", 0)
            feats[f"{name[7:]} k{s0.get('NPU_SET_KERNEL_HEIGHT_M1', 0) + 1}x{s0.get('NPU_SET_KERNEL_WIDTH_M1', 0) + 1}"
                  f" s{(st & 1) + 1}"] += 1
        if s1.get("NPU_SET_IFM_BASE1") or s1.get("NPU_SET_IFM_BASE2"):
            feats["IFM tuilé (BASE1/2)"] += 1
        ofm =(s0.get("NPU_SET_OFM_HEIGHT_M1", 0) + 1) * (s0.get("NPU_SET_OFM_WIDTH_M1", 0) + 1) * (s0.get("NPU_SET_OFM_DEPTH_M1", 0) + 1)
        use(s0.get("NPU_SET_IFM_REGION", 0), s1.get("NPU_SET_IFM_BASE0", 0), 1)
        use(s0.get("NPU_SET_OFM_REGION", 0), s1.get("NPU_SET_OFM_BASE0", 0), ofm)
        if "NPU_SET_WEIGHT_BASE" in s1 and name in ("NPU_OP_CONV", "NPU_OP_DEPTHWISE"):
            use(s0.get("NPU_SET_WEIGHT_REGION", 0), s1["NPU_SET_WEIGHT_BASE"], s1.get("NPU_SET_WEIGHT_LENGTH", 0))
    print(f"== {len(ops)} commandes NPU_OP_* :")
    for k, v in kinds.most_common():
        print(f"   {v:4d}  {k}")
    print("   activations :", dict(acts))
    for k, v in sorted(feats.items()):
        print(f"   {v:4d}  {k}")
    print("   régions (min..max offset touché) :")
    for r, (lo, hi) in sorted(regions.items()):
        print(f"     région {r} : 0x{lo:x} .. 0x{hi:x}")
    first = next(o for o in ops if o[0] in ("NPU_OP_CONV", "NPU_OP_DEPTHWISE", "NPU_OP_POOL", "NPU_OP_ELEMENTWISE"))
    last = [o for o in ops if o[0] in ("NPU_OP_CONV", "NPU_OP_DEPTHWISE", "NPU_OP_POOL", "NPU_OP_ELEMENTWISE")][-1]
    for tag, (n, _, s0, s1) in (("1re op (entrée)", first), ("dern. op (sortie)", last)):
        print(f"   {tag} : {n} IFM région {s0.get('NPU_SET_IFM_REGION')} @0x{s1.get('NPU_SET_IFM_BASE0', 0):x}"
              f" {s0.get('NPU_SET_IFM_HEIGHT0_M1', 0) + 1}x{s0.get('NPU_SET_IFM_WIDTH0_M1', 0) + 1}x{s0.get('NPU_SET_IFM_DEPTH_M1', 0) + 1}"
              f" -> OFM région {s0.get('NPU_SET_OFM_REGION')} @0x{s1.get('NPU_SET_OFM_BASE0', 0):x}"
              f" {s0.get('NPU_SET_OFM_HEIGHT_M1', 0) + 1}x{s0.get('NPU_SET_OFM_WIDTH_M1', 0) + 1}x{s0.get('NPU_SET_OFM_DEPTH_M1', 0) + 1}")


def run_tosa(path: Path):
    from tosa.Op import Op
    from tosa.TosaGraph import TosaGraph

    names = {v: k for k, v in vars(Op).items() if not k.startswith("_")}
    g = TosaGraph.GetRootAs(path.read_bytes(), 0)
    blk = g.Regions(0).Blocks(0)
    c = collections.Counter(names.get(blk.Operators(i).Op(), "?") for i in range(blk.OperatorsLength()))
    print(f"== {path.name} : {blk.OperatorsLength()} opérateurs TOSA : {dict(c.most_common())}")
    from aidge_tosa.unit_tests.utils import reference_model

    x = (np.arange(224 * 224 * 3, dtype=np.int64) * 7 % 128).astype(np.int8).reshape(1, 224, 224, 3)
    t0 = time.perf_counter()
    outs, status = reference_model.run(path.read_bytes(), x, verbosity="LOW")
    dt = time.perf_counter() - t0
    y = np.asarray(outs[0]).reshape(-1)
    print(f"   référence TOSA sur l'hôte : statut {status}, {dt:.1f} s, sortie {np.asarray(outs[0]).shape} "
          f"{np.asarray(outs[0]).dtype}, top-3 {list(np.argsort(y)[::-1][:3])}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tflite", type=Path)
    ap.add_argument("--tosa", type=Path)
    a = ap.parse_args()
    sys.stdout.reconfigure(errors="replace")
    cop = parse_tflite(a.tflite)
    cms = parse_cop(cop)
    describe(decode_cms(cms))
    if a.tosa:
        run_tosa(a.tosa)


if __name__ == "__main__":
    main()
