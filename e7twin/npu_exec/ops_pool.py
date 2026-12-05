"""NPU_OP_POOL : pooling MAX / AVERAGE / REDUCE_SUM (param 0 / 1 / 2, `pooling_mode` de Vela).

    AVERAGE, REDUCE_SUM : acc = Σ_fenêtre (IFM − zp_ifm) ; sortie = rescale(acc, OFM_SCALE) + zp_ofm
                          (Vela place pour AVERAGE sans remplissage une échelle globale `quantise_pooling_scale`,
                          arrondi lu dans OFM_PRECISION ; sinon flux échelle/biais par canal)
    MAX                 : max_fenêtre (IFM − zp_ifm) + zp_ofm, sans mise à l'échelle (Vela exige IFM et OFM de
                          même quantification) ; les cases de remplissage sont exclues du maximum.
Puis saturation à [ACTIVATION_MIN, ACTIVATION_MAX]. La profondeur de l'OFM est celle de l'IFM.
Remplissage + AVERAGE : le remplissage compte pour 0 dans la somme ; Vela n'émet ce cas qu'avec une échelle par
canal (non vérifié contre TOSA, aucun cas dans MobileNetV2) — refusé explicitement.
"""
from __future__ import annotations

import numpy as np

from .cms import OpContext
from .formats import ifm_from_regs, ofm_from_regs
from .memory import Regions
from .ops_lut import activate, lut_index
from .ops_conv import clamp_bounds, finish, kernel_params, read_padded_ifm, read_scales, UPSCALE_NEAREST

POOL_MAX, POOL_AVERAGE, POOL_SUM = 0, 1, 2


def run_pool(ctx: OpContext, mem: Regions) -> None:
    if ctx.p("SET_IFM_UPSCALE") not in (0, UPSCALE_NEAREST):   # NEAREST : lu par read_padded_ifm
        raise NotImplementedError("IFM_UPSCALE TRANSPOSE en POOL")
    lut_index(ctx)                               # refuse TANH/SIGMOID matériels (int16) ; LUT 16..23 acceptées
    mode = ctx.param
    if mode not in (POOL_MAX, POOL_AVERAGE, POOL_SUM):
        raise NotImplementedError(f"mode de pooling {mode}")
    k = kernel_params(ctx)
    ifm, ofm = ifm_from_regs(ctx), ofm_from_regs(ctx)
    c = ctx.p("SET_IFM_DEPTH_M1") + 1
    if ctx.p("SET_OFM_DEPTH_M1") + 1 != c:
        raise NotImplementedError("POOL : profondeurs IFM et OFM différentes")
    oh, ow = ctx.p("SET_OFM_HEIGHT_M1") + 1, ctx.p("SET_OFM_WIDTH_M1") + 1
    sy, sx, kh, kw = k["stride_y"], k["stride_x"], k["kh"], k["kw"]
    padded = any(ctx.p(f"SET_IFM_PAD_{s}") for s in ("TOP", "LEFT", "BOTTOM", "RIGHT"))
    need_h, need_w = (oh - 1) * sy + kh, (ow - 1) * sx + kw

    if mode == POOL_MAX:
        xp = read_padded_ifm(ctx, ifm, mem, need_h, need_w, c, -1e9)
        best = np.full((oh, ow, c), -1e9)
        for ky in range(kh):
            for kx in range(kw):
                best = np.maximum(best, xp[ky: ky + (oh - 1) * sy + 1: sy, kx: kx + (ow - 1) * sx + 1: sx, :])
        if (ctx.p("SET_OFM_PRECISION") >> 8) & 1:
            # Échelle globale OFM_SCALE : Vela y fusionne le RESCALE qui suit un MAX_POOL (ex. 3e MaxPool du
            # SPPF avant un Concat requantifié, generate_ofm_scaling_for_pooling) ; (1, 0) vaut l'identité.
            bias, scale, shift, rounding = read_scales(ctx, mem, c)
            finish(ctx, ofm, mem, best.astype(np.int64).reshape(oh * ow, c) + bias[None, :], scale, shift,
                   rounding, (oh, ow, c))
            return
        lo, hi = clamp_bounds(ctx, ofm)
        ofm.write(mem, activate(ctx, mem, ofm, best.astype(np.int64) + ofm.zero_point, lo, hi))
        return

    if padded:
        raise NotImplementedError("AVERAGE/REDUCE_SUM avec remplissage (échelle par canal de Vela non vérifiée)")
    xp = read_padded_ifm(ctx, ifm, mem, need_h, need_w, c, 0.0)
    acc = np.zeros((oh, ow, c), dtype=np.float64)          # exact : fenêtre ≤ 2^16 éléments × 2^8
    for ky in range(kh):
        for kx in range(kw):
            acc += xp[ky: ky + (oh - 1) * sy + 1: sy, kx: kx + (ow - 1) * sx + 1: sx, :]
    bias, scale, shift, rounding = read_scales(ctx, mem, c)
    acc = np.rint(acc).astype(np.int64).reshape(oh * ow, c) + bias[None, :]
    finish(ctx, ofm, mem, acc, scale, shift, rounding, (oh, ow, c))
