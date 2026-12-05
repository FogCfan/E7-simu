# Build the `alif_aidge_sdk` SDK and simulate it in E7 Twin

This guide goes from zero to an ImageNet top-5 displayed in the simulator's UART console. Example: `mobilenetv2`.

What has been **verified** (Windows 11, PowerShell/Git Bash, December 2026): the build (§3), linking the `.axf` in E7 Twin, the automatic preset and the accelerated simulation up to the top-5 (§4 to §6). What has **not** been verified: installing the venv and the AIDGE packages from scratch (§2 bis), exporting a new model (§9), macOS/Linux, and anything on the real board.

`<dossier_sdk>` = the folder where you clone the SDK. Example: `C:\Dev\AIDGE\alif_aidge_sdk`.

## 1. Prerequisites

| Tool | Version seen | Role |
|---|---|---|
| Git | recent | clone and submodules (~500 MB) |
| Python | 3.12 (the SDK README asks for 3.11 or 3.12) | SDK venv, export tools |
| CMake | 3.21 minimum (3.28.3 seen, installed in the venv) | configuration |
| Ninja | installed in the venv | build generator |
| Arm GNU Toolchain `arm-none-eabi` | the README mentions 13.x; **15.3.1** used here | compiler; `arm-none-eabi-gcc` must be in the `PATH` |
| E7 Twin | this repository, with `py -3.14` | simulation |
| Renode | 1.17 (see the E7 Twin README) | emulation |

Alif's SETOOLS (proprietary) is only used to flash the board (§8). You do not need it to simulate.

## 2. Get the SDK

```powershell
git clone --recurse-submodules https://gitlab.eclipse.org/olivierpds/alif_aidge_sdk.git <dossier_sdk>
cd <dossier_sdk>
```

If you cloned without `--recurse-submodules`:

```powershell
git submodule update --init
```

The SDK comes with the model already generated in `examples/mobilenetv2/generated/` (`model_data.cc`, `model_io.hpp`): to **rebuild** `mobilenetv2`, you do not have to redo the model export.

### 2 bis. Python environment (not redone for this guide)

The build seen uses CMake and Ninja from the `.venv` venv. Commands from the SDK README (`aidge-*` 0.10.x versions):

```powershell
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
pip install "aidge-core>=0.10.1,<0.11" "aidge-backend-cpu>=0.10.1,<0.11" "aidge-onnx>=0.10.1,<0.11" "aidge-quantization>=0.10.1,<0.11" onnx onnxruntime pillow numpy cmake ninja
pip install -e .
```

`cmake` and `ninja` are not in this README list: the existing `.venv` contains them (they come from PyPI). You also need `aidge_tosa` and `aidge_export_arm_ethos` (see §9). To only build, `cmake`, `ninja` and the ARM compiler are enough.

## 3. Build `mobilenetv2`

Verified: full configuration + build in **66 s** (8 parallel jobs), in a fresh folder.

```powershell
cd <dossier_sdk>
$env:PATH = "<dossier_sdk>\.venv\Scripts;$env:PATH"      # cmake and ninja from the venv
arm-none-eabi-gcc --version                                # must answer

cmake -S . -B build-hp -G Ninja -DALIF_SUBSYSTEM=HP -DALIF_CAMERA_MODULE=ARX3A0 -DTARGET_BOARD=AppKit-e7 -DALIF_EXAMPLE=mobilenetv2
cmake --build build-hp -j8
```

- `ALIF_SUBSYSTEM=HP`: M55-HP core with the Ethos-U55-256. `HE` for the M55-HE.
- `ALIF_CAMERA_MODULE=ARX3A0`: the AppKit's sensor. The SDK README gives `MT9M114` in its example; that is another module.
- `TARGET_BOARD=AppKit-e7`: AE722F80F55D5. The build refuses a model exported for the other subsystem.
- Other options: `LCD_ROTATE_180`, `LCD_MIRROR`, `CAMERA_FLIP_VERTICAL`, `ACTIVATION_BUF_SZ`.

Results:

- **`.axf`** (to give to the simulator): `build-hp\examples\mobilenetv2\mobilenetv2.axf` (≈ 9.6 MB).
- **`.mram.bin`** (to flash): `build-hp\mobilenetv2.mram.bin`.

Size seen: text 3.3 MB, data 9 KB, bss 4.2 MB. The "LOAD segment with RWX permissions" warning is normal.

**Pitfall: no space in the build folder path.** The SDK passes `-Map=<folder>/mobilenetv2.map` to the link step without quotes. With `-B "C:\Dev\E7 Twin\build\x"` the link fails (`cannot find Twin/build/...mobilenetv2.map`). The workaround seen: a junction without spaces (`New-Item -ItemType Junction -Path C:\Dev\e7tj -Target "C:\Dev\E7 Twin"`, then `-B C:/Dev/e7tj/build/x`). The simplest: keep `build-hp` inside the SDK, or use a path without spaces.

Do not modify the SDK files to simulate. The simulator only reads the `.axf`.

## 4. Give it to the simulator

Start E7 Twin: double-click `E7Twin.cmd`, or

```powershell
py -3.14 -m e7twin.cli serve
```

Then http://127.0.0.1:8000 (`--port 8765` for another port).

**Import tab**:

- **Drag and drop** the `.axf`: the file is copied into E7 Twin. After a rebuild you have to drop it again.
- **"Link a file from my project" (recommended)**: paste `<dossier_sdk>\build-hp\examples\mobilenetv2\mobilenetv2.axf` (or the `build-hp` folder, the most recent `.axf` is then used). Nothing is copied. Rebuilding is enough: then click **"Simulate now"**.

Command-line equivalent, verified (server on port 8765):

```powershell
curl.exe -X POST http://localhost:8765/api/links -H "content-type: application/json" -d '{\"path\":\"<dossier_sdk>\\build-hp\\examples\\mobilenetv2\\mobilenetv2.axf\",\"name\":\"mobilenetv2\"}'
```

### Automatic preset

If the ELF contains the symbols `white_balance` and `uart_send` (the case of this firmware), E7 Twin proposes the settings below by itself. Verified: `GET /api/programs/<nom>/preset` returns `source: "auto"`.

```json
{"se_mock": true, "uart_tx_bypass": "uart_send", "console_uart": "uart2",
 "stub_fn": "white_balance", "camera_image": "photo"}
```

(`camera_image: "photo"` only if `build/uploads/camera/photo.npy` exists.)

### `e7twin.json` (settings shared through git)

At the root of the firmware repository (or next to the `.axf`): E7 Twin looks for it in the ELF's folder and then its parents, up to the folder containing `.git`. The button "Save these settings in the project (e7twin.json)" writes it for you.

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

`camera_image` is relative to the json file. See also [`GUIDE_PROGRAMME.en.md`](GUIDE_PROGRAMME.en.md).

## 5. What each workaround is for

They are needed because a part of the SoC is not emulated by Renode. **Each one moves the simulation away from the board.** Details: [`FIDELITE.md`](FIDELITE.md) (French only).

| Option | Why | Fidelity gap |
|---|---|---|
| `uart_tx_bypass=uart_send` | The firmware sends the console output through **DMA** (UART2). The DMA-330 is not modelled: without this setting the text never comes out. The `uart_send` function is replaced by a direct write. | The real UART throughput and the DMA are not simulated. The text is the same, not the timing. |
| `console_uart=uart2` | This firmware writes to UART2, whereas the dashboard assumes UART4. | None on the content: only which UART is displayed. |
| `se_mock` | The firmware requests services from the **Secure Enclave** (clocks, power). It is not emulated: without an answer, the firmware waits forever. The mock returns the request as the response. | The services do nothing. Clocks and power profiles are not applied. |
| `stub_fn=white_balance` | The white balance uses MVE `VCVT` (FP16) instructions that **Renode 1.17 does not handle**. The function becomes a `bx lr`. | **The image seen by the NPU is not the one on the board** (white balance skipped). The simulated top-5 does not predict the board's top-5. |

Without `stub_fn=white_balance`, the simulation stays around 2 s of virtual time (seen during the test: 240 s of waiting, 0 NPU jobs).

## 6. The camera

The simulated CPI provides a **fixed image**: a `.npy` (2D GRBG Bayer frame, uint8, 560×560 for the ARX3A0) or a `.png` / `.jpg` image that the interface converts. In the interface: Advanced options (workarounds) → Camera source:

- **Fixed image**: import a `.png` / `.jpg` (or a `.npy`).
- **PC screen** / **PC webcam**: a live image, sent continuously to the simulator.

Through the API (verified for `camera_image`): put the name of a file from `build/uploads/camera/` (without `.npy`) in `camera_image` of `POST /api/sim/load`. The RAW8 format (1 byte/pixel) is an unsourced assumption.

## 7. Read the result

Verified: the firmware prints a top-5 in a loop on **UART2** (≈ 10 s of virtual time after the start, a few minutes of real time in real-time mode):

```
   60%  web site
    9%  refrigerator
    7%  menu
    3%  cash machine
    1%  packet
frame 928: 45.2 fps, capture wait 6 ms, preprocess 1 ms, npu 0 ms, draw 12 ms
```

- **UART console**: Simulation tab. API: `GET /api/uart`.
- **Speed up**: "Accelerated" button (`POST /api/sim/speed {"accelerated": true}`). It only speeds up waits (`WFI`), not computation. The "fps" and "npu 0 ms" in the text are in **virtual time**: meaningless for the board.
- **Display tab**: the image the firmware draws on the LCD.
- **Recap**: when paused, "Generate recap". It contains the load, the memory, the UART and the NPU jobs (one job = one inference; NPU duration is not reliable, see `GUIDE_PROGRAMME.en.md` §7).

To stop everything: the reset button (or `POST /api/sim/reset`), then `Ctrl+C` in the server window. Check that no `renode.exe` remains: `Get-Process renode`.

## 8. Check before the board, then flash yourself

```powershell
py -3.14 -m e7twin.cli check <dossier_sdk>\build-hp\examples\mobilenetv2\mobilenetv2.axf --core m55_hp
```

Result seen on this firmware: `arch` PASS, `boot` PASS, but **`placement` FAIL** (segment at `0x80008000`, outside the ATOC slot `hp_app_mram` `[0x80200000, 0x80400000)`) and **`usage` FAIL** (MRAM overflow). Both failures come from the SDK's memory layout. They do not prevent simulation. This firmware is flashed with the SDK's tool, not with `e7twin package`: the placement is not the one the checker expects. I have not verified which of the two is right on the board.

Flash the real board (never automatic, you run the command yourself):

```bash
tools/flash_mram.sh --cpu HP build-hp/mobilenetv2.mram.bin
```

This is the SDK's script (bash, SETOOLS configured with `tools-config`, SE UART at 55000 baud, see the SDK README). For a firmware whose placement passes the checker, `py -3.14 -m e7twin.cli package <axf>` **prints** the SETOOLS command without running it.

## 9. Use your own model

Chain: ONNX → int8 TOSA → Vela → firmware. SDK commands (not replayed for this guide):

```bash
cd examples/mobilenetv2
python -m model.fetch_model
python -m model.prepare_onnx
python -m model.export --target hp --calib-dir <images> --verify
alif-aidge-export --onnx model.onnx --calib-dir calib_npy/ --out export_hp --target hp --verify
alif-aidge-gen-model --export-dir export_hp --out generated
cd ../.. && cmake --build build-hp -j8
```

You also need `aidge_tosa` and `aidge_export_arm_ethos` (not on PyPI; clones and `pip install`: SDK README, step 2).

**Unpublished local modification**: for models with a sigmoid (the wildlife detector), E7 Twin added to `aidge_export_arm_ethos/export.py` a parameter `ethos_be: bool = False` passed on to `aidge_tosa.export`. It is not in the public repository: without it, these models cannot be exported. Details: [`SPIKE_NPU.md`](SPIKE_NPU.md) ("Cycle 19"). A complete export example: `scripts/export_wildlife.py` (AIDGE venv, outputs under `build/wildlife/`).

Estimate the NPU time without a board: `py -3.14 -m e7twin.cli npu <model.tflite>` (Vela estimate, not a measurement).

## 10. Common problems

- **Startup frozen for 10 to 20 s**: normal at boot, the cause of the plateau is not identified (`SPIKE_RENODE.md`). Wait.
- **Stuck at ~2 s of virtual time, no top-5 line**: `stub_fn=white_balance` is missing. Reload with the preset.
- **No text in the console**: check `uart_tx_bypass=uart_send` and `console_uart=uart2`.
- **Loading the link fails with ".bin sans adresse de chargement"** (".bin without a load address"): load the `.axf` (or go through the interface), not the `.link.json` nor the `.mram.bin`.
- **The link is "not found"**: the path has changed, or the build has not been done.
- **Link error `cannot find ...mobilenetv2.map`**: space in the build path (§3).
- **`check` FAIL**: see §8, it does not block simulation.
- **`e7twin` not found**: use `py -3.14 -m e7twin.cli ...`.
- **`renode.exe` remains after a brutal stop**: `Stop-Process -Name renode`.
