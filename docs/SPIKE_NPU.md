# Spike NPU — simuler l'Ethos-U55 dans Renode avec de vraies sorties

Agent 08, cycle 39. Ce document est une **conception avec preuve de faisabilité**. Aucune implémentation n'est livrée.
Cible : `mobilenetv2.axf` du SDK `C:\Dev\AIDGE\alif_aidge_sdk` (caméra → Ethos-U55 du M55-HP → écran), puis le détecteur « wildlife ».
Preuve : `scripts/spike_npu_cms.py` (voir §3).

## 1. Recommandation en bref

**Approche (a) : un exécuteur fonctionnel de la command stream**, écrit en CPython avec numpy. Il tourne dans un processus « worker » à côté de Renode. Dans Renode, un **périphérique Python** se charge des registres, de l'IRQ et du délai virtuel.

- **Pourquoi (a)** :
  - La command stream contient déjà toute l'arithmétique choisie par Vela (échelles, décalages, arrondi `NATURAL`, bornes d'activation, format NHCWB16). L'exécuter, c'est reproduire la carte par construction, alors qu'un modèle de référence ne reproduit que la sémantique du graphe.
  - Il fonctionne avec **n'importe quel `.axf`**, sans fichier annexe.
  - Il supporte plusieurs opérateurs `ethos-u` entrecoupés d'opérateurs CPU (TFLM les exécute déjà dans Renode).
- **Squelette en premier** : le périphérique et le worker sont livrés d'abord, avec un backend **(b) « référence TOSA »** interchangeable. Il donne une démonstration de bout en bout en une tâche et sert ensuite d'**oracle** aux tests de l'exécuteur.

## 2. Comment le firmware pilote le NPU (lu dans les sources)

### 2.1 Chaîne d'appel

`main.cpp` → `ModelRunner::invoke()` (`runtime/model_runner.cpp`, résolveur à un seul opérateur, `AddEthosU()`) → noyau TFLM `tensorflow/lite/micro/kernels/ethos_u/ethosu.cc` → `ethosu_invoke_v3()` (`third_party/ethos-u-core-driver/src/ethosu_driver.c`).

1. Le driver analyse la payload « COP1 » : `OPTIMIZER_CONFIG`, puis `COMMAND_STREAM`.
2. Il exécute `ethosu_dev_run_command_stream()` (`ethosu_device_u55_u65.c` L160-197).
3. Il attend un sémaphore. L'IRQ appelle `ethosu_irq_handler`, puis `ethosu_dev_handle_interrupt` (L208-225).

### 2.2 Constantes de la carte (SDK, `cmake/alif_runner.cmake` L146-150)

| Constante | Valeur |
|---|---|
| `ETHOS_U_BASE_ADDR` | `0x400E1000` |
| `ETHOS_U_IRQN` | `55` |
| `SEC_ENABLED` | `1` |
| `PRIV_ENABLED` | `1` |
| Mode mémoire | `Shared_Sram` |

Ces valeurs concordent avec `board/ensemble_e7.yaml` L200-203 (`npu_hp`/`npu_he`, fenêtre locale, IRQ 55).

`ethosu_address_remap` est l'identité (symbole faible, non surchargé). Les adresses NPU sont donc les adresses CPU globales.

### 2.3 Registres touchés (`ethosu55_interface.h`)

| Off. | Registre | Usage par le driver | Comportement à modéliser |
|---|---|---|---|
| 0x000 | ID | Lu à l'init et comparé à l'`OPTIMIZER_CONFIG` du modèle | Renvoyer **0x10066001** (valeur émise par Vela dans le modèle) |
| 0x004 | STATUS | b0 state, b1 irq_raised, b2 bus_status, b3 reset_status, b4 cmd_parse_error, b5 **cmd_end_reached**, b6 pmu_irq, b7 wd_fault, b8 ecc_fault, b16-31 irq_history | Fin normale : state=0, irq_raised=1, cmd_end_reached=1, aucun défaut. Sinon `handle_interrupt` rend `false`. |
| 0x008 | CMD | b0 transition_to_running (**lance le job**), b1 clear_irq, b2 clock_q, b3 power_q, b16-31 clear_irq_history | b0 : lancer l'exécution. b1 : baisser l'IRQ. b2/b3 : mémoriser. |
| 0x00C | RESET | pending_CPL (b0), pending_CSL (b1) | Recopier dans PROT ; STATUS.reset_status=0 immédiatement |
| 0x010/14 | QBASE (64 bits) | Adresse de la command stream (dans `g_model_data`, MRAM) | Lecture et écriture |
| 0x018 | QREAD | Lu en debug | Renvoyer QSIZE en fin de job |
| 0x01C | QCONFIG | Mémorisé | — |
| 0x020 | QSIZE | Longueur en octets | — |
| 0x024 | PROT | `verify_access_state` : active_CPL/CSL doivent valoir 1/1 | = dernier RESET |
| 0x028 | CONFIG | Comparé à l'`OPTIMIZER_CONFIG` | **0x00003008** pour U55-256 (macs_per_cc=8, shram 48 Ko) ; à générer depuis le yaml pour le HE (128 MAC) |
| 0x03C | REGIONCFG | Mémorisé | — |
| 0x040-4C | AXI_LIMIT0-3 | Écrits après reset | Mémoriser |
| 0x080+8·i | BASEP0-7 (64 bits) | `base_addrs[i]` du noyau TFLM | Base des régions de la command stream |
| 0x180-1A0… | PMCR, PMCNTENSET, PMINTSET, PMCCNTR… | `ethosu_pmu.c` / profiler mlek | PMCCNTR = cycles estimés ; le reste en fichier de registres |

### 2.4 Format de la payload et de la command stream

Payload du tenseur `ethos_u_command_stream` (entrée 0 de l'opérateur custom) :
- un mot FourCC `COP1` (0x31504F43) ;
- `OPTIMIZER_CONFIG` : 1 mot d'action, puis CONFIG, puis ID ;
- `COMMAND_STREAM` : 1 mot d'action dont la longueur fait 24 bits (`reserved<<16 | length`), suivi de la stream ;
- `NOP` éventuels.

Command stream (mots de 32 bits, petit-boutiste) :
- bits 0-9 : opcode ;
- bit 14 : charge utile de 32 bits (commande `cmd1`, sur 2 mots) ;
- bits 16-31 : paramètre.

Les commandes `cmd0` `NPU_SET_*` fixent l'état. Les commandes `cmd1` fixent les adresses et les longueurs (bits 32+ = paramètre). Les commandes `NPU_OP_*` déclenchent une opération avec l'état courant.

Énumérations de référence : `ethosu/vela/ethos_u55_regs/ethos_u55_regs.py` (`cmd0`, `cmd1`, `elementwise_mode`, `pooling_mode`, `activation`, champs `npu_set_*_t`).

### 2.5 Régions et tenseurs

Le noyau TFLM remplit `base_addrs` dans l'ordre des entrées 1… de l'opérateur, puis des sorties.

| BASEP | Tenseur | MobileNetV2 (mesuré) |
|---|---|---|
| 0 | `read_only` : poids encodés et échelles, dans le flatbuffer, donc en **MRAM** | 3 121 168 o |
| 1 | `scratch` : **arena TFLM** | 1 509 584 o ; `g_arena` = **0x08000000** (SRAM1), 2 Mio |
| 2 | `scratch_fast` | Même tenseur que 1 (Shared_Sram) |
| 3 | Entrée `1x224x224x3` int8 | Hors-ligne à arena+**0x62000** |
| 4 | Sortie `1x1x1x1000` int8 | Hors-ligne à arena+**0x500** |

La command stream n'adresse que les **régions 0 et 1**. L'entrée et la sortie sont lues et écrites **dans la région 1, aux décalages du plan mémoire hors-ligne de Vela** (métadonnée `OfflineMemoryAllocation`, respectée par TFLM).

Preuve : la 1re op lit l'IFM région 1 @0x62000 (224x224x3) ; la dernière écrit l'OFM région 1 @0x500 (1x1x1000).

`g_model_data` (section `nn_model`, 0x80037B80) fait **0x2FC490 = 3 130 512 o**, soit exactement la taille de `model_vela.tflite`. Le `.axf` contient donc le modèle Vela tel quel.

## 3. Preuve de faisabilité

Commande :
```
C:\Dev\AIDGE\alif_aidge_sdk\.venv\Scripts\python.exe -I scripts/spike_npu_cms.py \
    examples/mobilenetv2/export_hp/output/model_vela.tflite --tosa examples/mobilenetv2/export_hp/model.tosa
```

Résultats (MobileNetV2, U55-256) :
- **1 opérateur TFLite** `ethos-u`. Payload : CONFIG=0x00003008, ID=0x10066001. Command stream de 2 113 mots (8 452 o).
- **184 commandes `NPU_OP_*`** :

| Commande | Nombre |
|---|---|
| DMA_START + DMA_WAIT | 48 + 48 (poids MRAM → SRAM) |
| CONV | 40 (38 en 1x1 s1, 2 en 3x3 s2) |
| DEPTHWISE 3x3 | 17 (13 s1, 4 s2) |
| KERNEL_WAIT | 16 |
| ELEMENTWISE:ADD | 10 |
| POOL:AVERAGE | 4 (1 en 7x7, 3 en 1x1 utilisés comme copie/rééchelle) |
| STOP | 1 |

- **Formats** : NHCWB16 sur 68 opérations sur 71 (NHWC seulement à l'entrée et à la sortie). int8 partout. Arrondi `NATURAL` (2) partout. Activation `NONE` avec bornes min/max (ReLU6). Pas d'IFM tuilé.
- **Référence hôte** : `model.tosa` = 789 opérateurs TOSA (37 CONV2D, 17 DEPTHWISE_CONV2D, 94 RESCALE, 36 CLAMP, 10 ADD, 1 AVG_POOL2D). `tosa_reference_model` l'exécute sur l'hôte : statut `TOSA_VALID`, **13,7 s** (lancement du sous-processus compris), sortie int8 (1,1,1,1000).
- **Décodage des poids disponible sur l'hôte** : `ethosu.mlw_codec.decode` (dans Vela 5.1 et 5.2).

Renode 1.17 ne contient **aucun modèle Ethos-U**. Recherche faite sur `tools/renode-1.17.0` : `.repl`, scripts, `Infrastructure.dll`, `Renode.dll`.

## 4. Approches évaluées

| Critère | (a) Exécuteur de command stream | (b) Co-simulation, modèle de référence sur l'hôte | (c1) FVP Corstone-300 (modèle Arm) | (c2) Stub « fini » |
|---|---|---|---|---|
| Sorties réelles | Oui | Oui | Oui | Non |
| Bit-exact avec la carte | **Visé par construction** : on suit l'arithmétique encodée par Vela. Risque résiduel sur des cas limites non documentés. | Sémantique TOSA, pas celle de la carte : écarts possibles de ±1 (RESCALE, AvgPool). À mesurer. | Oui (modèle Arm) | — |
| Généralité | Tout `.axf` Vela, plusieurs ops `ethos-u`, repli CPU | Il faut un fichier de référence par command stream (`model.tosa` de l'export aidge). Utilisable seulement si le modèle est 100 % NPU (1 op). | Plateforme différente (carte mémoire Corstone) : le `.axf` E7 ne tourne pas. Utile au mieux comme oracle hors ligne. | — |
| Effort | ~4 tâches, ~2 000 lignes Python | ~1 tâche | Intégration dans Renode impossible (système fermé, deuxième simulateur complet) | Faible |
| Vitesse dans Renode | Calcul synchrone, temps virtuel figé. Estimé à 1-3 s hôte par inférence MobileNetV2 (300 M MAC, im2col + numpy), à mesurer. | ~14 s par inférence (tosa_reference_model) | — | Instantané |
| Dépendances | numpy + `ethos-u-vela` (déjà sous `py -3.14`) | venv AIDGE Python 3.12 (`tosa_tools`) | Licence et binaire Arm | — |
| Timing | Estimation Vela (CSV de l'export) ou modèle de coût par opération | Idem | Approché (FVP non temporisé) | — |

**Choix : (a), avec (b) comme premier backend et oracle**. (c1) est écarté. (c2) ne répond pas au besoin.

Autres pistes écartées :
- **TFLM sur l'hôte avec le `.tflite` int8 avant Vela** : la chaîne aidge ne produit pas ce fichier (ONNX → TOSA → Vela).
- **onnxruntime sur l'ONNX flottant** : il ne donne pas les codes int8 de la carte.

## 5. Architecture cible

```
Renode (IronPython)                          CPython worker (py -3.14)
e7twin/renode/py/e7_ethosu.py                e7twin/npu_exec/worker.py
  registres §2.3, IRQ 55 (NVIC local)          backend "exec" (a) | "tosa" (b)
  CMD.b0 -> lit QBASE/QSIZE, BASEP0-7  --TCP-->  décode COP1/cms, exécute
           lit régions (sysbus.ReadBytes)          renvoie [(adresse, octets)], cycles
  <-- écritures + cycles --
  STATUS.state=1 ; délai virtuel = cycles / f_NPU
  puis écritures mémoire, STATUS(end, irq), IRQ ↑
```

- **Mémoire** : la région 0 (poids en MRAM, 3 Mo) est mise en cache dans le worker, avec le hachage de la command stream pour clé (la MRAM ne change pas pendant l'exécution). La région 1 (arena, 1,5 Mo) est relue à chaque job. Le worker ne renvoie que les plages écrites.
- **Temps** : le calcul est synchrone, dans le gestionnaire d'écriture de CMD, donc déterministe. Les écritures et l'IRQ sont appliquées après le délai virtuel (≈ 13 ms pour MobileNetV2 d'après Vela). Le `npu_ms` affiché par le firmware reflète donc l'estimation Vela.
- **Chemin du HE** : seconde instance (fenêtre locale du M55-HE, CONFIG 128 MAC). La sélection se fait par `visible_to` du yaml.
- **Entrée caméra** : la caméra n'est pas modélisée. Pour une sortie qui a du sens, il faut injecter une image (stub caméra ou écriture de l'entrée par la session). **Dépendance hors agent 08.**

## 6. Plan d'implémentation (tâches d'environ 40 appels)

| # | Tâche | Fichiers | Propriétaire | Critère de fin |
|---|---|---|---|---|
| T1 | Périphérique Ethos-U55 + worker + backend `tosa` | **créer** `e7twin/renode/py/e7_ethosu.py`, `e7twin/npu_exec/{__init__,worker,cop}.py`, `tests/test_npu_periph.py`. **Modifier** `e7twin/board.py` L646-649 (générer le NPU au lieu de l'exclure), `board/ensemble_e7.yaml` (champs `id`, `config`), lancement du worker dans la session Renode. | 08 ; 01 (yaml, board.py) ; 04 (session, repl) | Protocole testé avec une fausse mémoire ; `mobilenetv2.axf` va jusqu'au top-5 dans Renode, si le boot de l'agent 04 le permet |
| T2 | Exécuteur, cœur : décodeur, régions, DMA, poids (`mlw_codec.decode`, flux échelle/biais de 10 o par canal), NHCWB16, CONV, arrondis | **créer** `e7twin/npu_exec/{cms,memory,weights,formats,ops_conv}.py`, `tests/test_npu_exec.py`, `scripts/gen_npu_cases.py` (venv AIDGE : ONNX à un opérateur → TOSA → Vela → fixtures entrée/sortie) | 08 ; 07 (relecture) | Cas CONV 1x1, 3x3 s1/s2 et padding identiques à la référence TOSA |
| T3 | DEPTHWISE, POOL (AVG/MAX/SUM), ELEMENTWISE (ADD/SUB/MUL/MIN/MAX, IFM2 scalaire, broadcast), bornes et activation ; MobileNetV2 complet | `e7twin/npu_exec/ops_*.py`, tests | 08 | MobileNetV2 hôte : écart avec TOSA mesuré sur 8 images (attendu 0 ou ±1, documenté) ; temps hôte mesuré ; backend `exec` par défaut |
| T4 | Temps et PMU : délai issu du CSV Vela ou d'un modèle de coût par op calibré sur Vela ; PMCCNTR ; instance HE (U55-128) ; métrique `npu_busy` vers le dashboard | `e7twin/npu_exec/timing.py`, `e7_ethosu.py`, métriques | 08 ; 05/06 | `npu_ms` du firmware ≈ estimation Vela ±10 % ; onglet NPU alimenté |
| T5 | Couverture du détecteur wildlife : passer d'abord son `.tflite` Vela dans `scripts/spike_npu_cms.py`, puis ajouter les ops manquantes (LUT sigmoïde/tanh, upscale/resize, int16, IFM tuilé BASE1-3, transpose conv, plusieurs ops `ethos-u` + repli CPU) | `ops_*.py`, fixtures | 08 | Détecteur bit-exact avec TOSA, ou écarts documentés |
| T6 | Oracle carte (humain + 08) : lecture seule par J-Link de l'arena après `Invoke()` sur la vraie carte, même image, comparaison avec l'émulation | `e7twin/board_link.py` | 08 (+ humain, sans flash automatique) | Écart carte/émulation mesuré |

`docs/FIDELITE.md` L37 est à mettre à jour (agent 04/00) dès T1.

## 7. Risques

- **Arithmétique matérielle exacte** : saturations, arrondi `NATURAL` dans les accumulations depthwise, AvgPool avec padding, interpolation des LUT int16. La source de vérité est Vela (`scaling.py`, `fp_math.py`, `register_command_stream_generator.py`), complétée par le TRM Ethos-U55 public. Si un écart persiste, seul T6 (la carte) tranche.
- **La référence TOSA n'est pas la carte** : Vela abaisse les RESCALE TOSA ; un écart exécuteur/TOSA n'est pas forcément un bug.
- **API Renode depuis IronPython** :
  - Seul `OnGPIO` (IRQ) est déjà utilisé, dans `e7_mhu.py`.
  - `SystemBus.ReadBytes/WriteBytes`, le module `socket` d'IronPython et la planification différée (`machine.ScheduleAction` ou un timer) sont **à vérifier** en T1.
  - Repli : périphérique C# compilé par Renode (`include @EthosU55.cs`).
- **Performance** : de l'ordre de la seconde par inférence. Une boucle caméra simulée tournera à moins de 1 image/s hôte.
- **Dépendances** : le démarrage de `mobilenetv2.axf` (agent 04, `docs/AIDGE_DIAG.md`) et l'injection d'image caméra.

## 8. Ce qui restera non fidèle

- Durée : estimation Vela, sans contention de bus avec le CPU ou le DMA, ni DVFS.
- PMU : cycles seulement, pas d'événements fins.
- Pas de défauts simulés (bus abort, `wd_fault`, ECC), ni de limites AXI, ni d'état SHRAM interne.
- Écritures mémoire atomiques en fin de job : la carte écrit progressivement, ce qui n'est pas observable par un firmware correct.
- Sécurité et privilège : PROT simplement recopié.
- Bit-exactitude : prouvée seulement contre TOSA tant que T6 n'est pas fait.

## 9. T2 réalisée (cycle 40) — cœur de l'exécuteur, sur l'hôte

Code : `e7twin/npu_exec/{cms,memory,formats,weights,ops_conv,engine}.py`. Fixtures : `scripts/gen_npu_cases.py` (venv AIDGE) → `tests/fixtures/npu/exec/*.npz` (8 cas, 60 ko au total). Test : `tests/test_npu_exec.py` (lit seulement les fixtures ; `numpy` + `ethos-u-vela` requis, extra `npu` de `pyproject.toml`, sauté sinon).

**Résultat : 8 cas CONV bit-exacts avec la référence TOSA, sur 3 entrées chacun (aléatoire pleine échelle, saturation ±127/-128, petites valeurs), 0 octet d'écart.** Cas : 1x1 (16→20 et 3→8 canaux), 3x3 s1 sans remplissage, 3x3 s2, 3x3 avec remplissage, 3x3 s2 avec remplissage asymétrique (SAME), 3x3 sur 40 canaux (parcours depth-first), 3x3 + ReLU. Les cas à ≤ 8 canaux d'entrée utilisent le parcours part-kernel, les autres le depth-first : les deux sont couverts.

Ce qui est établi (source : `register_command_stream_generator.py`, `weight_compressor.py`, `scaling.py` de Vela 5.2, confirmé par les fixtures) :
- Le parcours des poids (part-kernel / depth-first) est écrit par Vela dans `NPU_SET_KERNEL_STRIDE` bit 2 ; dilatation en bits 3-4 ; pas = bit 0 (+ bits 6-8) en x, bit 1 (+ bits 9-11) en y. L'exécuteur n'a donc pas à le deviner.
- L'U55 n'a qu'**un cœur** (`cores=1` dans Vela pour U55-32/64/128/256) : seuls `WEIGHT_*` et `SCALE_*` du cœur 0 servent. Le `.axf` AIDGE réutilise donc le même chemin pour HP (U55-256) et HE (U55-128), seul `macs_per_cc` (CONFIG[3:0]) change les micro-blocs.
- Hauteur/largeur totales de l'IFM : déduites du remplissage (`(oh-1)·s + (k-1)·d + 1 - pad_haut - pad_bas`), comme le matériel qui n'a pas de registre dédié. Le remplissage contribue 0 (valeur = zero-point de l'IFM).
- Arithmétique : accumulation entière exacte (float64 pour le produit matriciel, exact tant que |acc| < 2^53), + biais 40 bits, `(acc·échelle + 2^(décalage-1)) >> décalage` (arrondi NATURAL, égalités vers +∞), + zero-point OFM, saturation `[ACTIVATION_MIN, ACTIVATION_MAX]`. Les produits dépassant int64 basculent sur des entiers Python.

**Décision d'implémentation à connaître** : l'ordre matériel des poids n'est pas ré-implémenté. `weights._permutation` l'obtient en interrogeant `mlw_codec.reorder_encode` de Vela par plans de bits (log2 N sondes, mises en cache par géométrie ; 0,23 s pour 960×160). Avantage : cohérence garantie avec l'encodeur, sans formule à maintenir. Inconvénient : dépendance à `ethos-u-vela` à l'exécution (extra `npu`), au lieu d'une formule fermée en numpy qu'on pourrait écrire plus tard.

**Limites et risques constatés** :
- `mlw_codec.decode` **fait planter le processus** (arrêt natif, sans exception Python) sur un flux invalide : un worker d'exécution (T1) doit tourner dans un sous-processus, et le test ne corrompt donc pas le flux mlw (il corrompt un biais).
- Seul l'arrondi NATURAL (le seul émis par Vela ici) est vérifié. TFL et TRUNCATE sont codés d'après leur définition, testés unitairement pour TRUNCATE et NATURAL seulement ; TFL n'a ni fixture ni test.
- L'ordre des opérations suppose un flux sans course de données : DMA et attentes s'exécutent séquentiellement (`KERNEL_WAIT/DMA_WAIT` sont des no-ops).
- DMA 2D (`DMA0_SIZE0/1`), `IFM_UPSCALE`, LUT/sigmoïde/tanh, éléments 16/32 bits, DEPTHWISE/POOL/ELEMENTWISE lèvent `UnsupportedOp`/`NotImplementedError` explicitement (T3/T5).
- Non vérifié : performance sur MobileNetV2 complet (T3), accumulateur 32 bits qui déborde (le matériel sature/enroule, l'exécuteur ne l'émule pas), blocs sur plusieurs tranches de profondeur de poids, IFM tuilé sur plusieurs tuiles dans un vrai modèle (l'adressage multi-tuile n'est testé que sur l'adresse, pas sur une inférence).
- Les références sont celles de `tosa_reference_model` : un écart futur n'est pas forcément un bug de l'exécuteur (voir §7).

## 10. T3 réalisée — DEPTHWISE, POOL, ELEMENTWISE, MobileNetV2 complet (hôte)

**Code** : `e7twin/npu_exec/ops_depthwise.py`, `ops_pool.py`, `ops_elementwise.py` (ADD/SUB/MUL/MIN/MAX, IFM2 scalaire et broadcast) ; `scripts/run_npu_model.py` (modèle complet vs TOSA) ; `scripts/gen_npu_cases.py` (fixtures à un opérateur via AIDGE → TOSA → Vela U55-256).

**Fixtures** (`tests/fixtures/npu/exec/`, légères) : `dw3x3_{relu,s1,s2}`, `maxpool2x2_s2`, `maxpool3x3_s2_pad`, `avgpool2x2_s2`, `gap7x7`, `add_residual(_relu)`, `mul_channel`, `mul_scalar`, etc. Tous bit-exacts vs TOSA. `pytest tests/test_npu_exec.py -q` : 57 passed, 1 skipped ; avec `E7TWIN_NPU_FULL=1` : 58 passed en 38 s (MobileNetV2 complet).

**MobileNetV2 complet** (`export_hp/output/model_vela.tflite`, 1 déclenchement par image, 184 commandes NPU : 40 CONV, 17 DEPTHWISE, 10 ELEMENTWISE, 4 POOL, 48 DMA) contre `model.tosa`, 8 entrées :
- **Écart : 0 octet différent, max |diff| = 0 sur les 8 entrées** (1000 sorties int8 chacune) ; top-1 identique à TOSA (916, 277, puis 904 pour les entrées aléatoires/saturée).
- **Réserve** : seules 2 des 8 entrées sont des images réelles (`ecureuil-roux.jpg`, `test_wildlife_1mp.jpg`) ; les 6 autres sont aléatoires ou saturée (le script complète ainsi). Le top-1 constant 904 sur le bruit est peu discriminant ; c'est l'égalité octet à octet des 1000 sorties qui prouve la fidélité.
- **Temps hôte** : 5,2 s (1re inférence, dont le sondage des permutations de poids mis en cache), puis ~0,26–0,30 s ; TOSA ~13,3–14,1 s. Aucune inférence ne s'approche de 2 min.

**Non couvert** : SUB sans fixture (AIDGE ne peut pas le quantifier ; couvert par des tests construits à la main) ; TFL ; DMA 2D, IFM_UPSCALE, LUT, éléments 16/32 bits (T5) ; débordement d'accumulateur 32 bits non émulé ; fixtures et modèle complet ne couvrent que l'U55-256 (config HP) ; la référence est TOSA, pas la carte : l'égalité prouve la cohérence avec TOSA, pas avec le silicium. Aucun écart persistant.

### 10-bis. T1 (partie autonome) — worker et périphérique, non branchés

- `e7twin/npu_exec/worker.py` : sous-processus CPython, trames TCP texte (protocole en tête du fichier), cache RO par SHA-1 de la command stream, renvoi des seules plages écrites, erreurs typées (`Unsupported`, `Decode`, `Bus`, `Protocol`, `Internal`, `WorkerCrash` côté client, avec relance). Pas de worker orphelin : il se termine quand stdin du parent se ferme. Cycles = **placeholder** (T4).
- `e7twin/renode/py/e7_ethosu.py` : registres §2.3, job synchrone sur CMD.b0, STATUS/IRQ immédiats. **Jamais exécuté sous Renode** (IronPython non vérifié : `self.IRQ`, `SystemBus.ReadBytes/WriteBytes`, offsets PMU à confirmer).
- Backend `tosa` : **non fait** (reste à faire ; `exec` est le seul backend).
- Tests : `tests/test_npu_periph.py` (10 tests, sous-processus réel, fausse mémoire).

### 10-ter. T1 branchée dans la simulation (cycle 3)

- `e7twin/renode/stubs.py` (`_npu_overlay`) génère un `Python.PythonPeripheral` par M55 exécutable (HP **et** HE, `BusPointRegistration` local au cœur à `0x400E1000`, IRQ 55 vers `nvic_hp`/`nvic_he` par `OnGPIO` comme les MHU) ; `Session._start_npu_worker` (`sim.py`) lance le `WorkerClient` avant la génération des stubs et le ferme dans `close()` ; sans numpy/Vela, le NPU reste non mappé avec un avertissement. `e7.repl` régénéré (inchangé hors commentaires).
- Valeurs : ID `0x10066001`, CONFIG HP `0x3008` (sourcé §2.3), **CONFIG HE `0x1807` déduit, non sourcé** (HE non exercé). Régions : la région 0 (poids) est lue de BASEP0 à la fin de sa mémoire, la région 1 (arena) sur 2 Mio au plus.
- **Validé sous Renode** (`tests/test_npu_periph.py::test_ethosu_peripheral_in_renode_runs_conv_bit_exact`) : IronPython OK, `SystemBus.ReadBytes/WriteBytes` OK, IRQ via `OnGPIO` (STATUS.irq_raised ; la prise en compte par le cœur n'est pas vue), PMCCNTR `0x1A0/0x1A4` (offsets confirmés dans `ethosu55_interface.h`), CONV 1x1 bit-exacte à travers `sysbus`. Le firmware MobileNetV2 passe `ethosu_init` (voir AIDGE_DIAG §2 ter).
- **Non validé** : un job lancé par le vrai firmware (bloqué en amont par l'I2C1 de la caméra), le délai virtuel (job instantané), `PMCCNTR` = placeholder, le HE.

### 10-quater. Justesse du top-5 du firmware sur une vraie image (cycle 7, agent 08)

**Protocole.** `scripts/make_bayer_npy.py` : `ecureuil-roux.jpg` (lecture seule) → recadrage carré, 560×560 (trame ARX3A0 : `RTE_ARX3A0_CAMERA_SENSOR_FRAME_{WIDTH,HEIGHT}` = 560), mosaïque **GRBG** (`BAYER_FORMAT` de `image_processing.c`), `.npy` 2D uint8 (`build/aidge/ecureuil_bayer.npy`, pas de ré-échantillonnage par le CPI). Firmware lancé avec la commande du §2 quinquies + `--camera-image` et `E7TWIN_NPU_DUMP=build/aidge/dump` (option opt-in du worker : `job_first.npz` = régions RW avant le premier job, `job_last.npz` = après le dernier ; commandes, bases, config). `scripts/check_firmware_npu.py` (venv AIDGE) lit l'IFM de la 1re convolution (224×224×3 int8, tel que présenté au NPU) et l'OFM de la dernière opération (1000 int8), et passe l'entrée dans `model.tosa`.

**Résultats** (120 s de simulation, 204 jobs, exit 0).
- **Sorties NPU du dernier job vs TOSA sur l'entrée du 1er job : 0 octet différent sur 1000, écart max 0.** Top-5 identique : 916, 922, 760, 782, 897 (valeurs int8 59, 45, 44, 35, 35). Console du firmware : `75% web site`, `5% menu`, `4% refrigerator`, `1% screen`, `1% washer` = mêmes classes, même ordre.
- Entrée plausible : corrélation 0,98 / 0,996 / 0,99 (R/G/B) avec l'image d'origine recadrée et réduite à 224 (code ≈ pixel/2, quantification du modèle) ; le retournement vertical donne 0,08 (orientation correcte).
- Le top-1 « web site » n'est pas un « écureuil » : le modèle donne aussi 916 sur ce même JPEG par la voie hôte (§10), donc c'est le modèle (photo très claire, moyenne ~200), pas la simulation.
- Le tenseur d'entrée du dernier job n'est lu qu'après le job (l'arena TFLM réutilise la zone) : l'égalité des sorties entre le dernier job et TOSA sur l'entrée du premier prouve que l'entrée est restée la même (image fixe), sans l'avoir relue directement.

**Ce qui diffère de la carte.** (1) `white_balance` neutralisée (`bx lr`) : couleur non corrigée ; (2) trame RAW8 (1 o/pixel) **supposée**, non sourcée ; (3) le CPI écrit la trame d'un coup, sans temps de capture ni ISP ; (4) temps NPU nul en temps virtuel (`npu 0 ms`, fps non représentatifs) ; (5) la référence est TOSA, pas la carte : l'égalité prouve que l'exécuteur et le chemin firmware→NPU→mémoire sont cohérents avec le flux de commandes Vela, pas la fidélité au silicium ; (6) une seule image testée.

## 11. T5 — détecteur wildlife sur l'exécuteur (cycles 15, 19 et 21, agent 08) : **0 octet d'écart avec TOSA sur 4 images (cycle 21)**

**Modèle trouvé.** Aucun `*_vela.tflite` ni `.tflite` de détection dans `AIDGE-MountAIn` (`models/detector/` ne contient qu'un `.gitkeep`) ni dans `alif_aidge_sdk/examples` (seul MobileNetV2). Aucun firmware n'embarque le détecteur : le pipeline wildlife de MountAIn est un export C++ AIDGE pour l'hôte (`cpp/wildlife_pipeline/`), sans Vela. Le seul modèle réel est l'ONNX entraîné `C:\Users\rouet\Downloads\AIDGE Training\detector_v6_trained_640.onnx`, nom attendu par `scripts/detector/export_cpp.py` de MountAIn (MDv6-YOLOv10-c, entrée 1×3×640×640, opset 17 : 80 Conv, 70 Sigmoid + 70 Mul (= SiLU), 18 Concat, 11 Add, 9 Split, 8 Reshape, 3 MaxPool, 2 Resize, 2 Slice, puis DFL : Softmax, Transpose, Div, Sub). Aucun modèle de remplacement n'a été fabriqué.

**Export tenté** (`scripts/export_wildlife.py`, venv AIDGE, sorties sous `build/wildlife/`) : coupe aux deux sorties `graph_cut` de `configs/detector.yaml` (boxes 1×64×8400, scores 1×3×8400), pliage ONNX Runtime BASIC comme MountAIn, calibration sur 11 images (2 `data/samples` + 9 animaux d'`imagenet-sample-images`, letterbox gris 114, 8 retenues), puis `alif_aidge_sdk.export` avec les options de MobileNetV2 (hp, Shared_Sram, MSE). Trois incompatibilités AIDGE ont été contournées dans le script sans toucher au SDK : `load_model` du SDK (NCHW posé avant la propagation : échec sur Concat) remplacé par `load_graph` de MountAIn ; format NCHW non posé (Resize sort en « default ») ; sorties 3-D de la tête étiquetées `ncw` (le Quantizer inséré derrière le premier Reshape l'est, pas les autres). **La PTQ passe** (433 Quantizer, 231 s).

**Blocage.** L'export TOSA→Ethos échoue à la validation : `Sigmoid: Unsupported operation` (et `Cast`/`Mul`/`Const` en float). aidge_quantization laisse les Sigmoid non quantifiées et aidge_tosa ne les abaisse pas en `TABLE` int8. Le même échec se reproduit sur une fixture minimale Conv→Sigmoid (`gen_npu_cases.py --only sigmoid_lut`). Il n'existe donc ni `model_vela.tflite` ni `model.tosa` du détecteur : **pas d'inventaire Vela, pas d'écart, pas de temps d'inférence**.

**Fait côté exécuteur, non vérifié contre TOSA** : LUT int8 (`ops_lut.py`). Un DMA vers la SHRAM interne (`DMA0_DST_REGION` bit 8) charge la table. `ACTIVATION` = 16 + emplacement, table aux 2 derniers Kio d'une SHRAM de CONFIG[15:8] Kio. L'indice est la valeur saturée int8 + 128, puis les bornes d'activation s'appliquent. Le tout est branché dans CONV, DEPTHWISE, POOL et ELEMENTWISE. La sémantique est lue dans Vela (`convert_to_lut8`, `lut.py`, `generate_activation`), sans aucune fixture. Les suites existantes restent vertes.

**Pistes (décision orchestrateur / humain)** : (a) abaisser Sigmoid quantifiée en `TABLE` int8 dans aidge_tosa (autre dépôt) ; (b) passer par onnx2tf → TFLite int8 → Vela (chemin de `tools/u55/profile_yolov10_u55.py`, TensorFlow absent des venvs), avec TFLite comme référence au lieu de TOSA ; (c) la variante `relu_psa` de MountAIn n'est pas le modèle de l'utilisateur (non réentraînée) et demande son accord.

**Cycle 19 : débloqué (option (a)).** La conversion était déjà dans `aidge_tosa` (`C:\Dev\AIDGE\aidge_tosa`, clone propre, commit a147ce5 « quantized export for sigmoid ») : `operators/QuantizedSigmoid.py` fusionne `Quantizer->Sigmoid->Quantizer` en un `TABLE` int8 de 256 entrées. La table vaut `clip(floor(sigmoid(i·s_in)·s_out + 0,5))`, soit l'arrondi au plus proche, ex aequo loin de zéro, du CAST TOSA. Cette passe (`export_utils.pass_quantized_sigmoid_to_table`) ne s'active qu'avec `export(..., ethos_be=True)`. Or `aidge_export_arm_ethos` (branche main) n'exposait pas ce paramètre, et le SDK ne le transmet que s'il existe (`inspect.signature`). **Seule modification hors dépôt** : `C:\Dev\AIDGE\aidge_export_arm_ethos\aidge_export_arm_ethos\export.py`, fonction `export`. Le paramètre `ethos_be: bool = False` est ajouté, puis transmis à `aidge_tosa.export` (+4 lignes, docstring comprise, non commité). Le paquet est réinstallé dans `alif_aidge_sdk\.venv` (`pip install --no-deps .`). `aidge_tosa` n'est pas modifié.

**Fixtures LUT.** `sigmoid_lut` (Conv→Sigmoid→Conv 1×1) et `silu_lut` (Conv→Sigmoid→Mul) sont générées par la chaîne AIDGE et ne sont plus marquées bloquées. Dans `sigmoid_lut`, Vela fusionne la LUT dans la CONV. Dans `silu_lut`, il l'applique à un POOL identité suivi d'un MUL. Dans les deux cas, `ACTIVATION`=16 et la table est chargée par DMA dans la région 0x103. `ops_lut.py` est **bit-exact avec `tosa_reference_model`** sur les 3 entrées de chaque cas, sans correction de l'exécuteur. Dans `sigmoid_lut`, la Conv aval est là parce qu'une Sigmoid en sortie de graphe reçoit du PTQ d'aidge une échelle de sortie d'environ 1,21, ce qui réduit sa sortie int8 à {0, 1} (garde-fou `test_reference_is_not_trivial`). Sur la fixture calibrée MSE, la Sigmoid interne a une échelle de 154, donc la LUT sature au-delà de sigmoid ≈ 0,82. Cet écrêtage vient d'aidge et non de la table.

**Export du détecteur** (`scripts/export_wildlife.py`, PTQ 72 s, export 10 s) : `build/wildlife/export_hp/model.tosa` (2,9 Mo) et `output/model_vela.tflite` (1,78 Mo). Selon Vela, **0 opérateur CPU**, 311 passes, 1,64 Mo de poids encodés en flash, SRAM 3 204 Kio (arena 3 281 120 o, à confronter au budget SRAM via la règle `npu`), 73,5 M cycles NPU et 184 ms estimées. Ce sont des estimations Vela, non mesurées. La command stream (38,6 ko) contient 68 CONV, 12 DEPTHWISE, 69 POOL+LUT avec 69 MUL (SiLU), 551 POOL moyenne (copies Concat/Split/Reshape), 9 ADD, 3 MAXPOOL et 148 DMA, entièrement en int8. Le script se termine ensuite en erreur, **après** l'écriture des binaires. Le contrôle `run_aidge` du SDK (inférence CPU aidge float pour comparer) échoue sur l'impl CPU de `Pad` (float32 → int8). Le binaire n'est pas en cause.

**Reste (tâche suivante)** : `IFM_UPSCALE` (2 Resize ×2 nearest) n'est pas géré par l'exécuteur et sera ignoré en l'état. Il reste aussi à exécuter le modèle complet, à mesurer l'écart avec `tosa_reference_model` sur 4 à 8 images, et à neutraliser ou corriger l'appel `run_aidge` dans `export_wildlife.py`.

**Cycle 21 : modèle complet bit-exact.**
- *`IFM_UPSCALE` NEAREST* : `ops_conv.read_padded_ifm` lit la petite IFM et répète chaque élément 2×2 sur la grille agrandie, sur laquelle s'appliquent noyau et remplissage. `TRANSPOSE` reste refusé. Le POOL l'accepte, CONV/DEPTHWISE/ELEMENTWISE le refusent encore (non rencontré). Une nouvelle fixture `resize_nearest` (Conv → Resize ×2 nearest, asymmetric/floor comme Ultralytics, par la chaîne AIDGE) donne une CONV puis un POOL 1×1 avec upscale=1, bit-exact avec TOSA.
- *Première exécution du modèle complet : faux* (86 % des octets différents, écart max 64). **Localisation** : `flatc` convertit `model.tosa` en JSON. Les 494 tenseurs int8 intermédiaires y sont déclarés comme sorties, puis `tosa_reference_model.exe` est relancé ; l'option `dump_intermediates` n'écrit rien. Chaque OFM de l'exécuteur est ensuite comparé, op par op, au tenseur TOSA de même forme. Tout est exact jusqu'à l'op n° 236, où les canaux 384 à 511 du Concat du SPPF sont faux. **Cause** : le 3ᵉ MAXPOOL 5×5 porte `OFM_SCALE` = 7032873 >> 23 (≈ 0,838). Vela y fusionne le RESCALE qui précède le Concat (`generate_ofm_scaling_for_pooling`), alors que l'exécuteur ignorait l'échelle en mode MAX. **Correction** (`ops_pool.run_pool`) : si `OFM_PRECISION[8]` est levé, le MAX passe par `read_scales`/`finish`, (1, 0) valant l'identité. Ensuite, plus aucune divergence intermédiaire.
- *Résultat* (`scripts/run_npu_model.py --dir build/wildlife/export_hp --npy <4 .npy> --n 4`) : sur `ecureuil-roux` et `test_wildlife_1mp` (les 2 seules images de `data/samples`), plus `red_fox` et `fox_squirrel` d'ImageNet, **0 octet différent sur 562 800** (boîtes 1×64×8400 et scores 1×3×8400) et `TOSA_VALID` dans les 4 cas. Le prétraitement est celui de l'export : letterbox 640, gris 114, puis `quantize_input` du SDK (round(x·127)), en NHWC. **Temps hôte** : 3 à 5 s par inférence pour l'exécuteur, environ 100 s pour `tosa_reference_model`. `run_npu_model.py` gère désormais plusieurs sorties (`load_vela_outputs`, `--npy`). Test activable : `test_wildlife_detector_full_matches_tosa` (`E7TWIN_NPU_FULL=1`, 1 image).
- *Export* : `export_wildlife.py` enchaîne lui-même load → quantize → `export_ethos(ethos_be=True)` et n'appelle plus `export_model`. Il évite ainsi `run_aidge`, la comparaison CPU d'aidge, qui échoue sur `Pad` float32→int8. Conséquence : `model_io.json` n'est plus écrit. Le SDK n'a pas été modifié.
- *Budget SRAM* : un rapport est produit à partir du résumé Vela (`build/wildlife/detector_v6.npu.json`). `py -3.14 -m e7twin.cli check build/examples/hello_hp.elf --npu-report …` donne **`npu` PASS** : arena 3 281 120 o ≤ 4 194 304 o, soit SRAM0, la plus grande SRAM visible du HP (78 %). Ce budget suppose l'arena seule et contiguë en SRAM0. Les autres données du firmware, le tampon caméra et le partage avec le HE ou l'A32 n'y sont pas comptés.
- *Limites* : la référence est TOSA sur l'hôte. La bit-exactitude ne prouve pas la fidélité au silicium, rien n'a tourné sur la carte. Les **184 ms sont une estimation de Vela** (73,5 M cycles à 400 MHz, débits MRAM supposés). Dans Renode, le temps NPU vaut **0 en temps virtuel**. 4 images seulement, dont 2 hors `data/samples`. La fusion MAX + échelle n'est couverte que par le modèle complet, pas par une fixture isolée. La Sigmoid en sortie de graphe (échelle ≈ 1,2 donnée par le PTQ d'aidge) n'est pas présente dans le graphe coupé. Le firmware du détecteur n'existe pas : rien n'a tourné dans Renode.
