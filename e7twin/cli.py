"""Point d'entrée CLI d'E7 Twin (typer).

La CLI ne contient aucune logique métier : chaque commande importe son module
**paresseusement** (board, check, sim, server, package, npu, toolchain) et lui
délègue le travail. Ainsi `e7twin --help` fonctionne même si un module manque
ou est cassé pendant le développement en parallèle des agents.

Codes de sortie (voir docs/INTERFACES.md § CLI) :
  0  succès
  1  échec métier (check FAIL, texte attendu absent, outil requis manquant…)
  2  non implémenté / module absent (et erreurs d'usage, côté typer/click)
"""

from __future__ import annotations

import sys

import importlib
import inspect
from enum import Enum
from pathlib import Path
from types import ModuleType
from typing import Annotated, Optional

import typer

from e7twin import __version__, i18n

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_NOT_IMPLEMENTED = 2

def _argv_lang() -> Optional[str]:
    """Langue demandée sur la ligne de commande, lue AVANT typer : les `help=` sont évalués à l'import."""
    a = sys.argv[1:]
    for i, x in enumerate(a):
        if x == "--lang" and i + 1 < len(a):
            return a[i + 1]
        if x.startswith("--lang="):
            return x.split("=", 1)[1]
    return None


i18n.set_lang(_argv_lang())  # sinon E7TWIN_LANG, sinon langue du système, sinon en


def H(code: str) -> str:
    return i18n.tr(code)


app = typer.Typer(
    name="e7twin",
    help=H("cli.h.app"),
    no_args_is_help=True,
    add_completion=False,
)


class CoreId(str, Enum):
    """Cœurs exécutables ciblés par les commandes (les A32 sont inertes en v1)."""

    m55_hp = "m55_hp"
    m55_he = "m55_he"


class NpuTarget(str, Enum):
    u55_256 = "u55_256"
    u55_128 = "u55_128"
    both = "both"


# --------------------------------------------------------------------------- utilitaires


def _err(msg: str) -> None:
    typer.echo(msg, err=True)


H_ = i18n.tr


def _import_module(name: str) -> tuple[ModuleType | None, str]:
    """Importe `e7twin.<name>` sans jamais faire planter la CLI.

    Renvoie (module, "") ou (None, raison lisible).
    """
    full = f"e7twin.{name}"
    try:
        return importlib.import_module(full), ""
    except ModuleNotFoundError as exc:
        if exc.name == full:
            return None, H_("cli.module_absent", module=full)
        return None, H_("cli.module_dep", module=full, dep=exc.name)
    except Exception as exc:  # module présent mais cassé : on le dit, sans trace
        return None, H_("cli.module_broken", module=full, error=f"{type(exc).__name__}: {exc}")


def _accepted_kwargs(command: str, fn, kwargs: dict) -> dict:
    """Ne garde que les mots-clés acceptés par `fn` (introspection).

    Permet de préparer des options (ex. `serve --hp`) avant que le module les gère : un paramètre
    inconnu valant None est ignoré sans bruit ; une valeur réelle ignorée est signalée sur stderr.
    """
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return kwargs
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return kwargs
    kept = {}
    for k, v in kwargs.items():
        if k in params:
            kept[k] = v
        elif v is not None and v is not False:
            _err(H_("cli.option_ignored", command=command, option=k.replace("_", "-")))
    return kept


def _delegate(command: str, module: str, *args, **kwargs) -> None:
    """Appelle `e7twin.<module>.main(*args, **kwargs)` et sort avec son code de retour.

    Si le module ou sa fonction `main` n'existe pas encore : message propre, code 2.
    """
    mod, why = _import_module(module)
    main_fn = getattr(mod, "main", None) if mod is not None else None
    if main_fn is None:
        state = why if mod is None else H_("cli.main_absent", module=module)
        _err(H_("cli.not_implemented", command=command, state=state))
        raise typer.Exit(EXIT_NOT_IMPLEMENTED)
    kwargs = _accepted_kwargs(command, main_fn, kwargs)
    code = main_fn(*args, **kwargs)
    raise typer.Exit(int(code or 0))


def _lang_callback(value: Optional[str]) -> Optional[str]:
    """`--lang fr|en|zh` (sinon E7TWIN_LANG, sinon langue du système, sinon en) ; UTF-8 forcé (console Windows)."""
    if value is not None and i18n.norm_lang(value) is None:
        raise typer.BadParameter("fr|en|zh")
    i18n.set_lang(value)
    i18n.force_utf8()
    return value


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"e7twin {__version__}")
        raise typer.Exit()


@app.callback(help=H("cli.h.app"))
def main(
    version: Annotated[
        Optional[bool],
        typer.Option("--version", callback=_version_callback, is_eager=True, help=H("cli.h.version")),
    ] = None,
    lang: Annotated[
        Optional[str], typer.Option("--lang", callback=_lang_callback, is_eager=True, help=H("cli.h.lang"))
    ] = None,
) -> None:
    """E7 Twin : compiler, vérifier, simuler et monitorer pour l'Alif Ensemble E7 AppKit."""


# --------------------------------------------------------------------------- commandes


@app.command(help=H("cli.cmd.build"))
def build(
    project: Annotated[Path, typer.Argument(help=H("cli.h.project"))],
    core: Annotated[CoreId, typer.Option("--core", help=H("cli.h.core"))] = CoreId.m55_hp,
    build_type: Annotated[str, typer.Option("--build-type", help=H("cli.h.build_type"))] = "debug",
    out_dir: Annotated[str, typer.Option("--out-dir", help=H("cli.h.out_dir"))] = "build",
) -> None:
    """Compile pour la vraie cible (cbuild/CMake, flags Cortex-M55 imposés)."""
    _delegate("build", "build", str(project), core.value, build_type, out_dir)


@app.command(help=H("cli.cmd.check"))
def check(
    target: Annotated[Path, typer.Argument(help=H("cli.h.check_target"))],
    core: Annotated[CoreId, typer.Option("--core", help=H("cli.h.check_core"))] = CoreId.m55_hp,
    atoc: Annotated[
        Optional[Path], typer.Option("--atoc", help=H("cli.h.atoc"))
    ] = None,
    su_dir: Annotated[
        Optional[Path], typer.Option("--su-dir", help=H("cli.h.su_dir"))
    ] = None,
    npu_report: Annotated[
        Optional[Path], typer.Option("--npu-report", help=H("cli.h.npu_report"))
    ] = None,
    slot_profile: Annotated[
        Optional[str], typer.Option("--slot-profile", help=H("cli.h.slot_profile"))
    ] = None,
) -> None:
    """Barrière de compatibilité : verdict PASS/WARN/FAIL (code 1 si FAIL, 2 si erreur)."""
    _delegate("check", "check", str(target), core.value, str(atoc) if atoc else None,
              su_dir=str(su_dir) if su_dir else None,
              npu_report=str(npu_report) if npu_report else None,
              slot_profile=slot_profile)


@app.command(help=H("cli.cmd.run"))
def run(
    elfs: Annotated[
        Optional[list[Path]], typer.Argument(help=H("cli.h.run_elfs"))
    ] = None,
    hp: Annotated[Optional[Path], typer.Option("--hp", help=H("cli.h.hp"))] = None,
    he: Annotated[Optional[Path], typer.Option("--he", help=H("cli.h.he"))] = None,
    headless: Annotated[bool, typer.Option("--headless", help=H("cli.h.headless"))] = False,
    expect: Annotated[
        Optional[str], typer.Option("--expect", help=H("cli.h.expect"))
    ] = None,
    atoc: Annotated[
        Optional[Path], typer.Option("--atoc", help=H("cli.h.run_atoc"))
    ] = None,
    timeout: Annotated[float, typer.Option("--timeout", help=H("cli.h.timeout"))] = 30.0,
    uart_tx_bypass: Annotated[
        Optional[str], typer.Option("--uart-tx-bypass", help=H("cli.h.uart_tx_bypass"))
    ] = None,
    console_uart: Annotated[
        Optional[str], typer.Option("--console-uart", help=H("cli.h.console_uart"))
    ] = None,
    se_mock: Annotated[
        bool, typer.Option("--se-mock", help=H("cli.h.se_mock"))
    ] = False,
    camera_image: Annotated[
        Optional[Path], typer.Option("--camera-image", help=H("cli.h.camera_image"))
    ] = None,
    stub_fn: Annotated[
        Optional[str], typer.Option("--stub-fn", help=H("cli.h.stub_fn"))
    ] = None,
) -> None:
    """Exécute les vrais binaires sur une E7 émulée (Renode)."""
    _delegate(
        "run", "sim",
        [str(p) for p in (elfs or [])],
        str(hp) if hp else None,
        str(he) if he else None,
        str(atoc) if atoc else None,
        headless,
        expect,
        timeout,
        uart_tx_bypass=uart_tx_bypass,
        console_uart=console_uart,
        se_mock=se_mock,
        camera_image=str(camera_image) if camera_image else None,
        stub_fn=stub_fn,
    )


@app.command(help=H("cli.cmd.serve"))
def serve(
    port: Annotated[int, typer.Option("--port", help=H("cli.h.port"))] = 8000,
    host: Annotated[str, typer.Option("--host", help=H("cli.h.host"))] = "127.0.0.1",
    fake: Annotated[bool, typer.Option("--fake", help=H("cli.h.fake"))] = False,
    hp: Annotated[Optional[Path], typer.Option("--hp", help=H("cli.h.serve_hp"))] = None,
    he: Annotated[Optional[Path], typer.Option("--he", help=H("cli.h.serve_he"))] = None,
    uart_tx_bypass: Annotated[
        Optional[str], typer.Option("--uart-tx-bypass", help=H("cli.h.like_run_bypass"))
    ] = None,
    console_uart: Annotated[
        Optional[str], typer.Option("--console-uart", help=H("cli.h.like_run_uart"))
    ] = None,
    se_mock: Annotated[bool, typer.Option("--se-mock", help=H("cli.h.like_run_se"))] = False,
    camera_image: Annotated[
        Optional[Path], typer.Option("--camera-image", help=H("cli.h.like_run_cam"))
    ] = None,
    stub_fn: Annotated[
        Optional[str], typer.Option("--stub-fn", help=H("cli.h.like_run_stub"))
    ] = None,
) -> None:
    """Dashboard web local + API REST/WebSocket (les options de session servent de défaut aux chargements)."""
    _delegate("serve", "server", host=host, port=port, fake=fake,
              hp=str(hp) if hp else None, he=str(he) if he else None,
              uart_tx_bypass=uart_tx_bypass, console_uart=console_uart, se_mock=se_mock,
              camera_image=str(camera_image) if camera_image else None, stub_fn=stub_fn)


@app.command(help=H("cli.cmd.package"))
def package(
    elf: Annotated[Path, typer.Argument(help=H("cli.h.pkg_elf"))],
    core: Annotated[CoreId, typer.Option("--core", help=H("cli.h.core"))] = CoreId.m55_hp,
    out_dir: Annotated[str, typer.Option("--out-dir", help=H("cli.h.out_dir"))] = "build/package",
    with_: Annotated[
        Optional[list[Path]],
        typer.Option("--with", help=H("cli.h.pkg_with")),
    ] = None,
) -> None:
    """Produit .bin + JSON ATOC et AFFICHE la commande SETOOLS (jamais de flash)."""
    _delegate("package", "package", str(elf), core.value, out_dir,
              [str(p) for p in with_] if with_ else None)


@app.command(help=H("cli.cmd.npu"))
def npu(
    model: Annotated[Path, typer.Argument(help=H("cli.h.npu_model"))],
    target: Annotated[NpuTarget, typer.Option("--npu", help=H("cli.h.npu_target"))] = NpuTarget.both,
    out_dir: Annotated[str, typer.Option("--out-dir", help=H("cli.h.npu_out"))] = "reports",
) -> None:
    """Estimation Vela sur les Ethos-U55 (256 et 128 MAC)."""
    _delegate("npu", "npu", str(model), None if target is NpuTarget.both else target.value, out_dir)


@app.command(help=H("cli.cmd.doctor"))
def doctor() -> None:
    """Diagnostic des outils (toolchain, CMSIS-Toolbox, pack Alif, Renode)."""
    toolchain, why = _import_module("toolchain")
    if toolchain is None:
        _err(H_("cli.doctor_unavailable", why=why))
        raise typer.Exit(EXIT_NOT_IMPLEMENTED)
    if not hasattr(toolchain, "doctor"):
        _err(H_("cli.doctor_no_fn"))
        raise typer.Exit(EXIT_NOT_IMPLEMENTED)

    tools = list(toolchain.doctor())
    typer.echo(format_doctor_table(tools, i18n.get_lang()))
    missing = [t for t in tools if t.get("required", True) and not t.get("found")]
    if missing:
        _err(H_("cli.doctor_missing", tools=", ".join(str(t.get("name")) for t in missing)))
        raise typer.Exit(EXIT_FAIL)


def format_doctor_table(tools: list[dict], lang: str = "fr") -> str:
    """Tableau texte (ASCII) des résultats de toolchain.doctor()."""
    headers = [i18n.t(c, lang) for c in ("cli.doctor_h_tool", "cli.doctor_h_state", "cli.doctor_h_version", "cli.doctor_h_path")]
    rows = []
    for t in tools:
        found = bool(t.get("found"))
        state = "OK" if found else i18n.t("cli.doctor_missing_state" if t.get("required", True) else "cli.doctor_optional", lang)
        detail = t.get("path") if found else t.get("hint")
        rows.append([str(t.get("name", "?")), state, str(t.get("version") or "-"), str(detail or "-")])
    widths = [max(len(r[i]) for r in [headers, *rows]) for i in range(len(headers))]

    def line(cells: list[str]) -> str:
        return "  ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()

    out = [line(headers), line(["-" * w for w in widths])]
    out += [line(r) for r in rows]
    return "\n".join(out)


if __name__ == "__main__":  # pragma: no cover
    app()
