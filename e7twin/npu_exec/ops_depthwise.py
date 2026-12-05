"""NPU_OP_DEPTHWISE : convolution par canal (un filtre kh×kw par canal, multiplicateur de profondeur 1).

    acc[y,x,c] = Σ_{ky,kx} (IFM[y·s+ky·d, x·s+kx·d, c] − zp_ifm) · w[c,ky,kx] + biais[c]

Même chaîne que CONV ensuite (échelle par canal, arrondi, zero-point OFM, saturation). Les poids sont
décodés avec `depthwise=True` (parcours « depth-first », IFM de profondeur 1 dans le volume OHWI) ;
l'IFM et l'OFM ont la même profondeur.
"""
from __future__ import annotations

import numpy as np

from .cms import OpContext
from .formats import ifm_from_regs, ofm_from_regs
from .memory import Regions
from .ops_lut import activate, lut_index
from .ops_conv import finish, kernel_params, load_weights, prep_weights, read_padded_ifm, read_scales


def run_depthwise(ctx: OpContext, mem: Regions, macs_per_cc: int, wcache: dict | None = None) -> None:
    if ctx.p("SET_IFM_UPSCALE"):
        raise NotImplementedError("IFM_UPSCALE : tâche T5")
    lut_index(ctx)                               # refuse TANH/SIGMOID matériels (int16) ; LUT 16..23 acceptées
    k = kernel_params(ctx)
    ifm, ofm = ifm_from_regs(ctx), ofm_from_regs(ctx)
    c, oc = ctx.p("SET_IFM_DEPTH_M1") + 1, ctx.p("SET_OFM_DEPTH_M1") + 1
    if c != oc:
        raise NotImplementedError(f"DEPTHWISE avec multiplicateur de profondeur (IFM {c} ≠ OFM {oc} canaux)")
    oh, ow = ctx.p("SET_OFM_HEIGHT_M1") + 1, ctx.p("SET_OFM_WIDTH_M1") + 1
    sy, sx, dy, dx, kh, kw = k["stride_y"], k["stride_x"], k["dil_y"], k["dil_x"], k["kh"], k["kw"]

    w = load_weights(ctx, mem, macs_per_cc, wcache, oc, 1, kh, kw, k, True)       # [oc, kh, kw, 1]
    bias, scale, shift, rounding = read_scales(ctx, mem, oc)
    need_h, need_w = (oh - 1) * sy + (kh - 1) * dy + 1, (ow - 1) * sx + (kw - 1) * dx + 1
    l1, _ = prep_weights(w, np.float64, True)
    xp = read_padded_ifm(ctx, ifm, mem, need_h, need_w, c, 0.0, l1)

    # exact : float32 si max|x|·Σ|w| < 2^24, sinon float64 (|acc| < 2^53) ; sommes d'entiers
    _, taps = prep_weights(w, xp.dtype.type, True)
    acc = np.empty((oh, ow, oc), dtype=xp.dtype)
    tmp = None
    for ky in range(kh):
        for kx in range(kw):
            patch = xp[ky * dy: ky * dy + (oh - 1) * sy + 1: sy, kx * dx: kx * dx + (ow - 1) * sx + 1: sx, :]
            if ky == 0 and kx == 0:
                np.multiply(patch, taps[0][0], out=acc)
            else:
                if tmp is None:
                    tmp = np.empty_like(acc)
                np.multiply(patch, taps[ky][kx], out=tmp)
                acc += tmp
    acc = acc.astype(np.int64).reshape(oh * ow, oc)
    acc += bias[None, :]
    finish(ctx, ofm, mem, acc, scale, shift, rounding, (oh, ow, oc), inplace=True)
