"""Image RGB -> mosaïque Bayer GRBG 8 bits (.npy 2D) pour `e7twin run --camera-image`.

À lancer dans le venv AIDGE (Pillow) :  python -I scripts/make_bayer_npy.py <image> <sortie.npy> [taille=560]
Recadrage carré centré, redimensionnement `taille`x`taille`, motif GRBG (BAYER_FORMAT de image_processing.c du SDK) :
ligne paire G R G R…, ligne impaire B G B G…
"""
import sys

import numpy as np
from PIL import Image


def main(src: str, dst: str, size: int = 560) -> None:
    im = Image.open(src).convert("RGB")
    w, h = im.size
    s = min(w, h)
    im = im.crop(((w - s) // 2, (h - s) // 2, (w - s) // 2 + s, (h - s) // 2 + s)).resize((size, size), Image.LANCZOS)
    a = np.asarray(im, dtype=np.uint8)
    m = np.empty((size, size), dtype=np.uint8)
    m[0::2, 0::2] = a[0::2, 0::2, 1]   # G
    m[0::2, 1::2] = a[0::2, 1::2, 0]   # R
    m[1::2, 0::2] = a[1::2, 0::2, 2]   # B
    m[1::2, 1::2] = a[1::2, 1::2, 1]   # G
    np.save(dst, m)
    print(dst, m.shape, m.dtype)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 560)
