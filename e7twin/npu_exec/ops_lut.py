"""Activation et tables LUT de l'Ethos-U55 (sigmoïde, tanh, SiLU, LeakyReLU… en int8).

Chargement : Vela copie chaque table par DMA vers la SHRAM interne (`SET_DMA0_DST_REGION` = 0x103, bit 8 = mémoire
interne, `BASE_PTR_INDEX_MEM2MEM` de register_command_stream_util.py) ; l'adresse de destination est un décalage
dans la SHRAM. Les tables occupent les 2 derniers Kio (`shram_lut_size` = 2048, emplacements de 256 o,
architecture_features.py) ; la taille de la SHRAM vient de CONFIG[15:8] (Kio : 0x30 pour l'U55-256 du HP).
Activation : `SET_ACTIVATION`[4:0] = 16 + index d'emplacement (`generate_activation` de Vela).

Sortie int8 (`convert_to_lut8` de Vela) : la valeur remise à l'échelle + zp_ofm, saturée à int8, sert d'indice
(v + 128) dans une table de 256 entrées int8 ; ACTIVATION_MIN/MAX (pleine plage pour une LUT) sont appliqués après.
Le chemin int16 (table 512 × 32 bits interpolée) et TANH/SIGMOID matériels (int16) ne sont pas exécutés.
"""
from __future__ import annotations

import numpy as np

from .cms import OpContext
from .formats import FeatureMap
from .memory import Regions

LUT_SIZE, LUT_SLOT = 2048, 256
DMA_INTERNAL = 1 << 8


def shram_size(config: int) -> int:
    return ((config >> 8) & 0xFF) * 1024 or 48 * 1024


def lut_index(ctx: OpContext) -> int | None:
    """Indice d'emplacement LUT, None sans LUT ; refuse les fonctions matérielles non exécutées."""
    f = ctx.p("SET_ACTIVATION") & 0x1F
    if f == 0:
        return None
    if 16 <= f < 24:
        return f - 16
    raise NotImplementedError(f"fonction d'activation matérielle {f} (TANH=3/SIGMOID=4, int16)")


def read_lut(ctx: OpContext, mem: Regions, ofm: FeatureMap) -> np.ndarray | None:
    idx = lut_index(ctx)
    if idx is None:
        return None
    if ofm.elem != 1:
        raise NotImplementedError("LUT sur une sortie 16/32 bits")
    shram = getattr(mem, "shram", None)
    if shram is None:
        raise NotImplementedError("LUT sans SHRAM modélisée (Regions.shram absent)")
    base = len(shram) - LUT_SIZE + idx * LUT_SLOT
    return np.frombuffer(bytes(shram[base:base + LUT_SLOT]), dtype=np.int8 if ofm.signed else np.uint8).astype(np.int64)


def activate(ctx: OpContext, mem: Regions, ofm: FeatureMap, values: np.ndarray, lo: int, hi: int,
             inplace: bool = False) -> np.ndarray:
    """Valeurs de sortie (entiers, zp_ofm compris) → saturation, LUT éventuelle, bornes d'activation."""
    lut = read_lut(ctx, mem, ofm)
    if lut is not None:
        tmin, tmax = (-128, 127) if ofm.signed else (0, 255)
        values = lut[np.clip(values, tmin, tmax).astype(np.int64) - tmin]
    return np.clip(values, lo, hi, out=values if inplace and lut is None else None)
