# Simuler son propre firmware

Guide pour simuler un firmware compilé dans **votre** dépôt, avec E7 Twin. Mise en place : voir le [README](../README.md) (installation, `E7Twin.cmd`). Firmware AIDGE (`mobilenetv2`) pas à pas, de la compilation au top-5 : [`GUIDE_AIDGE.md`](GUIDE_AIDGE.md).

## 1. Principe

Le simulateur exécute le fichier compilé (`.axf`, `.elf` ou `.out`), le même que celui qu'on flasherait sur la carte. Il n'a pas besoin de votre code source. Le dépôt du firmware et celui d'E7 Twin restent séparés : vous ne copiez rien dans E7 Twin, vous le pointez vers votre build.

## 2. Lancer

- Double-clic sur `E7Twin.cmd`, ou dans un terminal : `py -3.14 -m e7twin.cli serve`.
- Ouvrir http://127.0.0.1:8000.

## 3. Importer (onglet **Importer**, 3 étapes)

- **(a) Envoi direct** : glisser-déposer un `.axf` / `.elf`, ou un `main.c` simple (compilé par le simulateur).
- **(b) Recommandé : « Lier un fichier de mon projet »** : coller le chemin du `.axf` ou du dossier de build. À chaque simulation, le simulateur reprend la dernière version compilée. Pour une nouvelle version : recompiler, puis cliquer **« Simuler maintenant »**.
- **(c) Étape 2, réglages** : ceux de `e7twin.json` s'il existe ; sinon les réglages automatiques si un firmware caméra AIDGE est détecté (symboles `white_balance` et `uart_send`) ; sinon les défauts.
- **(d)** Cliquer **« Simuler maintenant »**.

## 4. Partager les réglages par git

Le bouton **« Enregistrer ces réglages dans le projet (e7twin.json) »** écrit le fichier à la racine du dépôt du firmware. Committez-le avec le firmware. Exemple pour un firmware caméra AIDGE :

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

- `uart_tx_bypass` et `stub_fn` sont des **noms de fonctions** du firmware (chaînes), ou `""` pour désactiver.
- `camera_image` est **relatif au fichier `e7twin.json`**. Lors de l'enregistrement, l'image est copiée dans `e7twin_camera/` à côté du json, pour que le dépôt soit autonome.

## 5. Caméra

Options avancées → source d'image :

- **Image fixe** : un `.npy`, `.jpg`, `.png`… importé directement.
- **Écran du PC** ou **Webcam du PC** : en direct, pour tester sans carte ni caméra.

## 6. Pièges

- On ne peut lier qu'un **ELF ARM compilé**, pas un dossier de sources sans build.
- « **Fichier introuvable** » : le chemin a changé, ou la compilation n'a pas été lancée.
- **« Accéléré »** n'accélère que les attentes (`WFI`), pas le calcul.
- Les **options avancées sont des contournements** : elles éloignent la simulation de la carte. Voir [`docs/FIDELITE.md`](FIDELITE.md).
- **Rien n'est flashé automatiquement** : la carte reste une action manuelle.

## 7. Comprendre son programme avec le récap

Mettre la simulation en pause, puis cliquer sur « Générer un récap ». L'onglet **Récap** rejoue ensuite la simulation sans la relancer : on peut la lire, la mettre en pause, changer la vitesse et sauter à un instant précis. Les courbes de charge, la pile, l'UART, les événements, l'écran et les jobs NPU sont sur le même axe de temps. Le bilan classe les constats en trois niveaux : « Bloquant » (à corriger avant de continuer), « Améliorable » et « Non utilisé ». Ce sont des pistes, fondées sur des seuils simples. L'encart « Limites de l'émulation » rappelle ce que le récap ne dit pas : les durées NPU ne sont pas mesurées, et rien n'est vérifié sur la carte. Détail des règles : [`docs/FIDELITE.md`](FIDELITE.md).
