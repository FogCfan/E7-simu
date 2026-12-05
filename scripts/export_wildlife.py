r"""Prépare le détecteur wildlife (MegaDetector v6, YOLOv10-c réentraîné) pour l'exécuteur NPU (agent 08, T5).
À lancer dans le venv AIDGE ; rien n'est versionné, tout est écrit sous build/wildlife/ :
    C:\Dev\AIDGE\alif_aidge_sdk\.venv\Scripts\python.exe -I scripts/export_wildlife.py [--onnx X] [--size 640]
1. coupe l'ONNX avant le post-traitement YOLO, aux deux sorties de configs/detector.yaml (graph_cut) ;
2. plie les constantes (ONNX Runtime BASIC, comme MountAIn) et écrit des tableaux de calibration float NCHW [0, 1] (letterbox gris 114, RGB) ;
3. lance `alif_aidge_sdk.export` avec les mêmes options que MobileNetV2 (target hp, Shared_Sram, MSE).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "build" / "wildlife"
MOUNTAIN_SRC = Path(r"C:\Dev\AIDGE\AIDGE-MountAIn\src")
ONNX = Path(r"C:\Users\rouet\Downloads\AIDGE Training\detector_v6_trained_640.onnx")
CUT = ["/model.23/Concat_output_0", "/model.23/Concat_1_output_0"]   # boxes (1,64,N), scores (1,3,N)
SAMPLES = Path(r"C:\Dev\AIDGE\AIDGE-MountAIn\data\samples")
IMAGENET = Path(r"C:\Dev\AIDGE\imagenet-sample-images")
ANIMALS = ("red_fox", "timber_wolf", "brown_bear", "hare", "fox_squirrel", "ibex", "lynx", "wild_boar", "badger")


def letterbox(path: Path, size: int) -> np.ndarray:
    from PIL import Image
    im = Image.open(path).convert("RGB")
    r = size / max(im.size)
    im = im.resize((max(1, round(im.width * r)), max(1, round(im.height * r))), Image.BILINEAR)
    canvas = Image.new("RGB", (size, size), (114, 114, 114))
    canvas.paste(im, ((size - im.width) // 2, (size - im.height) // 2))
    return (np.asarray(canvas, dtype=np.float32) / 255.0).transpose(2, 0, 1)[None]


def images() -> list[Path]:
    out = sorted(SAMPLES.glob("*.jp*g"))
    for key in ANIMALS:
        out += sorted(IMAGENET.glob(f"*_{key}.JPEG"))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--onnx", type=Path, default=ONNX)
    ap.add_argument("--size", type=int, default=640)
    ap.add_argument("--nb-samples", type=int, default=8)
    a = ap.parse_args()
    import onnx
    from onnx.utils import Extractor

    OUT.mkdir(parents=True, exist_ok=True)
    cut = OUT / "detector_cut.onnx"
    model = onnx.load(str(a.onnx))
    sub = Extractor(model).extract_model([model.graph.input[0].name], CUT)
    onnx.save(sub, str(cut))
    # Pliage des constantes par ONNX Runtime (niveau BASIC), comme scripts/detector/export_cpp.py de MountAIn :
    # sans lui, aidge ne connaît pas le rang des Reshape/Concat de la tête.
    import onnxruntime as ort
    folded = OUT / "detector_cut_folded.onnx"
    opts = ort.SessionOptions()
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
    opts.optimized_model_filepath = str(folded)
    ort.InferenceSession(str(cut), opts, providers=["CPUExecutionProvider"])
    calib = OUT / "calib"
    calib.mkdir(exist_ok=True)
    for i, p in enumerate(images()):
        np.save(calib / f"{i:02d}_{p.stem}.npy", letterbox(p, a.size))
    print(f"ONNX coupé -> {cut} ; {len(list(calib.glob('*.npy')))} tableaux de calibration", flush=True)
    # Import aidge : le `load_model` du SDK fixe le format NCHW avant de propager les dimensions, ce qui
    # échoue sur les Concat de la tête YOLO. On reprend l'import de MountAIn (src/mountain/aidge/graph.py :
    # producteurs constants, scalaires 0-D promus, propagation avec dépendance aux données), puis le reste
    # du flux du SDK (quantification, export Ethos + Vela) sans modification.
    import importlib.util

    import aidge_core
    from alif_aidge_sdk import export as sdk
    # chargé par chemin : le paquet mountain.aidge importe aidge_export_cpp, absent du venv du SDK
    spec = importlib.util.spec_from_file_location("mountain_graph", MOUNTAIN_SRC / "mountain" / "aidge" / "graph.py")
    mgraph = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mgraph)

    def load_model(onnx_path, input_dims, fuse_batchnorm=True):
        dims = list(input_dims)
        model = mgraph.load_graph(onnx_path, dims, fold_constants=False, remove_flatten=True, promote_scalars=True,
                                  allow_data_dependency=True)
        if fuse_batchnorm:
            aidge_core.fuse_batchnorm(model)
        # Format laissé « default » pendant la PTQ : les nœuds insérés par aidge_quantization naissent en
        # « default » et le Concat exige des entrées de même format ; aucun format NCHW n'est posé.
        # Tête YOLO : la PTQ insère un Quantizer en « ncw » derrière le premier Reshape 3-D, les autres restent
        # « default » → le Concat refuse. On étiquette d'avance toutes les sorties 3-D en « ncw » (étiquette seule).
        for node in model.get_nodes():
            op = node.get_operator()
            for i in range(op.nb_outputs()):
                t = op.get_output(i)
                if t is not None and len(t.dims) == 3:
                    t.set_data_format(aidge_core.dformat.ncw)
        if not model.forward_dims(dims=[dims], allow_data_dependency=True):
            raise RuntimeError("propagation des dimensions impossible")
        return model

    sdk.load_model = load_model
    # Resize d'aidge produit une sortie au format « default » : un Concat qui la mêle à des tenseurs NCHW échoue.
    # Tout le graphe reste donc en « default », tenseurs d'entrée compris (to_tensor du SDK les marque NCHW).
    def to_tensor(array):
        t = aidge_core.Tensor(np.ascontiguousarray(array, dtype=np.float32))
        t.set_backend("cpu")
        return t

    sdk.to_tensor = to_tensor
    aidge_core.Log.set_console_level(aidge_core.Level.Error)
    arrays = [np.load(p) for p in sorted(calib.glob("*.npy"))]
    # Étapes de `sdk.export_model` (load → quantize → export_ethos, mêmes options), sans sa comparaison CPU
    # finale : `run_aidge` compile le graphe quantifié pour le backend cpu d'aidge, qui n'a pas d'impl `Pad`
    # float32 → int8 (registrar manquant) et lève après l'écriture des binaires. La référence de T5 est
    # tosa_reference_model (scripts/run_npu_model.py), pas aidge cpu ; model_io.json n'est donc pas écrit.
    import time
    dims = [1, 3, a.size, a.size]
    t0 = time.time()
    model = sdk.load_model(folded, dims)
    sdk.quantize(model, sdk.calibration_tensors(arrays, dims, a.nb_samples), "MSE")
    print(f"[export] quantization took {time.time() - t0:.1f}s", flush=True)
    t0 = time.time()
    tosa, tflite = sdk.export_ethos(model, OUT / "export_hp", dims, target="hp", ethos_be=True,
                                    memory_mode="Shared_Sram", config_ini=sdk.VELA_CONFIG_INI)
    print(f"[export] export took {time.time() - t0:.1f}s -> {tosa} ; {tflite}", flush=True)

if __name__ == "__main__":
    main()
