"""Cartes de caractéristiques (IFM/OFM) en mémoire : NHWC et NHCWB16, avec tuiles.

Adresse d'un élément (y, x, c) — `get_address` de Vela (register_command_stream_util.py) :
    tuile t : x >= largeur0 → t=1 (et y >= hauteur1 → t=3) ; sinon y >= hauteur0 → t=2
    NHWC    : base[t] + y*stride_y + x*stride_x + c*taille
    NHCWB16 : base[t] + y*stride_y + x*16*taille + (c//16)*stride_c + (c%16)*taille
Les registres STRIDE_* sont ceux écrits par Vela ; lus tels quels de la command stream.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .cms import OpContext, signed
from .memory import Regions

LAYOUTS = ("NHWC", "NHCWB16")


@dataclass
class FeatureMap:
    region: int
    bases: tuple[int, int, int, int]
    height0: int
    height1: int
    width0: int
    stride_x: int
    stride_y: int
    stride_c: int
    layout: str
    elem: int          # octets par élément
    signed: bool
    zero_point: int

    def addresses(self, height: int, width: int, depth: int) -> np.ndarray:
        """Décalages (dans la région) de chaque élément, forme [H, W, C], int64."""
        y = np.arange(height, dtype=np.int64)[:, None]
        x = np.arange(width, dtype=np.int64)[None, :]
        right = x >= self.width0                                # tuiles de droite
        lower_r = y >= self.height1
        lower_l = y >= self.height0
        tile = np.where(right, np.where(lower_r, 3, 1), np.where(lower_l, 2, 0))        # [H, W]
        yy = np.where(right, np.where(lower_r, y - self.height1, y),
                      np.where(lower_l, y - self.height0, y))
        xx = np.where(right, x - self.width0, x)
        base = np.asarray(self.bases, dtype=np.int64)[tile]
        c = np.arange(depth, dtype=np.int64)
        if self.layout == "NHWC":
            spatial = base + yy * self.stride_y + xx * self.stride_x                    # [H, W]
            return spatial[:, :, None] + c[None, None, :] * self.elem
        spatial = base + yy * self.stride_y + xx * (16 * self.elem)
        return spatial[:, :, None] + (c // 16)[None, None, :] * self.stride_c + (c % 16)[None, None, :] * self.elem

    def _span(self, addr: np.ndarray) -> tuple[int, int]:
        return int(addr.min()), int(addr.max()) + self.elem

    def read(self, mem: Regions, height: int, width: int, depth: int) -> np.ndarray:
        """Valeurs brutes [H, W, C] (int64), zero-point NON retiré."""
        addr = self.addresses(height, width, depth)
        lo, hi = self._span(addr)
        buf = np.frombuffer(mem.read(self.region, lo, hi - lo), dtype=np.uint8)
        if self.elem == 1:
            raw = buf[addr - lo]
            return raw.astype(np.int8 if self.signed else np.uint8).astype(np.int64)
        raise NotImplementedError(f"éléments de {self.elem} octets (int16/int32) : tâche T5")

    def write(self, mem: Regions, values: np.ndarray) -> None:
        """Écrit [H, W, C] (déjà saturé dans le type de sortie), en préservant les octets voisins."""
        height, width, depth = values.shape
        addr = self.addresses(height, width, depth)
        lo, hi = self._span(addr)
        buf = bytearray(mem.read(self.region, lo, hi - lo))
        view = np.frombuffer(buf, dtype=np.uint8).copy()
        if self.elem != 1:
            raise NotImplementedError(f"éléments de {self.elem} octets (int16/int32) : tâche T5")
        view[addr - lo] = values.astype(np.int64).astype(np.uint8) if not self.signed else \
            values.astype(np.int8).view(np.uint8)
        mem.write(self.region, lo, view.tobytes())


def _layout_bit(precision: int) -> str:
    return "NHCWB16" if (precision >> 6) & 1 else "NHWC"


def ifm_from_regs(ctx: OpContext) -> FeatureMap:
    prec = ctx.p("SET_IFM_PRECISION")
    kind = (prec >> 2) & 3
    if kind != 0:
        raise NotImplementedError("IFM 16/32 bits : tâche T5")
    sgn = bool(prec & 1)
    return FeatureMap(
        region=ctx.p("SET_IFM_REGION") & 7,
        bases=tuple(ctx.a(f"SET_IFM_BASE{i}") for i in range(4)),
        height0=ctx.p("SET_IFM_HEIGHT0_M1") + 1, height1=ctx.p("SET_IFM_HEIGHT1_M1") + 1,
        width0=ctx.p("SET_IFM_WIDTH0_M1") + 1,
        stride_x=ctx.a("SET_IFM_STRIDE_X"), stride_y=ctx.a("SET_IFM_STRIDE_Y"), stride_c=ctx.a("SET_IFM_STRIDE_C"),
        layout=_layout_bit(prec), elem=1, signed=sgn,
        zero_point=signed(ctx.p("SET_IFM_ZERO_POINT"), 16))


def ofm_from_regs(ctx: OpContext) -> FeatureMap:
    prec = ctx.p("SET_OFM_PRECISION")
    kind = (prec >> 1) & 3
    if kind != 0:
        raise NotImplementedError("OFM 16/32 bits : tâche T5")
    return FeatureMap(
        region=ctx.p("SET_OFM_REGION") & 7,
        bases=tuple(ctx.a(f"SET_OFM_BASE{i}") for i in range(4)),
        height0=ctx.p("SET_OFM_HEIGHT0_M1") + 1, height1=ctx.p("SET_OFM_HEIGHT1_M1") + 1,
        width0=ctx.p("SET_OFM_WIDTH0_M1") + 1,
        stride_x=ctx.a("SET_OFM_STRIDE_X"), stride_y=ctx.a("SET_OFM_STRIDE_Y"), stride_c=ctx.a("SET_OFM_STRIDE_C"),
        layout=_layout_bit(prec), elem=1, signed=bool(prec & 1),
        zero_point=signed(ctx.p("SET_OFM_ZERO_POINT"), 16))


def ifm2_from_regs(ctx: OpContext) -> FeatureMap:
    """IFM2 des opérations élémentaires (mêmes champs que l'IFM, registres `SET_IFM2_*`)."""
    prec = ctx.p("SET_IFM2_PRECISION")
    if (prec >> 2) & 3:
        raise NotImplementedError("IFM2 16/32 bits : tâche T5")
    return FeatureMap(
        region=ctx.p("SET_IFM2_REGION") & 7,
        bases=tuple(ctx.a(f"SET_IFM2_BASE{i}") for i in range(4)),
        height0=ctx.p("SET_IFM2_HEIGHT0_M1") + 1, height1=ctx.p("SET_IFM2_HEIGHT1_M1") + 1,
        width0=ctx.p("SET_IFM2_WIDTH0_M1") + 1,
        stride_x=ctx.a("SET_IFM2_STRIDE_X"), stride_y=ctx.a("SET_IFM2_STRIDE_Y"),
        stride_c=ctx.a("SET_IFM2_STRIDE_C"),
        layout=_layout_bit(prec), elem=1, signed=bool(prec & 1),
        zero_point=signed(ctx.p("SET_IFM2_ZERO_POINT"), 16))
