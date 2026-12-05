"""NPU_OP_ELEMENTWISE : ADD, SUB, MUL, MIN, MAX (param 1, 2, 0, 3, 4 : `elementwise_mode` de Vela).

Entrées : IFM (a) et IFM2 (b). IFM2 peut être un scalaire (IFM2_BROADCAST bit 7, valeur IFM2_SCALAR)
ou diffusé en hauteur / largeur / profondeur (bits 0 / 1 / 2, IFM2 de taille 1 sur la dimension) ;
le bit 6 inverse l'ordre des opérandes (b − a pour SUB). IFM et OFM ont la forme de l'OFM.

    ADD / SUB : s = (a − zp_a)·OPA_SCALE ± (b − zp_b)·OPB_SCALE  (mode d'échelle 16 bits : multiplicateurs
                lus sur 16 bits, c'est ce que Vela émet quand les deux entrées partagent l'échelle ; ici 1)
                sortie = rescale(s, OFM_SCALE) + zp_ofm
    MUL       : sortie = rescale((a − zp_a)·(b − zp_b), OFM_SCALE) + zp_ofm
    MIN / MAX : min/max(a − zp_a, b − zp_b) + zp_ofm, sans échelle
Puis saturation à [ACTIVATION_MIN, ACTIVATION_MAX]. Arrondi : OFM_PRECISION[15:14].

Non exécuté (UnsupportedOp) : mode d'échelle « avancé » 32 bits (IFM_PRECISION[9:8] ≠ 0, ADD/SUB à échelles
d'entrée différentes : la sémantique exacte de l'opérande décalé n'est pas dans Vela et rien ne la vérifie
ici), LRELU, ABS, CLZ, SHL, SHR (tâche T5).
"""
from __future__ import annotations

import numpy as np

from .cms import OpContext, signed
from .formats import FeatureMap, ifm2_from_regs, ifm_from_regs, ofm_from_regs
from .memory import Regions
from .ops_lut import activate, lut_index
from .ops_conv import clamp_bounds, finish

MUL, ADD, SUB, MIN, MAX = 0, 1, 2, 3, 4
NAMES = {MUL: "MUL", ADD: "ADD", SUB: "SUB", MIN: "MIN", MAX: "MAX"}
BC_H, BC_W, BC_C, REVERSE, SCALAR = 1, 2, 4, 1 << 6, 1 << 7


class UnsupportedElementwise(NotImplementedError):
    pass


def _operand(fm: FeatureMap, mem: Regions, h: int, w: int, c: int) -> np.ndarray:
    return (fm.read(mem, h, w, c) - fm.zero_point).astype(np.int64)


def run_elementwise(ctx: OpContext, mem: Regions) -> None:
    mode = ctx.param
    if mode not in NAMES:
        raise UnsupportedElementwise(f"ELEMENTWISE mode {mode} (LRELU/ABS/CLZ/SHL/SHR) : tâche T5")
    if ctx.p("SET_IFM_PRECISION") & 0x300:
        raise UnsupportedElementwise("échelle d'opérande 32 bits (mode avancé, IFM_PRECISION[9:8] ≠ 0)")
    if ctx.p("SET_IFM_UPSCALE"):
        raise NotImplementedError("IFM_UPSCALE : tâche T5")
    lut_index(ctx)                               # refuse TANH/SIGMOID matériels (int16) ; LUT 16..23 acceptées
    ifm, ofm = ifm_from_regs(ctx), ofm_from_regs(ctx)
    oh, ow, oc = ctx.p("SET_OFM_HEIGHT_M1") + 1, ctx.p("SET_OFM_WIDTH_M1") + 1, ctx.p("SET_OFM_DEPTH_M1") + 1
    ic = ctx.p("SET_IFM_DEPTH_M1") + 1
    if ic != oc:
        raise NotImplementedError(f"ELEMENTWISE : IFM {ic} canaux ≠ OFM {oc}")
    bc = ctx.p("SET_IFM2_BROADCAST")
    a = _operand(ifm, mem, oh, ow, oc)
    if bc & SCALAR:
        zp2 = signed(ctx.p("SET_IFM2_ZERO_POINT"), 16)
        b = np.full((1, 1, 1), signed(ctx.p("SET_IFM2_SCALAR"), 16) - zp2, np.int64)
    else:
        ifm2 = ifm2_from_regs(ctx)
        b = _operand(ifm2, mem, 1 if bc & BC_H else oh, 1 if bc & BC_W else ow, 1 if bc & BC_C else oc)
    if bc & REVERSE:
        a, b = b, a
    pa, pb = ctx.a("SET_OPA_SCALE") & 0xFFFF, ctx.a("SET_OPB_SCALE") & 0xFFFF   # mode 16 bits
    # (l'inversion d'opérandes échange aussi les multiplicateurs ; ils valent 1 quand Vela l'émet pour ADD/SUB)
    if bc & REVERSE:
        pa, pb = pb, pa

    if mode in (MIN, MAX):
        out = (np.minimum if mode == MIN else np.maximum)(a, b) + ofm.zero_point
        lo, hi = clamp_bounds(ctx, ofm)
        ofm.write(mem, activate(ctx, mem, ofm, np.broadcast_to(out, (oh, ow, oc)), lo, hi))
        return
    if mode == MUL:
        acc = a * b
    elif mode == ADD:
        acc = a * pa + b * pb
    else:
        acc = a * pa - b * pb
    acc = np.broadcast_to(acc, (oh, ow, oc)).reshape(oh * ow, oc).astype(np.int64)
    g = ctx.a("SET_OFM_SCALE")
    scale = np.full(oc, g & 0xFFFFFFFF, np.int64)
    shift = np.full(oc, (g >> 32) & 0x3F, np.int64)
    finish(ctx, ofm, mem, acc, scale, shift, (ctx.p("SET_OFM_PRECISION") >> 14) & 3, (oh, ow, oc))
