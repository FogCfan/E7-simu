"""NPU_OP_CONV : convolution entière de l'Ethos-U55, arrondis et saturation.

Arithmétique (registres de la command stream, `register_command_stream_generator.py` de Vela) :
    acc[y,x,oc] = Σ (IFM - zp_ifm) · poids[oc,ky,kx,ic]  + biais[oc]        (le remplissage vaut zp_ifm,
                                                                              donc contribue 0)
    out         = rescale(acc, échelle[oc], décalage[oc])  + zp_ofm          (arrondi : OFM_PRECISION[15:14])
    out         = clamp(out, ACTIVATION_MIN, ACTIVATION_MAX)                 (saturation à l'activation ReLU/ReLU6…)
Échelles : flux 10 octets/canal (cœur 0) ou, si OFM_PRECISION[8] = 1, OFM_SCALE global.

Rien n'est ajusté pour « tomber juste » : seul NATURAL est vérifié contre TOSA (tests/test_npu_exec.py) ;
TFL et TRUNCATE sont écrits d'après leur définition et ne sont pas encore couverts par une fixture.
"""
from __future__ import annotations

import numpy as np

from .cms import OpContext, signed
from .formats import FeatureMap, ifm_from_regs, ofm_from_regs
from .memory import Regions
from .ops_lut import activate, lut_index
from .weights import U55_UBLOCK, WeightGeometry, decode_scales, decode_weights

ROUND_TFL, ROUND_TRUNCATE, ROUND_NATURAL = 0, 1, 2


def kernel_params(ctx: OpContext) -> dict:
    p = ctx.p("SET_KERNEL_STRIDE")
    dil_x, dil_y = 1 + ((p >> 3) & 1), 1 + ((p >> 4) & 1)
    return {
        "kh": ctx.p("SET_KERNEL_HEIGHT_M1") // dil_y + 1,
        "kw": ctx.p("SET_KERNEL_WIDTH_M1") // dil_x + 1,
        "dil_x": dil_x, "dil_y": dil_y,
        "stride_x": 1 + (p & 1) + (((p >> 6) & 7) << 1),
        "stride_y": 1 + ((p >> 1) & 1) + (((p >> 9) & 7) << 1),
        "partkernel": bool((p >> 2) & 1),
    }


def rescale(acc: np.ndarray, scale: np.ndarray, shift: np.ndarray, rounding: int,
            inplace: bool = False) -> np.ndarray:
    """acc·échelle >> décalage avec l'arrondi demandé ; acc [..., C], échelle/décalage [C].

    `inplace` : acc (int64, possédé par l'appelant) sert de tampon, une seule passe par opération."""
    scale = scale.astype(np.int64, copy=False)
    shift = shift.astype(np.int64, copy=False)
    # acc (≤ 2^40) · échelle (< 2^32) peut dépasser int64 : on bascule alors sur des entiers Python.
    amax = max(abs(int(acc.max(initial=0))), abs(int(acc.min(initial=0)))) if acc.size else 0
    big = amax * int(scale.max(initial=0)) >= (1 << 62)
    if (inplace and not big and rounding in (ROUND_NATURAL, ROUND_TRUNCATE) and acc.dtype == np.int64
            and acc.flags.writeable):
        acc *= scale
        if rounding == ROUND_NATURAL:
            acc += np.where(shift > 0, np.int64(1) << np.maximum(shift - 1, 0), 0)
        acc >>= shift
        return acc
    a = acc.astype(object) if big else acc
    s = scale.astype(object) if big else scale
    prod = a * s
    sh = shift.astype(object) if big else shift
    if rounding == ROUND_NATURAL:         # arrondi à l'entier le plus proche, égalités vers +∞
        half = np.where(shift > 0, (1 << np.maximum(shift - 1, 0)), 0)
        out = (prod + (half.astype(object) if big else half)) >> sh
    elif rounding == ROUND_TRUNCATE:      # sans arrondi : plancher
        out = prod >> sh
    elif rounding == ROUND_TFL:           # TFLite : SaturatingRoundingDoublingHighMul puis division arrondie par 2^(shift-31)
        out = _tfl_rescale(acc, scale, shift)
    else:
        raise NotImplementedError(f"mode d'arrondi {rounding}")
    return np.asarray(out, dtype=np.int64) if big else out


def _tfl_rescale(acc, scale, shift):
    ab = acc.astype(object) * scale.astype(object)
    nudge = np.where(ab >= 0, 1 << 30, 1 - (1 << 30)).astype(object)
    num = ab + nudge
    high = np.where(num >= 0, num // (1 << 31), -((-num) // (1 << 31))).astype(object)   # division vers zéro
    right = np.maximum(shift - 31, 0).astype(object)
    mask = (1 << right) - 1
    rem = high & mask
    thr = (mask >> 1) + np.where(high < 0, 1, 0).astype(object)
    return (high >> right) + np.where(rem > thr, 1, 0).astype(object)


def read_scales(ctx: OpContext, mem: Regions, channels: int):
    """(biais, échelle, décalage, arrondi) : échelle globale (OFM_PRECISION[8]) ou flux de 10 o/canal."""
    prec = ctx.p("SET_OFM_PRECISION")
    rounding = (prec >> 14) & 3
    if (prec >> 8) & 1:
        g = ctx.a("SET_OFM_SCALE")
        return (np.zeros(channels, np.int64), np.full(channels, g & 0xFFFFFFFF, np.int64),
                np.full(channels, (g >> 32) & 0x3F, np.int64), rounding)
    slen = ctx.a("SET_SCALE_LENGTH") & 0xFFFFFFFF
    sstream = mem.read(ctx.p("SET_SCALE_REGION") & 7, ctx.a("SET_SCALE_BASE"), slen)
    bias, scale, shift = decode_scales(sstream, channels)
    return bias, scale, shift, rounding


UPSCALE_NEAREST = 1                                  # NPU_SET_IFM_UPSCALE : 0 NONE, 1 NEAREST, 2 TRANSPOSE


F32_EXACT = 1 << 24                                  # entiers exacts en float32 (toute somme partielle < 2^24)


def read_padded_ifm(ctx: OpContext, ifm: FeatureMap, mem: Regions, need_h: int, need_w: int, depth: int,
                    fill: float, l1: int | None = None) -> np.ndarray:
    """IFM [need_h, need_w, depth] float64, zero-point retiré, bordure `fill`.

    La taille réelle se déduit du remplissage (le matériel n'a pas de registre de taille d'IFM).
    `l1` (max sur les canaux de sortie de Σ|poids|) autorise float32 : |acc| ≤ max|x|·l1 < 2^24, donc toute
    somme partielle de produits entiers est exacte, dans n'importe quel ordre de sommation."""
    pt, pl = ctx.p("SET_IFM_PAD_TOP"), ctx.p("SET_IFM_PAD_LEFT")
    pb, pr = ctx.p("SET_IFM_PAD_BOTTOM"), ctx.p("SET_IFM_PAD_RIGHT")
    ih, iw = max(need_h - pt - pb, 1), max(need_w - pl - pr, 1)
    up = ctx.p("SET_IFM_UPSCALE")
    if up == UPSCALE_NEAREST:
        # Rééchantillonnage ×2 au plus proche (Resize nearest de Vela) : l'IFM en mémoire est la petite carte,
        # chaque élément est lu pour 2×2 positions de la grille agrandie, sur laquelle s'appliquent noyau et
        # remplissage (Vela : resampling_mode.NEAREST, ifm_upscale).
        x = ifm.read(mem, (ih + 1) // 2, (iw + 1) // 2, depth, np.int16)
        x = np.repeat(np.repeat(x, 2, axis=0), 2, axis=1)[:ih, :iw, :]
    elif up:
        raise NotImplementedError(f"IFM_UPSCALE={up} (TRANSPOSE : convolution transposée)")
    else:
        x = ifm.read(mem, ih, iw, depth, np.int16)
    zp = ifm.zero_point
    dt = np.float64
    if l1 is not None and x.size:
        xmax = max(abs(int(x.max()) - zp), abs(int(x.min()) - zp))
        if xmax * l1 < F32_EXACT:
            dt = np.float32
    rh, rw = min(ih, need_h - pt), min(iw, need_w - pl)
    if (pt, pl, rh, rw) == (0, 0, need_h, need_w):
        xp = np.empty((need_h, need_w, depth), dtype=dt)
    else:
        xp = np.full((need_h, need_w, depth), fill, dtype=dt)
    np.subtract(x[:rh, :rw, :], dt(zp), out=xp[pt:pt + rh, pl:pl + rw, :])
    return xp


def clamp_bounds(ctx: OpContext, ofm: FeatureMap) -> tuple[int, int]:
    """Bornes de saturation : type de sortie ∩ [ACTIVATION_MIN, ACTIVATION_MAX]."""
    lo, hi = (-128, 127) if ofm.signed else (0, 255)
    if ofm.signed:
        amin, amax = signed(ctx.p("SET_ACTIVATION_MIN"), 16), signed(ctx.p("SET_ACTIVATION_MAX"), 16)
    else:
        amin, amax = ctx.p("SET_ACTIVATION_MIN"), ctx.p("SET_ACTIVATION_MAX")
    return max(lo, amin), min(hi, amax)


def finish(ctx: OpContext, ofm: FeatureMap, mem: Regions, acc: np.ndarray, scale, shift, rounding: int,
           shape: tuple[int, int, int], inplace: bool = False) -> None:
    """Remise à l'échelle, zero-point OFM, saturation, écriture. acc : [H·W, C] entiers.

    `inplace` : acc (int64) appartient à l'appelant et peut être écrasé."""
    out = rescale(acc, scale, shift, rounding, inplace)
    if out is acc:
        out += ofm.zero_point
    else:
        out = out + ofm.zero_point
    lo, hi = clamp_bounds(ctx, ofm)
    ofm.write(mem, activate(ctx, mem, ofm, out, lo, hi, inplace=True).reshape(shape))


_WPREP: dict = {}


def prep_weights(w: np.ndarray, dt, depthwise: bool):
    """(l1, taps) : l1 = max_oc Σ|poids| ; taps[ky][kx] contigus dans le type de calcul (cache par tableau de poids)."""
    e = _WPREP.get(id(w))
    if e is None or e[0] is not w:
        if len(_WPREP) > 512:
            _WPREP.clear()
        e = _WPREP[id(w)] = [w, int(np.abs(w).reshape(w.shape[0], -1).sum(axis=1).max(initial=0)), {}]
    key = (dt, depthwise)
    if key not in e[2]:
        if depthwise:
            e[2][key] = [[np.ascontiguousarray(w[:, ky, kx, 0]).astype(dt) for kx in range(w.shape[2])]
                         for ky in range(w.shape[1])]
        else:
            e[2][key] = [[np.ascontiguousarray(w[:, ky, kx, :].T).astype(dt) for kx in range(w.shape[2])]
                         for ky in range(w.shape[1])]
    return e[1], e[2][key]


def load_weights(ctx: OpContext, mem: Regions, macs_per_cc: int, wcache: dict | None, oc: int, ic: int,
                 kh: int, kw: int, k: dict, depthwise: bool) -> np.ndarray:
    """Poids décodés [oc, kh, kw, ic] (OHWI), avec cache par (flux, géométrie)."""
    if macs_per_cc not in U55_UBLOCK:
        raise NotImplementedError(f"macs_per_cc={macs_per_cc}")
    _, ifm_ub, ofm_ub = U55_UBLOCK[macs_per_cc]
    geom = WeightGeometry(oc, ic, kh, kw, ctx.p("SET_OFM_BLK_DEPTH_M1") + 1, k["partkernel"], depthwise,
                          8, k["dil_x"], k["dil_y"], ifm_ub, ofm_ub)
    wlen = ctx.a("SET_WEIGHT_LENGTH") & 0xFFFFFFFF
    wstream = mem.read(ctx.p("SET_WEIGHT_REGION") & 7, ctx.a("SET_WEIGHT_BASE"), wlen)
    key = (hash(wstream), geom)
    if wcache is not None and key in wcache:
        return wcache[key]
    w = decode_weights(wstream, geom)
    if wcache is not None:
        wcache[key] = w
    return w


def run_conv(ctx: OpContext, mem: Regions, macs_per_cc: int, wcache: dict | None = None) -> None:
    if ctx.p("SET_IFM_UPSCALE"):
        raise NotImplementedError("IFM_UPSCALE (convolution transposée) : tâche T5")
    lut_index(ctx)                               # refuse TANH/SIGMOID matériels (int16) ; LUT 16..23 acceptées
    k = kernel_params(ctx)
    ifm, ofm = ifm_from_regs(ctx), ofm_from_regs(ctx)
    ic, oc = ctx.p("SET_IFM_DEPTH_M1") + 1, ctx.p("SET_OFM_DEPTH_M1") + 1
    oh, ow = ctx.p("SET_OFM_HEIGHT_M1") + 1, ctx.p("SET_OFM_WIDTH_M1") + 1
    sy, sx, dy, dx, kh, kw = k["stride_y"], k["stride_x"], k["dil_y"], k["dil_x"], k["kh"], k["kw"]

    # --- poids et échelles (cœur 0 : l'U55 n'a qu'un cœur, WEIGHT1/SCALE1 inutilisés)
    w = load_weights(ctx, mem, macs_per_cc, wcache, oc, ic, kh, kw, k, False)
    bias, scale, shift, rounding = read_scales(ctx, mem, oc)

    need_h, need_w = (oh - 1) * sy + (kh - 1) * dy + 1, (ow - 1) * sx + (kw - 1) * dx + 1
    l1, _ = prep_weights(w, np.float64, False)
    xp = read_padded_ifm(ctx, ifm, mem, need_h, need_w, ic, 0.0, l1)

    # --- accumulation exacte : float32 si max|x|·Σ|w| < 2^24, sinon float64 (|acc| < 2^53) ; sommes d'entiers
    _, taps = prep_weights(w, xp.dtype.type, False)
    acc = None
    for ky in range(kh):
        for kx in range(kw):
            patch = xp[ky * dy: ky * dy + (oh - 1) * sy + 1: sy, kx * dx: kx * dx + (ow - 1) * sx + 1: sx, :]
            part = patch.reshape(oh * ow, ic) @ taps[ky][kx]
            if acc is None:
                acc = part
            else:
                acc += part
    acc = acc.astype(np.int64)
    acc += bias[None, :]

    finish(ctx, ofm, mem, acc, scale, shift, rounding, (oh, ow, oc), inplace=True)
