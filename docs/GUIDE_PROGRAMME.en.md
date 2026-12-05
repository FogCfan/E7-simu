# Simulate your own firmware

This guide explains how to simulate a firmware compiled in **your** repository with E7 Twin. Setup: see the [README](../README.md) (installation, `E7Twin.cmd`). AIDGE firmware (`mobilenetv2`) step by step, from compilation to the top-5: [`GUIDE_AIDGE.en.md`](GUIDE_AIDGE.en.md).

## 1. Principle

The simulator runs the compiled file (`.axf`, `.elf` or `.out`), the same one you would flash on the board. It does not need your source code. The firmware repository and the E7 Twin repository stay separate: you copy nothing into E7 Twin, you point it at your build.

## 2. Launch

- Double-click `E7Twin.cmd`, or in a terminal: `py -3.14 -m e7twin.cli serve`.
- Open http://127.0.0.1:8000.

## 3. Import (**Import** tab, 3 steps)

- **(a) Direct upload**: drag and drop an `.axf` / `.elf`, or a simple `main.c` (compiled by the simulator).
- **(b) Recommended: "Link a file from my project"**: paste the path of the `.axf` or of the build folder. For each simulation, the simulator picks up the latest compiled version. For a new version: recompile, then click **"Simulate now"**.
- **(c) Step 2, settings**: those from `e7twin.json` if it exists; otherwise the automatic settings if an AIDGE camera firmware is detected (symbols `white_balance` and `uart_send`); otherwise the defaults.
- **(d)** Click **"Simulate now"**.

## 4. Share the settings through git

The button **"Save these settings in the project (e7twin.json)"** writes the file at the root of the firmware repository. Commit it with the firmware. Example for an AIDGE camera firmware:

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

- `uart_tx_bypass` and `stub_fn` are firmware **function names** (strings), or `""` to disable.
- `camera_image` is **relative to the `e7twin.json` file**. When saving, the image is copied into `e7twin_camera/` next to the json, so that the repository is self-contained.

## 5. Camera

Advanced options (workarounds) → camera source:

- **Fixed image**: a `.npy`, `.jpg`, `.png`… imported directly.
- **PC screen** or **PC webcam**: live, to test without a board or a camera.

## 6. Pitfalls

- You can only link a **compiled ARM ELF**, not a source folder without a build.
- "**File not found**": the path has changed, or the compilation has not been run.
- **"Accelerated"** only speeds up waits (`WFI`), not computation.
- The **advanced options are workarounds**: they move the simulation away from the board. See [`docs/FIDELITE.md`](FIDELITE.md) (French only).
- **Nothing is flashed automatically**: the board stays a manual action.

## 7. Understand your program with the recap

Pause the simulation, then click "Generate recap". The **Recap** tab then replays the simulation without rerunning it: you can play it, pause it, change the speed and jump to a precise instant. The load curves, the stack, the UART, the events, the screen and the NPU jobs share the same time axis. The summary sorts its findings into three levels: "Blocking" (fix before going on), "Improvable" and "Unused". They are leads, based on simple thresholds. The "Emulation limits" box reminds you of what the recap does not tell you: NPU durations are not measured, and nothing is verified on the board. Details of the rules: [`docs/FIDELITE.md`](FIDELITE.md) (French only).
