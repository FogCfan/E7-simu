"""Conversion d'images pour la caméra simulée (mosaïque Bayer GRBG 8 bits)."""
import numpy as np

CAMERA_SIZE = 560  # côté (px) des images caméra de mobilenetv2 (défaut de scripts/make_bayer_npy.py)


def to_bayer_grbg(rgb: np.ndarray, mirror: bool = True) -> np.ndarray:
    """HxWx3 uint8 (H, W pairs) -> mosaïque GRBG HxW ; `mirror` : miroir horizontal de la scène avant mosaïquage."""
    a = rgb[:, ::-1] if mirror else rgb
    m = np.empty(a.shape[:2], dtype=np.uint8)
    m[0::2, 0::2] = a[0::2, 0::2, 1]   # G
    m[0::2, 1::2] = a[0::2, 1::2, 0]   # R
    m[1::2, 0::2] = a[1::2, 0::2, 2]   # B
    m[1::2, 1::2] = a[1::2, 1::2, 1]   # G
    return m


def mirror_bayer(m: np.ndarray) -> np.ndarray:
    """Miroir horizontal d'une mosaïque GRBG (largeur paire) en conservant le motif (décalage d'1 pixel)."""
    return np.roll(m[:, ::-1], -1, axis=1)
