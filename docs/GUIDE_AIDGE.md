# Compiler le SDK `alif_aidge_sdk` et le simuler dans E7 Twin

Ce guide mène de zéro à un top-5 ImageNet affiché dans la console UART du simulateur. Exemple : `mobilenetv2`.

Ce qui a été **vérifié** (Windows 11, PowerShell/Git Bash, décembre 2026) : la compilation (§3), le lien du `.axf` dans E7 Twin, le préréglage automatique et la simulation accélérée jusqu'au top-5 (§4 à §6). Ce qui ne l'est **pas** : l'installation du venv et des paquets AIDGE depuis zéro (§2 bis), l'export d'un nouveau modèle (§9), macOS/Linux, et tout sur la vraie carte.

`<dossier_sdk>` = le dossier où vous clonez le SDK. Exemple : `C:\Dev\AIDGE\alif_aidge_sdk`.

## 1. Prérequis

| Outil | Version vue | Rôle |
|---|---|---|
| Git | récent | clone et sous-modules (~500 Mo) |
| Python | 3.12 (le README du SDK demande 3.11 ou 3.12) | venv du SDK, outils d'export |
| CMake | 3.21 minimum (3.28.3 vu, installé dans le venv) | configuration |
| Ninja | installé dans le venv | générateur de build |
| Arm GNU Toolchain `arm-none-eabi` | le README cite 13.x ; **15.3.1** utilisé ici | compilateur ; `arm-none-eabi-gcc` doit être dans le `PATH` |
| E7 Twin | ce dépôt, avec `py -3.14` | simulation |
| Renode | 1.17 (voir le README d'E7 Twin) | émulation |

SETOOLS d'Alif (propriétaire) ne sert qu'à flasher la carte (§8). Pas besoin pour simuler.

## 2. Récupérer le SDK

```powershell
git clone --recurse-submodules https://gitlab.eclipse.org/olivierpds/alif_aidge_sdk.git <dossier_sdk>
cd <dossier_sdk>
```

Si vous avez cloné sans `--recurse-submodules` :

```powershell
git submodule update --init
```

Le SDK vient avec le modèle déjà généré dans `examples/mobilenetv2/generated/` (`model_data.cc`, `model_io.hpp`) : pour **recompiler** `mobilenetv2`, vous n'avez pas à refaire l'export du modèle.

### 2 bis. Environnement Python (non refait pour ce guide)

Le build vu utilise CMake et Ninja du venv `.venv`. Commandes du README du SDK (versions `aidge-*` 0.10.x) :

```powershell
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
pip install "aidge-core>=0.10.1,<0.11" "aidge-backend-cpu>=0.10.1,<0.11" "aidge-onnx>=0.10.1,<0.11" "aidge-quantization>=0.10.1,<0.11" onnx onnxruntime pillow numpy cmake ninja
pip install -e .
```

`cmake` et `ninja` ne figurent pas dans cette liste du README : le `.venv` existant les contient (ils viennent de PyPI). Il faut aussi `aidge_tosa` et `aidge_export_arm_ethos` (voir §9). Pour seulement compiler, `cmake`, `ninja` et le compilateur ARM suffisent.

## 3. Compiler `mobilenetv2`

Vérifié : configuration + compilation complètes en **66 s** (8 tâches parallèles), dans un dossier neuf.

```powershell
cd <dossier_sdk>
$env:PATH = "<dossier_sdk>\.venv\Scripts;$env:PATH"      # cmake et ninja du venv
arm-none-eabi-gcc --version                                # doit répondre

cmake -S . -B build-hp -G Ninja -DALIF_SUBSYSTEM=HP -DALIF_CAMERA_MODULE=ARX3A0 -DTARGET_BOARD=AppKit-e7 -DALIF_EXAMPLE=mobilenetv2
cmake --build build-hp -j8
```

- `ALIF_SUBSYSTEM=HP` : cœur M55-HP avec l'Ethos-U55-256. `HE` pour le M55-HE.
- `ALIF_CAMERA_MODULE=ARX3A0` : le capteur de l'AppKit. Le README du SDK donne `MT9M114` dans son exemple, c'est un autre module.
- `TARGET_BOARD=AppKit-e7` : AE722F80F55D5. Le build refuse un modèle exporté pour l'autre sous-système.
- Autres options : `LCD_ROTATE_180`, `LCD_MIRROR`, `CAMERA_FLIP_VERTICAL`, `ACTIVATION_BUF_SZ`.

Résultats :

- **`.axf`** (à donner au simulateur) : `build-hp\examples\mobilenetv2\mobilenetv2.axf` (≈ 9,6 Mo).
- **`.mram.bin`** (à flasher) : `build-hp\mobilenetv2.mram.bin`.

Taille vue : text 3,3 Mo, data 9 Ko, bss 4,2 Mo. L'avertissement « LOAD segment with RWX permissions » est normal.

**Piège : pas d'espace dans le chemin du dossier de build.** Le SDK passe `-Map=<dossier>/mobilenetv2.map` au lien sans guillemets. Avec `-B "C:\Dev\E7 Twin\build\x"` le lien échoue (`cannot find Twin/build/...mobilenetv2.map`). Le contournement vu : une jonction sans espace (`New-Item -ItemType Junction -Path C:\Dev\e7tj -Target "C:\Dev\E7 Twin"`, puis `-B C:/Dev/e7tj/build/x`). Le plus simple : garder `build-hp` dans le SDK, ou un chemin sans espace.

Ne modifiez pas les fichiers du SDK pour simuler. Le simulateur lit seulement le `.axf`.

## 4. Le donner au simulateur

Lancer E7 Twin : double-clic sur `E7Twin.cmd`, ou

```powershell
py -3.14 -m e7twin.cli serve
```

Puis http://127.0.0.1:8000 (`--port 8765` pour un autre port).

**Onglet Importer** :

- **Glisser-déposer** le `.axf` : le fichier est copié dans E7 Twin. Après une recompilation, il faut le redéposer.
- **« Lier un fichier de mon projet » (recommandé)** : coller `<dossier_sdk>\build-hp\examples\mobilenetv2\mobilenetv2.axf` (ou le dossier `build-hp`, le `.axf` le plus récent est alors repris). Rien n'est copié. Recompiler suffit : cliquez ensuite **« Simuler maintenant »**.

Équivalent en ligne de commande, vérifié (serveur sur le port 8765) :

```powershell
curl.exe -X POST http://localhost:8765/api/links -H "content-type: application/json" -d '{\"path\":\"<dossier_sdk>\\build-hp\\examples\\mobilenetv2\\mobilenetv2.axf\",\"name\":\"mobilenetv2\"}'
```

### Préréglage automatique

Si l'ELF contient les symboles `white_balance` et `uart_send` (cas de ce firmware), E7 Twin propose seul les réglages ci-dessous. Vérifié : `GET /api/programs/<nom>/preset` renvoie `source: "auto"`.

```json
{"se_mock": true, "uart_tx_bypass": "uart_send", "console_uart": "uart2",
 "stub_fn": "white_balance", "camera_image": "photo"}
```

(`camera_image: "photo"` seulement si `build/uploads/camera/photo.npy` existe.)

### `e7twin.json` (réglages partagés par git)

À la racine du dépôt du firmware (ou près du `.axf`) : E7 Twin le cherche dans le dossier de l'ELF puis ses parents, jusqu'au dossier `.git`. Le bouton « Enregistrer ces réglages dans le projet » l'écrit pour vous.

```json
{
  "core": "m55_hp",
  "options": {
    "se_mock": true,
    "uart_tx_bypass": "uart_send",
    "console_uart": "uart2",
    "stub_fn": "white_balance",
    "camera_image": "e7twin_camera/photo.npy"
  }
}
```

`camera_image` est relatif au fichier json. Voir aussi [`GUIDE_PROGRAMME.md`](GUIDE_PROGRAMME.md).

## 5. À quoi sert chaque contournement

Ils sont nécessaires parce qu'un morceau du SoC n'est pas émulé par Renode. **Chacun éloigne la simulation de la carte.** Détail : [`FIDELITE.md`](FIDELITE.md).

| Option | Pourquoi | Écart de fidélité |
|---|---|---|
| `uart_tx_bypass=uart_send` | Le firmware envoie la console par **DMA** (UART2). Le DMA-330 n'est pas modélisé : sans ce réglage, le texte ne sort jamais. La fonction `uart_send` est remplacée par une écriture directe. | Le débit réel de l'UART et le DMA ne sont pas simulés. Le texte est le même, pas le timing. |
| `console_uart=uart2` | Ce firmware écrit sur l'UART2, alors que le tableau de bord suppose l'UART4. | Aucun sur le contenu : seulement l'UART affichée. |
| `se_mock` | Le firmware demande des services à la **Secure Enclave** (horloges, alimentation). Elle n'est pas émulée : sans réponse, il attend indéfiniment. Le mock renvoie la requête comme réponse. | Les services ne font rien. Les horloges et profils d'alimentation ne sont pas appliqués. |
| `stub_fn=white_balance` | La balance des blancs utilise des instructions MVE `VCVT` (FP16) que **Renode 1.17 ne gère pas**. La fonction devient un `bx lr`. | **L'image vue par le NPU n'est pas celle de la carte** (balance des blancs sautée). Le top-5 simulé ne prédit pas celui de la carte. |

Sans `stub_fn=white_balance`, la simulation reste vers 2 s virtuelles (vu pendant l'essai : 240 s d'attente, 0 job NPU).

## 6. La caméra

Le CPI simulé fournit une **image fixe** : un `.npy` (trame Bayer GRBG 2D, uint8, 560×560 pour l'ARX3A0) ou une image `.png` / `.jpg` que l'interface convertit. Dans l'interface : options avancées → source d'image :

- **Image fixe** : importer un `.png` / `.jpg` (ou un `.npy`).
- **Écran du PC** / **Webcam du PC** : image en direct, envoyée en continu au simulateur.

Via l'API (vérifié pour `camera_image`) : mettre le nom d'un fichier de `build/uploads/camera/` (sans `.npy`) dans `camera_image` de `POST /api/sim/load`. Le format RAW8 (1 octet/pixel) est une hypothèse non sourcée.

## 7. Lire le résultat

Vérifié : le firmware affiche en boucle un top-5 sur **UART2** (≈ 10 s virtuelles après le départ, quelques minutes réelles en temps réel) :

```
   60%  web site
    9%  refrigerator
    7%  menu
    3%  cash machine
    1%  packet
frame 928: 45.2 fps, capture wait 6 ms, preprocess 1 ms, npu 0 ms, draw 12 ms
```

- **Console UART** : onglet Simulation. API : `GET /api/uart`.
- **Accélérer** : bouton « Accéléré » (`POST /api/sim/speed {"accelerated": true}`). Il n'accélère que les attentes (`WFI`), pas le calcul. Les « fps » et « npu 0 ms » du texte sont en **temps virtuel** : sans valeur pour la carte.
- **Onglet Écran** : l'image que le firmware dessine sur le LCD.
- **Récap** : en pause, « Générer un récap ». Il contient la charge, la mémoire, l'UART et les jobs NPU (un job = une inférence ; durée NPU non fiable, voir `GUIDE_PROGRAMME.md` §7).

Pour tout arrêter : bouton reset (ou `POST /api/sim/reset`), puis `Ctrl+C` dans la fenêtre du serveur. Vérifiez qu'il ne reste pas de `renode.exe` : `Get-Process renode`.

## 8. Vérifier avant la carte, puis flasher soi-même

```powershell
py -3.14 -m e7twin.cli check <dossier_sdk>\build-hp\examples\mobilenetv2\mobilenetv2.axf --core m55_hp
```

Résultat vu sur ce firmware : `arch` PASS, `boot` PASS, mais **`placement` FAIL** (segment à `0x80008000`, hors du slot ATOC `hp_app_mram` `[0x80200000, 0x80400000)`) et **`usage` FAIL** (dépassement MRAM). Ces deux échecs viennent de la disposition mémoire du SDK. Ils ne gênent pas la simulation. Ce firmware se flashe avec l'outil du SDK, pas avec `e7twin package` : le placement n'est pas celui que le checker attend. Je n'ai pas vérifié lequel des deux a raison sur la carte.

Flasher la vraie carte (jamais automatique, vous lancez la commande vous-même) :

```bash
tools/flash_mram.sh --cpu HP build-hp/mobilenetv2.mram.bin
```

C'est le script du SDK (bash, SETOOLS configuré avec `tools-config`, UART SE à 55000 bauds, voir le README du SDK). Pour un firmware dont le placement passe le checker, `py -3.14 -m e7twin.cli package <axf>` **affiche** la commande SETOOLS sans l'exécuter.

## 9. Utiliser son propre modèle

Chaîne : ONNX → int8 TOSA → Vela → firmware. Commandes du SDK (non rejouées pour ce guide) :

```bash
cd examples/mobilenetv2
python -m model.fetch_model
python -m model.prepare_onnx
python -m model.export --target hp --calib-dir <images> --verify
alif-aidge-export --onnx model.onnx --calib-dir calib_npy/ --out export_hp --target hp --verify
alif-aidge-gen-model --export-dir export_hp --out generated
cd ../.. && cmake --build build-hp -j8
```

Il faut en plus `aidge_tosa` et `aidge_export_arm_ethos` (pas sur PyPI ; clones et `pip install` : README du SDK, étape 2).

**Modification locale non publiée** : pour les modèles à sigmoïde (détecteur wildlife), E7 Twin a ajouté à `aidge_export_arm_ethos/export.py` un paramètre `ethos_be: bool = False` transmis à `aidge_tosa.export`. Ce n'est pas dans le dépôt public : sans lui, ces modèles ne s'exportent pas. Détails : [`SPIKE_NPU.md`](SPIKE_NPU.md) (« Cycle 19 »). Un export complet d'exemple : `scripts/export_wildlife.py` (venv AIDGE, sorties sous `build/wildlife/`).

Estimer le temps NPU sans carte : `py -3.14 -m e7twin.cli npu <model.tflite>` (estimation Vela, pas une mesure).

## 10. Problèmes fréquents

- **Démarrage figé 10 à 20 s** : normal au boot, la cause du palier n'est pas identifiée (`SPIKE_RENODE.md`). Attendez.
- **Bloqué à ~2 s virtuelles, aucune ligne de top-5** : `stub_fn=white_balance` manque. Rechargez avec le préréglage.
- **Aucun texte dans la console** : vérifier `uart_tx_bypass=uart_send` et `console_uart=uart2`.
- **Le lien échoue au chargement avec « .bin sans adresse de chargement »** : charger le `.axf` (ou passer par l'interface), pas le `.link.json` ni le `.mram.bin`.
- **Le lien est « introuvable »** : le chemin a changé, ou la compilation n'a pas eu lieu.
- **Erreur de lien `cannot find ...mobilenetv2.map`** : espace dans le chemin du build (§3).
- **`check` en FAIL** : voir §8, ce n'est pas bloquant pour simuler.
- **`e7twin` introuvable** : utiliser `py -3.14 -m e7twin.cli ...`.
- **`renode.exe` reste après un arrêt brutal** : `Stop-Process -Name renode`.
