"""Décodage des poids (mlw) et des flux échelle/biais de l'Ethos-U55.

* Flux échelle/biais : 10 octets par canal de sortie (`encode_bias` de Vela) :
  biais signé 40 bits (octets 0-4), échelle uint32 (5-8), décalage 6 bits (9).
* Poids : flux compressé `mlw` → `ethosu.mlw_codec.decode` rend les poids dans l'ordre
  matériel (blocs, micro-blocs, parcours « part-kernel » ou « depth-first », bourrage à 0).
  Le matériel n'a pas d'ordre documenté hors Vela : on obtient la permutation en
  interrogeant le codeur de Vela lui-même (`reorder_encode`), sonde par plans de bits
  (voir `_permutation`), ce qui garantit la cohérence avec ce que Vela a encodé.
  Les poids rendus ont déjà le zero-point des poids retiré (Vela le fait avant d'encoder).
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

import hashlib
import os
import tempfile
from pathlib import Path

import numpy as np

SUBKERNEL_MAX = 8  # ArchitectureFeatures.SubKernelMax (hauteur = largeur)

# macs_per_cc (CONFIG[3:0]) → (MAC, ublock IFM depth, ublock OFM depth) pour l'U55 (Vela 5.2, un seul cœur).
U55_UBLOCK = {5: (32, 8, 4), 6: (64, 8, 8), 7: (128, 8, 8), 8: (256, 8, 8)}


class WeightError(ValueError):
    pass


def _codec():
    try:
        from ethosu import mlw_codec
    except ImportError as e:  # pragma: no cover - message utilisateur
        raise ImportError("décodage des poids Ethos-U : installer `ethos-u-vela` "
                          "(pip install e7twin[npu])") from e
    return mlw_codec


@dataclass(frozen=True)
class WeightGeometry:
    ofm_depth: int
    ifm_depth: int
    kernel_h: int           # non dilaté
    kernel_w: int
    ofm_block_depth: int
    partkernel: bool
    depthwise: bool
    ifm_bits: int
    dilation_x: int
    dilation_y: int
    ifm_ublock_depth: int
    ofm_ublock_depth: int


def _disk_dir() -> Path | None:
    """Cache disque (permutations, poids décodés) : E7TWIN_NPU_CACHE, « off » le désactive. Purement un
    accélérateur : le contenu est entièrement déterminé par sa clé (géométrie/flux + version de Vela)."""
    d = os.environ.get("E7TWIN_NPU_CACHE")
    if d == "off":
        return None
    p = Path(d) if d else Path(tempfile.gettempdir()) / "e7twin_npu_cache"
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return p


def _disk_key(kind: str, *parts) -> str:
    try:
        from importlib.metadata import version
        ver = version("ethos-u-vela")
    except Exception:  # noqa: BLE001
        ver = "?"
    h = hashlib.sha1(("|".join([kind, ver] + [str(x) for x in parts])).encode() if not any(
        isinstance(x, bytes) for x in parts) else b"|".join(
        [kind.encode(), ver.encode()] + [x if isinstance(x, bytes) else str(x).encode() for x in parts]))
    return f"{kind}-{h.hexdigest()}.npy"


def _disk_load(name: str):
    d = _disk_dir()
    if d is None:
        return None
    try:
        return np.load(d / name)
    except Exception:  # noqa: BLE001 - absent ou corrompu : on recalcule
        return None


def _disk_store(name: str, arr: np.ndarray) -> None:
    d = _disk_dir()
    if d is None:
        return
    try:
        tmp = d / f"{name}.{os.getpid()}.tmp"
        with open(tmp, "wb") as f:
            np.save(f, arr)
        os.replace(tmp, d / name)
    except OSError:
        pass


@lru_cache(maxsize=256)
def _permutation(g: WeightGeometry) -> np.ndarray:
    key = _disk_key("perm", g)
    perm = _disk_load(key)
    if perm is not None:
        return perm.astype(np.int64)
    perm = _permutation_probe(g)
    _disk_store(key, perm.astype(np.int32))
    return perm


def _permutation_probe(g: WeightGeometry) -> np.ndarray:
    """Indice (dans le volume OHWI aplati) de chaque position du flux décodé, -1 = bourrage.

    On encode, avec le codeur de Vela, des volumes dont chaque valeur vaut 1 + bit b de son
    indice (b = 0, 1, …) : le décodage rend, pour chaque position du flux, le bit b de
    l'indice d'origine. Le codage est sans perte, donc cette lecture est exacte.
    """
    codec = _codec()
    shape = (g.ofm_depth, g.kernel_h, g.kernel_w, g.ifm_depth)
    n = int(np.prod(shape))
    flat = np.arange(n, dtype=np.int64)
    perm = None
    for bit in range(max(1, int(n - 1).bit_length())):
        vol = (1 + ((flat >> bit) & 1)).astype(np.int16).reshape(shape)
        enc, _ = codec.reorder_encode(
            g.ifm_ublock_depth, g.ofm_ublock_depth, vol, g.ofm_block_depth, g.depthwise, g.partkernel,
            g.ifm_bits, SUBKERNEL_MAX // g.dilation_y, SUBKERNEL_MAX // g.dilation_x)
        dec = np.asarray(codec.decode(bytearray(enc)), dtype=np.int64)
        if perm is None:
            perm = np.zeros(len(dec), dtype=np.int64)
            pad = dec == 0
        elif len(dec) != len(perm) or not np.array_equal(dec == 0, pad):
            raise WeightError("sonde de permutation incohérente")
        perm += np.where(pad, 0, (dec - 1)) << bit
    perm[pad] = -1
    return perm


def decode_weights(stream: bytes, g: WeightGeometry) -> np.ndarray:
    """Flux mlw d'un cœur → poids int16 [ofm_depth, kh, kw, ifm_depth] (OHWI)."""
    key = _disk_key("w", g, bytes(stream))
    hit = _disk_load(key)
    if hit is not None:
        return hit.astype(np.int64)
    out = _decode_weights(stream, g)
    _disk_store(key, out.astype(np.int16))
    return out


def _decode_weights(stream: bytes, g: WeightGeometry) -> np.ndarray:
    perm = _permutation(g)
    dec = np.asarray(_codec().decode(bytearray(stream)), dtype=np.int64)
    if len(dec) < len(perm):
        raise WeightError(f"flux de poids trop court : {len(dec)} décodés, {len(perm)} attendus")
    dec = dec[:len(perm)]                     # l'excédent éventuel est du bourrage d'alignement
    out = np.zeros(g.ofm_depth * g.kernel_h * g.kernel_w * g.ifm_depth, dtype=np.int64)
    keep = perm >= 0
    out[perm[keep]] = dec[keep]
    return out.reshape(g.ofm_depth, g.kernel_h, g.kernel_w, g.ifm_depth)


def decode_scales(stream: bytes, channels: int):
    """Flux échelle/biais → (bias int64, scale int64, shift int64), un élément par canal."""
    if len(stream) < 10 * channels:
        raise WeightError(f"flux d'échelles trop court : {len(stream)} o pour {channels} canaux")
    raw = np.frombuffer(stream[:10 * channels], dtype=np.uint8).reshape(channels, 10).astype(np.int64)
    bias = sum(raw[:, i] << (8 * i) for i in range(5))
    bias = np.where(bias >= 1 << 39, bias - (1 << 40), bias)
    scale = sum(raw[:, 5 + i] << (8 * i) for i in range(4))
    shift = raw[:, 9] & 0x3F
    return bias, scale, shift
