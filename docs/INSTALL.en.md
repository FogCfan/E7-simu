[Français](INSTALL.md) | English | [中文](INSTALL.zh.md)

# E7 Twin installation guide

Verification status: **Windows 11 = used daily. macOS and Linux = never tested** (see `docs/MACOS.md`).
Python **3.12 or later** is required (not 3.9, not 3.10).

## What you need depending on the use

| Use | Tools needed |
|---|---|
| Dashboard with fake data | Python 3.12+ only (`serve --fake`) |
| Build the examples / `check` | + GCC Arm 14.3, CMSIS-Toolbox, Alif/CMSIS packs |
| Simulate (Renode) | + Renode 1.17.0 |

## Windows 11

```powershell
py -3.14 -m pip install -e ".[dev]"          # ou py -3.12
powershell -ExecutionPolicy Bypass -File scripts\install_tools.ps1 -AcceptPackLicenses
py -3.14 examples\build_all.py
E7Twin.cmd                                   # double-clic possible
```

Without `-AcceptPackLicenses`, the script extracts the pack licenses and then stops: read them, then run again with the option.
`e7twin.exe` is not in the PATH: use `py -3.14 -m e7twin.cli ...`.

## macOS (Apple Silicon recommended)

```bash
brew install python@3.12                      # si python3.12 absent
python3.12 -m venv .venv && source .venv/bin/activate
python -m pip install -e ".[dev]"             # guillemets obligatoires sous zsh
bash scripts/install_tools.sh --accept-pack-licenses
python examples/build_all.py
chmod +x E7Twin.command && ./E7Twin.command
```

**Renode** (no Homebrew cask): release 1.17.0, arm64 `.dmg` only (no Intel package).
```bash
curl -L -o renode.dmg https://github.com/renode/renode/releases/download/v1.17.0/renode-1.17.0.osx-arm64-portable.dmg
hdiutil attach renode.dmg && ls /Volumes/*enode*     # copier le contenu où vous voulez
xattr -dr com.apple.quarantine <dossier_copié>
export E7TWIN_RENODE=<chemin du binaire renode>
```
Intel Mac: no native Renode 1.17.0; building and `check` remain possible, simulation does not.
Not verified: the macOS URL/SHA in `install_tools.sh`, the wiring of `E7TWIN_RENODE` in `sim.py`.

## Linux (x86_64)

```bash
python3.12 -m venv .venv && source .venv/bin/activate
python -m pip install -e ".[dev]"
bash scripts/install_tools.sh --accept-pack-licenses
python examples/build_all.py
python -m e7twin.cli serve
```
Renode: `renode-1.17.0.linux-portable.tar.gz` (or `.deb`) from https://github.com/renode/renode/releases/tag/v1.17.0, then `E7TWIN_RENODE=<binary>` if it is not in the PATH. Linux arm64: a `linux-arm64-portable` archive exists, not handled by the script.

## Troubleshooting

| Message | Cause / fix |
|---|---|
| `zsh: no matches found: .[dev]` | Put `".[dev]"` in quotes |
| Python 3.9 requested / version error | `python3` points to an old version (conda `(base)`?): use `python3.12 -m venv` |
| `externally-managed-environment` | Use a venv (above) |
| "missing tool" for Alif/CMSIS packs | `install_tools` stopped before the packs: run again with `--accept-pack-licenses` |
| "missing tool" for Renode | Install Renode 1.17.0 and/or set `E7TWIN_RENODE`; not needed to build |
| Tools somewhere other than `tools/` | `E7TWIN_TOOLS_DIR=<folder>` |

The tool never flashes the board: `e7twin package` prints the SETOOLS command, to be run by hand.
