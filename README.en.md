[Français](README.md) | English | [中文](README.zh.md)

# E7 Twin

Digital twin of the **Alif Ensemble E7 AI/ML AppKit** board (AK-E7-AIML, SoC AE722F80F55D5): simulator + monitoring, so you can develop without monopolizing the team's single board.

## What the tool does

| Command | Role |
|---|---|
| `e7twin build` | Builds for the real target (CMSIS-Toolbox + Alif Ensemble pack, GCC, Cortex-M55 flags) |
| `e7twin check` | Compatibility gate: ELF architecture, memory placement per core, usage ratio, worst-case stack, ATOC consistency → pass/warn/fail report |
| `e7twin run` | Runs the real `.elf` binaries on an emulated E7 (Renode: M55-HP + M55-HE, Alif memory, UART, MHU) |
| `e7twin serve` | Local web dashboard (http://localhost:8000): load per core, RAM per region, UART consoles, MHU timeline, NPU |
| `e7twin package` | Produces `.bin` + ATOC JSON ready for SETOOLS (flashing stays manual) |
| `e7twin npu` | Vela estimate on the two Ethos-U55 (cycles, SRAM, operators outside the NPU) |
| `e7twin doctor` | Diagnosis of the installed tools (toolchain, CMSIS-Toolbox, Alif pack, Renode) |

## Installation (developer machine)

```
py -3.14 -m pip install -e ".[dev]"
py -3.14 -m pytest
e7twin --help
```

On Windows, `python` points to the MSYS2 Python (`C:\msys64\ucrt64\bin`), which has **no pip**:
use the `py -3.14` launcher for everything (`py -3.14 -m pip …`, `py -3.14 -m pytest`).
`pip` installs `e7twin.exe` in the `Scripts` folder of the official Python
(`%LOCALAPPDATA%\Python\pythoncore-3.14-64\Scripts`), which is not in the PATH by default:
add it to the PATH to type `e7twin`, or run `py -3.14 -m e7twin.cli <command>`.

## Full workflow

```
e7twin doctor                                   # 1. tools found? (gcc, cbuild, packs, Renode)
e7twin build <projet.csolution.yml> --core m55_hp   # 2. builds for the real target
e7twin check build/<projet>/hello_hp.elf --core m55_hp   # 3. gate: PASS/WARN/FAIL (exit code 1 on FAIL)
e7twin run --hp hp.elf --he he.elf --headless --expect "PONG 100"   # 4. runs the real ELFs in Renode
e7twin serve --hp hp.elf --he he.elf            # 5. dashboard http://127.0.0.1:8000 (--fake: without Renode)
e7twin package hp.elf --core m55_hp [--with he.elf]   # 6. .bin + ATOC JSON + SETOOLS command displayed
e7twin npu model.tflite                         # (extra) Vela estimate U55-256 / U55-128
```

- Exit codes can be used in CI: 0 success, 1 functional failure (check FAIL, expected text missing),
  2 environment error or feature not delivered yet.
- `check --su-dir <folder>` provides the `.su` files (`-fstack-usage`) for the stack rule; without them, the rule is
  `SKIP` (and says so).
- `package` **never** flashes: it prints the SETOOLS commands (`app-gen-toc`, `app-write-mram`) that
  a human runs on the PC connected to the board. The package is refused (and its files deleted) if `check` returns FAIL.
- `serve` without `--fake` starts with no image loaded; the page (or the `/api/sim/load` API) loads an ELF and drives the Renode simulation (`SimSource`). `--fake` is a demonstration without Renode.

## Graphical interface (no terminal)

For colleagues who do not use a terminal:

1. One-time installation: `py -3.14 -m pip install -e ".[dev]"`, then the tools via `scripts/install_tools.ps1` (see [`docs/BUILD.md`](docs/BUILD.md) (in French)).
2. Double-click `E7Twin.cmd` at the root: it runs `py -3.14 -m e7twin.cli serve` and opens http://127.0.0.1:8000 as soon as the port is listening.
3. The page has four tabs:
   - **Examples**: ELFs from `build/examples`, including `load_loop_hp` and `load_loop_he`, which animate the core load gauges (see [`examples/README.md`](examples/README.md) (in French));
   - **Import**: upload an ELF, or a `main.c` built on the server for HP or HE;
   - **Check**: runs `e7twin check` and gives a link to the HTML report;
   - **Simulation**: loading into Renode, start, pause, reset, live metrics.
4. A FR/EN switch is available in the page.
5. Live camera (Advanced options): still image (`.npy`, `.jpg`, `.png`), PC screen or PC webcam, to test without a camera.
6. Speed: `mobilenetv2` runs at about 0.1 simulated second per real second. "Accelerated" only skips waits (`WFI`). The state is polled at 2 Hz.
7. NPU cache: decoded permutations and weights are cached in `%TEMP%\e7twin_npu_cache`. `E7TWIN_NPU_CACHE=off` disables it.
8. Simulating your own firmware (built in your own repository, `e7twin.json`): see [`docs/GUIDE_PROGRAMME.en.md`](docs/GUIDE_PROGRAMME.en.md).
9. Building the `alif_aidge_sdk` SDK and simulating it (`mobilenetv2` example): see [`docs/GUIDE_AIDGE.en.md`](docs/GUIDE_AIDGE.en.md).

Everything runs in Renode emulation: nothing is verified on the real board.

## Running the mobilenetv2 firmware (AIDGE SDK) from the interface

Emulation demo, with workarounds (see the warning at the end of the section).

1. Copy `C:\Dev\AIDGE\alif_aidge_sdk\build-hp\examples\mobilenetv2\mobilenetv2.axf` to `build/uploads/mobilenetv2.elf`. The program then appears in "My programs".
2. Run `E7Twin.cmd`, then open the **Simulation** tab.
3. In "Advanced options": tick **Secure Enclave echo**, **Direct UART TX** and **Neutralize white_balance**; enter `uart2` as the console.
4. Pick the `photo` camera image (`build/uploads/camera/photo.npy`), from the list or by import (`.npy`).
5. Load mobilenetv2 on m55_hp, then start.

Camera image: `scripts/make_bayer_npy.py` applies a horizontal mirror before GRBG mosaicing (`--no-mirror` to disable it); with "Rotate 180°" (Display tab, ticked by default), the orientation matches the board (verified by the user with mobilenetv2). `.npy` files generated before this change are displayed mirrored: regenerate them. Script owned by agent 08.

What to expect:
- "starting…" for about 20 s, then a load close to 100% (~400 MIPS);
- `Camera configured` in the console, then the top-5 after one to two minutes.

Warning: these options are workarounds. NPU time is 0 in simulated time, and nothing is verified on the board. See [`docs/FIDELITE.en.md`](docs/FIDELITE.en.md).

Contracts between modules: [`docs/INTERFACES.md`](docs/INTERFACES.md) (in French) · roadmap: [`docs/ROADMAP.md`](docs/ROADMAP.md) (in French).

## Simulation recap

1. Start a simulation from the interface, then **pause** it.
2. Click "Generate a recap". A notification gives the folder path.
3. Open the "Recap" tab: the simulation is replayed, without being restarted.
4. Play/pause, speed from ×0.5 to ×10, time bar to jump to a given instant.
5. Curves, stack, UART, events, screen and NPU jobs can be browsed.
6. The summary sorts the findings: "Blocking", "Improvable", "Unused". Also read the "Emulation limits" box.

The folder `recaps/<programme>_<AAAAMMJJ-HHMMSS>/` (repository root) contains `recap.json`, `summary.json`, the logs
`samples.jsonl`, `uart.jsonl`, `events.jsonl`, `npu.jsonl` (if jobs ran) and `frames/`. The `recaps/` folder is ignored by git.
Details: [`docs/INTERFACES.md`](docs/INTERFACES.md) (in French), "Récap" section.

## macOS (not verified on a Mac)

Port in progress; no Mac has been used to test it yet. What follows comes from the audit in [`docs/MACOS.md`](docs/MACOS.md) (in French).

- Installation: `python3 -m pip install -e ".[dev]"` instead of `py -3.14`.
- Launcher: `E7Twin.command` at the root, counterpart of `E7Twin.cmd`. Once, in Terminal: `chmod +x E7Twin.command`.
- It runs `python3 -m e7twin.cli serve` and opens http://127.0.0.1:8000 as soon as the port is listening.
- The tool installation script (`scripts/install_tools.sh`) does not exist yet; it is coming soon. Renode on macOS remains to be validated (see `E7TWIN_RENODE` in the audit).
- Details, open points and what remains to be tested on a Mac: [`docs/MACOS.md`](docs/MACOS.md) (in French).

## The modeled board

- 2× Cortex-A32 @ 800 MHz (represented, not executed in v1)
- Cortex-M55 **HP** @ 400 MHz — ITCM 256 KB, DTCM 1 MB
- Cortex-M55 **HE** @ 160 MHz — ITCM 256 KB, DTCM 256 KB
- 2× Ethos-U55 (256 and 128 MAC/cycle) — estimated via Vela
- SRAM0 4 MB, SRAM1 2.5 MB, MRAM 5.5 MB, OSPI XIP

Details and sources: [`docs/E7_FAITS.md`](docs/E7_FAITS.md) (in French).

## Limits (read this)

A simulator does not replace the board. E7 Twin guarantees that the binary is **built for the right target**, **fits in memory**, **boots**, and that its **logic works** in emulation. Timing is not cycle-accurate and some peripherals (camera, MIPI, display, real clocks) are not modeled: final validation is done on the board.

## Prerequisites

- Python 3.12+
- Arm GNU Toolchain 14.x (`arm-none-eabi-gcc`)
- CMSIS-Toolbox 2.12 + pack `AlifSemiconductor::Ensemble@2.2.1`
- Renode 1.17.0 (Windows portable; .NET 8.0.10 embedded, nothing to install)
- SETOOLS (Alif account) only on the PC that flashes the board

## Organization

Full plan: [`docs/PLAN.md`](docs/PLAN.md) (in French). The work is split into agents (one per domain), described in [`docs/agents/`](docs/agents/) (in French).
