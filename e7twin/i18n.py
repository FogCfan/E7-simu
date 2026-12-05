"""Catalogues de messages FR/EN/中文 des textes produits par le serveur (erreurs HTTP, constats et limites du récap,
événements) et de la CLI (lot B). Source unique : `GET /api/i18n` les exporte vers l'interface.

Gabarits `str.format` : les mêmes `{param}` dans les 3 langues (vérifié par tests/test_i18n.py). Le français est la
langue de référence : c'est lui qui alimente `message` / `detail` pour la compatibilité."""
from __future__ import annotations

import locale
import os
import sys

LANGS = ("fr", "en", "zh")
DEFAULT_LANG = "en"  # repli de la CLI quand rien n'est détectable

# code -> (fr, en, zh)
_C: dict[str, tuple[str, str, str]] = {
    # ------------------------------------------------------------------ erreurs HTTP
    "generic.detail": ("{msg}", "{msg}", "{msg}"),
    "http.error": ("erreur HTTP {status}", "HTTP error {status}", "HTTP 错误 {status}"),
    "path.refused": ("chemin refusé (hors de {base}/) : {path!r}", "path refused (outside {base}/): {path!r}",
                     "路径被拒绝（不在 {base}/ 内）：{path!r}"),
    "path.absolute_expected": ("chemin absolu attendu", "absolute path expected", "需要绝对路径"),
    "path.not_found": ("chemin introuvable : {path!r}", "path not found: {path!r}", "找不到路径：{path!r}"),
    "core.undeducible_name": ("cœur non déductible du nom {name!r} (attendu : *_hp / *_he)",
                              "cannot infer the core from name {name!r} (expected: *_hp / *_he)",
                              "无法从名称 {name!r} 推断内核（应以 *_hp / *_he 结尾）"),
    "core.undeducible_image": ("cœur non déductible pour {image!r}", "cannot infer the core for {image!r}",
                               "无法推断 {image!r} 所属的内核"),
    "core.invalid": ("cœur invalide : {core!r}", "invalid core: {core!r}", "无效的内核：{core!r}"),
    "core.invalid_hp_he": ("cœur invalide : {core!r} (m55_hp|m55_he)", "invalid core: {core!r} (m55_hp|m55_he)",
                           "无效的内核：{core!r}（m55_hp|m55_he）"),
    "core.unknown": ("cœur inconnu : {core!r}", "unknown core: {core!r}", "未知内核：{core!r}"),
    "image.invalid_name": ("nom d'image invalide", "invalid image name", "镜像名称无效"),
    "image.linked_missing": ("programme lié introuvable sur le disque : {name!r}",
                             "linked program not found on disk: {name!r}", "磁盘上找不到已关联的程序：{name!r}"),
    "image.folder_unknown": ("dossier inconnu : {folder!r} (connus : {known})",
                             "unknown folder: {folder!r} (known: {known})", "未知文件夹：{folder!r}（已知：{known}）"),
    "image.unknown": ("image inconnue : {image!r} (connues : {known})", "unknown image: {image!r} (known: {known})",
                      "未知镜像：{image!r}（已知：{known}）"),
    "image.unknown_short": ("image inconnue", "unknown image", "未知镜像"),
    "npu.report_unknown": ("rapport NPU inconnu : {stem!r}", "unknown NPU report: {stem!r}",
                           "未知的 NPU 报告：{stem!r}"),
    "npu.report_unreadable": ("rapport illisible : {error}", "unreadable report: {error}", "无法读取报告：{error}"),
    "npu.report_not_found": ("rapport NPU introuvable : {report!r}", "NPU report not found: {report!r}",
                             "找不到 NPU 报告：{report!r}"),
    "guide.unknown": ("guide inconnu ou absent : {id}", "guide unknown or missing: {id}", "指南不存在或缺失：{id}"),
    "program.invalid_name": ("nom de programme invalide : {name!r}", "invalid program name: {name!r}",
                             "程序名称无效：{name!r}"),
    "program.name_taken": ("le nom {name!r} est déjà pris", "the name {name!r} is already taken",
                           "名称 {name!r} 已被占用"),
    "program.unknown": ("programme inconnu : {name!r}", "unknown program: {name!r}", "未知程序：{name!r}"),
    "program.not_linked": ("{name!r} n'est pas un programme lié", "{name!r} is not a linked program",
                           "{name!r} 不是已关联的程序"),
    "program.loaded": ("{stem!r} est chargé dans la simulation", "{stem!r} is loaded in the simulation",
                       "{stem!r} 已加载到仿真中"),
    "program.building": ("{stem!r} est en cours de compilation", "{stem!r} is being built", "{stem!r} 正在编译"),
    "import.no_elf_dir": ("aucun fichier ELF (.elf/.axf/.out) trouvé", "no ELF file (.elf/.axf/.out) found",
                          "未找到 ELF 文件（.elf/.axf/.out）"),
    "import.no_elf_file": ("fichier .elf/.axf/.out au format ELF attendu",
                           "an ELF-format .elf/.axf/.out file is expected", "需要 ELF 格式的 .elf/.axf/.out 文件"),
    "link.missing": ("fichier lié introuvable : {name!r}", "linked file not found: {name!r}",
                     "找不到已关联的文件：{name!r}"),
    "source.none": ("pas de source pour {name!r}", "no source for {name!r}", "{name!r} 没有源码"),
    "source.too_big": ("source trop gros (max {max_kb} Ko)", "source too large (max {max_kb} KB)",
                       "源码过大（最大 {max_kb} KB）"),
    "source.not_utf8": ("le corps doit être du texte UTF-8", "the body must be UTF-8 text", "请求体必须为 UTF-8 文本"),
    "source.empty": ("corps vide : envoyer le texte de main.c", "empty body: send the text of main.c",
                     "请求体为空：请发送 main.c 的文本"),
    "compile.running": ("une compilation de {stem!r} est déjà en cours", "a build of {stem!r} is already running",
                        "{stem!r} 的编译已在进行中"),
    "upload.too_large": ("fichier trop gros (max {max_mb} Mo)", "file too large (max {max_mb} MB)",
                         "文件过大（最大 {max_mb} MB）"),
    "camera.invalid": ("camera_image invalide : {value!r}", "invalid camera_image: {value!r}",
                       "camera_image 无效：{value!r}"),
    "camera.npy_expected": ("fichier .npy attendu (en-tête NUMPY absent)", ".npy file expected (NUMPY header missing)",
                            "需要 .npy 文件（缺少 NUMPY 头）"),
    "camera.refused": ("image caméra refusée : {error}", "camera image rejected: {error}", "相机图像被拒绝：{error}"),
    "camera.size_invalid": ("w/h invalides : pairs, entre 2 et {max}", "invalid w/h: even values between 2 and {max}",
                            "w/h 无效：须为 2 到 {max} 之间的偶数"),
    "camera.body_size": ("corps de {n} octets, attendu {expected} (w*h*3 RGB)",
                         "body of {n} bytes, expected {expected} (w*h*3 RGB)",
                         "请求体为 {n} 字节，应为 {expected}（w*h*3 RGB）"),
    "camera.image_not_found": ("image caméra introuvable : {name!r}", "camera image not found: {name!r}",
                               "找不到相机图像：{name!r}"),
    "example.unknown": ("exemple inconnu : {name!r}", "unknown example: {name!r}", "未知示例：{name!r}"),
    "example.projects_missing": ("projet(s) absent(s) de build_all.PROJECTS : {missing}",
                                 "project(s) missing from build_all.PROJECTS: {missing}",
                                 "build_all.PROJECTS 中缺少项目：{missing}"),
    "example.build_running": ("une compilation de l'exemple {name!r} est déjà en cours",
                              "a build of example {name!r} is already running", "示例 {name!r} 的编译已在进行中"),
    "test.unknown": ("test inconnu : {name!r}", "unknown test: {name!r}", "未知测试：{name!r}"),
    "test.not_built": ("test {name!r} non compilé (POST /api/examples/{name}/build)",
                       "test {name!r} not built (POST /api/examples/{name}/build)",
                       "测试 {name!r} 尚未编译（POST /api/examples/{name}/build）"),
    "test.running": ("une exécution de {name!r} est déjà en cours", "a run of {name!r} is already in progress",
                     "{name!r} 的运行已在进行中"),
    "test.run_failed": ("exécution échouée : {error}", "run failed: {error}", "运行失败：{error}"),
    "elf.not_found": ("ELF introuvable : {elf!r}", "ELF not found: {elf!r}", "找不到 ELF：{elf!r}"),
    "report.unknown": ("rapport inconnu : {name!r}", "unknown report: {name!r}", "未知报告：{name!r}"),
    "sim.not_loaded": ("aucune simulation chargée", "no simulation loaded", "尚未加载仿真"),
    "sim.action_unknown": ("action inconnue : {action!r} (start|pause|reset)",
                           "unknown action: {action!r} (start|pause|reset)", "未知操作：{action!r}（start|pause|reset）"),
    "screen.inactive": ("écran inactif", "display inactive", "显示屏未启用"),
    "recap.not_paused": ("la simulation doit être en pause (état : {state})",
                         "the simulation must be paused (state: {state})", "仿真必须处于暂停状态（当前状态：{state}）"),
    "recap.unknown": ("récap inconnu : {id!r}", "unknown recap: {id!r}", "未知回顾：{id!r}"),
    "guide.title.programme": ("Importer et simuler un programme", "Import and simulate a program",
                              "导入并仿真程序"),
    "guide.title.aidge": ("Exemple : compiler le SDK AIDGE (mobilenetv2)",
                          "Example: building the AIDGE SDK (mobilenetv2)", "示例：编译 AIDGE SDK（mobilenetv2）"),
    "shutdown.local_only": ("arrêt réservé au poste local", "shutdown is restricted to the local machine",
                            "仅限本机执行关闭操作"),
    # ------------------------------------------------------------------ constats du récap
    "recap.core.no_image": ("aucune image chargée sur ce cœur", "no image loaded on this core", "该内核未加载镜像"),
    "recap.core.idle": ("image chargée mais charge max {max} % (< {thr} %) : le cœur n'a pratiquement rien exécuté",
                        "image loaded but peak load {max} % (< {thr} %): the core barely executed anything",
                        "已加载镜像，但峰值负载仅 {max} %（< {thr} %）：该内核几乎没有执行任何代码"),
    "recap.core.saturated": ("charge > {thr} % pendant {share} % du temps (CPI = 1 : la charge réelle est au moins "
                             "aussi haute) : pas de marge, envisager WFI, un autre cœur ou le NPU",
                             "load > {thr} % for {share} % of the time (CPI = 1: real load is at least as high): no "
                             "headroom, consider WFI, another core or the NPU",
                             "负载 > {thr} % 的时间占 {share} %（CPI = 1：实际负载不低于此值）：没有余量，"
                             "可考虑使用 WFI、其他内核或 NPU"),
    "recap.stack.block": ("pile à {pct} % de l'espace libre de {region} (> {thr} %) : risque de débordement",
                          "stack at {pct} % of the free space in {region} (> {thr} %): overflow risk",
                          "栈已占用 {region} 可用空间的 {pct} %（> {thr} %）：存在溢出风险"),
    "recap.stack.warn": ("pile à {pct} % de l'espace libre de {region} (> {thr} %)",
                         "stack at {pct} % of the free space in {region} (> {thr} %)",
                         "栈已占用 {region} 可用空间的 {pct} %（> {thr} %）"),
    "recap.mem.block": ("{region} utilisée à {pct} % (>= {thr} %)", "{region} used at {pct} % (>= {thr} %)",
                        "{region} 使用率 {pct} %（>= {thr} %）"),
    "recap.mem.warn": ("{region} utilisée à {pct} % (>= {thr} %)", "{region} used at {pct} % (>= {thr} %)",
                       "{region} 使用率 {pct} %（>= {thr} %）"),
    "recap.mem.unused": ("{n} région(s) jamais utilisée(s) : {regions} (visibles d'un cœur chargé, ni données "
                         "statiques ni pile)",
                         "{n} region(s) never used: {regions} (visible from a loaded core, no static data or stack)",
                         "{n} 个区域从未使用：{regions}（已加载内核可见，但既无静态数据也无栈）"),
    "recap.fault": ("{detail}", "{detail}", "{detail}"),
    "recap.unmapped": ("{n} accès à une adresse non mappée (premier : {first})",
                       "{n} access(es) to an unmapped address (first: {first})",
                       "{n} 次访问未映射地址（首次：{first}）"),
    "recap.npu.none": ("aucun job NPU sur ce cœur", "no NPU job on this core", "该内核上没有 NPU 任务"),
    # ------------------------------------------------------------------ limites de fidélité (fidelite)
    "fidelity.mode": ("émulation Renode : rien de ce récap n'est mesuré sur la carte réelle",
                      "Renode emulation: nothing in this recap was measured on the real board",
                      "Renode 仿真：本回顾中的任何数据均未在真实开发板上测量"),
    "fidelity.charge": ("load_pct = instructions / (fréquence × fenêtre virtuelle), CPI supposé = 1 : "
                        "approximation basse",
                        "load_pct = instructions / (frequency × virtual window), CPI assumed = 1: a lower-bound "
                        "estimate",
                        "load_pct = 指令数 /（频率 × 虚拟时间窗口），假定 CPI = 1：属于偏低的近似值"),
    "fidelity.npu": ("le temps NPU est nul en temps virtuel (le worker calcule hors horloge simulée) : t_end - t_start "
                     "des jobs (duree_virtuelle_fidele=false) n'est PAS la durée sur carte ; real_ms = temps du "
                     "worker hôte ; les cycles du worker sont un placeholder (2000/op)",
                     "NPU time is zero in virtual time (the worker computes outside the simulated clock): job "
                     "t_end - t_start (duree_virtuelle_fidele=false) is NOT the on-board duration; real_ms = host "
                     "worker time; worker cycles are a placeholder (2000/op)",
                     "NPU 在虚拟时间中耗时为零（worker 在仿真时钟之外计算）：任务的 t_end - t_start"
                     "（duree_virtuelle_fidele=false）并非板上的实际耗时；real_ms 为主机 worker 的耗时；"
                     "worker 周期数只是占位值（2000/op）"),
    "fidelity.mpu": ("MPU du SDK contournée (mpu_prime) : les fautes MPU réelles ne sont pas vues",
                     "SDK MPU bypassed (mpu_prime): real MPU faults are not seen",
                     "已绕过 SDK 的 MPU 配置（mpu_prime）：真实的 MPU 故障不会被观察到"),
    "fidelity.pile": ("watermark par peinture 0xDEADBEEF, relevé périodiquement : un pic bref entre deux relevés peut "
                      "manquer",
                      "watermark by 0xDEADBEEF painting, sampled periodically: a brief peak between two samples may "
                      "be missed",
                      "通过 0xDEADBEEF 填充法获取栈水位并定期采样：两次采样之间的短暂峰值可能被漏掉"),
    # ------------------------------------------------------------------ événements
    "event.mhu": ("{kind} {link} ch{channel} {src} -> {dst} val={value}",
                  "{kind} {link} ch{channel} {src} -> {dst} val={value}",
                  "{kind} {link} ch{channel} {src} -> {dst} val={value}"),
    "event.mhu_fake": ("{detail}", "{detail}", "{detail}"),
    "event.fault": ("faute : {detail}", "fault: {detail}", "故障：{detail}"),
    "event.unmapped": ("accès à une adresse non mappée : {detail}", "access to an unmapped address: {detail}",
                       "访问了未映射地址：{detail}"),
}

from .i18n_msgs import M as _M  # noqa: E402  (catalogues CLI / build / package / npu / sim / check)

_C.update(_M)
CATALOG: dict[str, dict[str, str]] = {lg: {k: v[i] for k, v in _C.items()} for i, lg in enumerate(LANGS)}


def t(code: str, lang: str = "fr", /, **params) -> str:
    """Texte du `code` dans `lang`, repli `fr` puis le code brut. Un paramètre manquant laisse le gabarit tel quel."""
    tpl = CATALOG.get(lang, {}).get(code) or CATALOG["fr"].get(code)
    if tpl is None:
        return code
    try:
        return tpl.format(**params)
    except (KeyError, IndexError, ValueError):
        return tpl


def norm_lang(value: str | None) -> str | None:
    """'zh_CN.UTF-8' / 'en-US' / 'French_France' -> 'zh' / 'en' / 'fr' ; None si non reconnu."""
    if not value:
        return None
    v = value.strip().lower().replace("_", "-")
    if v.startswith(("zh", "chinese")):
        return "zh"
    if v.startswith(("en", "english")):
        return "en"
    if v.startswith(("fr", "french")):
        return "fr"
    return None


def detect_lang(cli_opt: str | None = None) -> str:
    """`--lang`, puis `E7TWIN_LANG`, puis la langue du système, sinon `en`."""
    for cand in (cli_opt, os.environ.get("E7TWIN_LANG")):
        lg = norm_lang(cand)
        if lg:
            return lg
    try:
        sysl = locale.getlocale()[0]
    except Exception:  # noqa: BLE001
        sysl = None
    return norm_lang(sysl) or norm_lang(os.environ.get("LANG")) or DEFAULT_LANG


_CURRENT: list[str] = []  # langue courante du processus (posée par la CLI ; repli : détection)


def set_lang(lang: str | None) -> str:
    _CURRENT[:] = [norm_lang(lang) or detect_lang(None)]
    return _CURRENT[0]


def get_lang() -> str:
    if not _CURRENT:
        _CURRENT.append(detect_lang(None))
    return _CURRENT[0]


def tr(code: str, /, **params) -> str:
    """`t()` dans la langue courante du processus (CLI et modules affichant des messages)."""
    return t(code, get_lang(), **params)


class CodedError(Exception):
    """Mixin d'exception à code i18n : `raise XError("pkg.no_load", elf=p)` ; `str(e)` = texte français (compatibilité),
    `e.code` / `e.params` servent au serveur. Un premier argument qui n'est pas un code reste un message libre."""

    code: str | None = None
    params: dict

    def __init__(self, msg: str = "", **params) -> None:
        self.params = {}
        if msg in CATALOG["fr"]:
            self.code = msg
            self.params = {k: (v if isinstance(v, (int, float, str, bool, type(None))) else str(v))
                           for k, v in params.items()}
            super().__init__(t(msg, "fr", **params))
        else:
            self.code = None
            super().__init__(msg)

    def localized(self, lang: str | None = None) -> str:
        return t(self.code, lang or get_lang(), **self.params) if self.code else str(self)


def force_utf8() -> None:
    """Console Windows en cp1252 : force stdout/stderr en UTF-8 pour afficher le chinois (sans effet ailleurs)."""
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError, OSError):
            pass

class CodedValueError(CodedError, ValueError):
    """CodedError qui reste un ValueError (les appelants existants attrapent ValueError)."""
