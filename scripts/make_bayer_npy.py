"""Image RGB -> mosaïque Bayer GRBG 8 bits (.npy 2D) pour `e7twin run --camera-image`.

À lancer dans le venv AIDGE (Pillow) :  python -I scripts/make_bayer_npy.py <image> <sortie.npy> [taille=560] [--no-mirror]
Recadrage carré centré, redimensionnement `taille`x`taille`, motif GRBG (BAYER_FORMAT de image_processing.c du SDK) :
ligne paire G R G R…, ligne impaire B G B G…

Orientation : sur la vraie carte (constaté par l'utilisateur, mobilenetv2, texte devant la caméra, affichage pivoté de
180° par le dashboard) le texte se lit à l'endroit ; avec une image « à l'endroit » telle quelle, la simulation la
montre en miroir horizontal. Le capteur livre donc le tampon miroité en horizontal : on le reproduit ici (défaut).
"""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # lancé avec -I : rendre `e7twin` importable
from e7twin.camera import CAMERA_SIZE, mirror_bayer, to_bayer_grbg  # noqa: E402,F401


def main(src: str, dst: str, size: int = CAMERA_SIZE, mirror: bool = True) -> None:
    from PIL import Image
    im = Image.open(src).convert("RGB")
    w, h = im.size
    s = min(w, h)
    im = im.crop(((w - s) // 2, (h - s) // 2, (w - s) // 2 + s, (h - s) // 2 + s)).resize((size, size), Image.LANCZOS)
    m = to_bayer_grbg(np.asarray(im, dtype=np.uint8), mirror)
    np.save(dst, m)
    print(dst, m.shape, m.dtype)


if __name__ == "__main__":
    args = [x for x in sys.argv[1:] if not x.startswith("--")]
    main(args[0], args[1], int(args[2]) if len(args) > 2 else 560, "--no-mirror" not in sys.argv)
