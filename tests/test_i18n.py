"""i18n : parité des catalogues, codes émis, format d'erreur, ?lang=, /api/i18n."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from e7twin import i18n, recap as R, server as S
from e7twin.metrics import FakeSource

PARAM = re.compile(r"\{(\w+)(?:![rs])?(?::[^}]*)?\}")


@pytest.fixture()
def client():
    return TestClient(S.create_app(FakeSource()))


def test_parite_cles():
    assert set(i18n.CATALOG) == {"fr", "en", "zh"}
    fr = set(i18n.CATALOG["fr"])
    assert fr and set(i18n.CATALOG["en"]) == fr == set(i18n.CATALOG["zh"])
    assert all(v.strip() for lg in i18n.LANGS for v in i18n.CATALOG[lg].values())


def test_memes_parametres():
    for code, fr in i18n.CATALOG["fr"].items():
        want = set(PARAM.findall(fr))
        for lg in ("en", "zh"):
            assert set(PARAM.findall(i18n.CATALOG[lg][code])) == want, (code, lg)


def test_t_repli():
    assert i18n.t("path.not_found", "en", path="x").startswith("path not found")
    assert i18n.t("path.not_found", "xx", path="x").startswith("chemin introuvable")
    assert i18n.t("code.inexistant", "en") == "code.inexistant"
    assert i18n.t("path.not_found", "en") == i18n.CATALOG["en"]["path.not_found"]  # param manquant : gabarit


def test_detect_lang(monkeypatch):
    monkeypatch.setenv("E7TWIN_LANG", "zh_CN.UTF-8")
    assert i18n.detect_lang(None) == "zh"
    assert i18n.detect_lang("fr") == "fr"
    monkeypatch.delenv("E7TWIN_LANG")
    monkeypatch.setattr(i18n.locale, "getlocale", lambda *a: (None, None))
    monkeypatch.delenv("LANG", raising=False)
    assert i18n.detect_lang(None) == "en"


def test_codes_du_code_source_dans_catalogue():
    src = Path(S.__file__).read_text(encoding="utf-8") + Path(R.__file__).read_text(encoding="utf-8")
    sim = Path(S.__file__).with_name("simsource.py").read_text(encoding="utf-8")
    codes = set(re.findall(r'ApiError\(\d+,\s*"([\w.]+)"', src)) | set(re.findall(r'code="([\w.]+)"', src))
    codes |= set(re.findall(r'"code": "([\w.]+)"', sim)) | {f"fidelity.{k}" for k in R.FIDELITY_TEXT_KEYS}
    assert len(codes) > 40
    assert codes <= set(i18n.CATALOG["fr"]), codes - set(i18n.CATALOG["fr"])


def test_format_erreur(client):
    for url, status, code in (("/api/guide/inconnu", 404, "guide.unknown"), ("/api/recaps/zzz", 404, "recap.unknown")):
        r = client.get(url)
        b = r.json()
        assert r.status_code == status and b["code"] == code and isinstance(b["params"], dict)
        assert b["message"] == b["detail"] == i18n.t(code, "fr", **b["params"])
    r = client.post("/api/recap")  # simulation factice non en pause
    assert r.status_code == 409 and r.json()["code"] in ("recap.not_paused", "sim.not_loaded")
    b = client.get("/api/route/inexistante").json()  # erreur non migrée : code générique, detail conservé
    assert b["code"] == "http.error" and b["params"]["status"] == 404 and b["detail"]


def test_constats_ont_code():
    from tests.test_recap import BOARD, _rec, _sample
    c = R.analyze(_rec([_sample(i + 1, 50, int(BOARD.memories[0].size * 0.95), 0, BOARD.memories[0].name)
                        for i in range(6)]), BOARD, {"m55_hp": "a.elf"})["constats"]
    assert c and all(k["code"] in i18n.CATALOG["fr"] and isinstance(k["params"], dict) for k in c)
    for k in c:  # le gabarit se remplit avec les params émis
        for lg in i18n.LANGS:
            assert "{" not in i18n.t(k["code"], lg, **k["params"])


def test_guide_lang_et_i18n(client, tmp_path, monkeypatch):
    f = tmp_path / "g.md"
    f.write_text("# fr", encoding="utf-8")
    (tmp_path / "g.en.md").write_text("# en", encoding="utf-8")
    monkeypatch.setitem(S.GUIDES, "programme", (f, "T"))
    assert client.get("/api/guide/programme?lang=en").json()["lang"] == "en"
    r = client.get("/api/guide/programme?lang=zh").json()  # zh absent -> repli fr
    assert r["lang"] == "fr" and r["markdown"] == "# fr" and r["title"] == "T"
    assert client.get("/api/guide/programme").json()["lang"] == "fr"
    g = {x["id"]: x for x in client.get("/api/guide").json()}
    assert g["programme"]["langs"] == ["fr", "en"]
    c = client.get("/api/i18n?lang=zh").json()
    assert c["langs"] == ["zh"] and set(c["catalog"]["zh"]) == set(i18n.CATALOG["fr"])
    assert set(client.get("/api/i18n").json()["catalog"]) == {"fr", "en", "zh"}
    assert client.get("/api/i18n?lang=xx").status_code == 422


# ----------------------------------------------------------------------------- lot B : CLI, check, erreurs codées
FIXTURES = Path(__file__).parent / "fixtures"
FR_ACCENT = re.compile(r"[àâçéèêëîïôùûœÉÈÀ]")


def _cli(args, env=None):
    from typer.testing import CliRunner
    from e7twin import cli
    r = CliRunner().invoke(cli.app, args, env=env or {})
    return r


@pytest.fixture(autouse=True)
def _reset_lang():
    yield
    i18n.set_lang("fr")


def _elf():
    c = sorted((FIXTURES.parent.parent / "build" / "spike").glob("hello_hp.elf"))
    if not c:
        pytest.skip("hello_hp.elf absent")
    return str(c[0])


def test_cli_check_en_sans_francais(tmp_path):
    r = _cli(["--lang", "en", "check", _elf(), "--core", "m55_hp"])
    assert r.exit_code in (0, 1), r.output
    out = r.output
    assert "Memory usage" in out and "report:" in out
    assert not FR_ACCENT.search(out.replace(_elf(), "")), out


def test_cli_check_zh_et_fr():
    z = _cli(["--lang", "zh", "check", _elf(), "--core", "m55_hp"]).output
    assert "内存占用" in z and "报告：" in z
    f = _cli(["--lang", "fr", "check", _elf(), "--core", "m55_hp"]).output
    assert "rapport :" in f


def test_cli_env_lang_et_option_prioritaire(monkeypatch):
    out = _cli(["check", _elf(), "--core", "m55_hp"], env={"E7TWIN_LANG": "en"})
    # l'env n'est lue qu'au démarrage du processus : set_lang(None) la prend en compte
    monkeypatch.setenv("E7TWIN_LANG", "zh")
    assert i18n.set_lang(None) == "zh"
    assert i18n.set_lang("en") == "en"
    assert out.exit_code in (0, 1)
    assert _cli(["--lang", "xx", "doctor"]).exit_code != 0


def test_regle_check_porte_code_et_params():
    from e7twin import check
    r = check.RuleResult("usage", "t", "PASS", "détail français", 10, 100)
    d = r.to_dict()
    assert d["code"] == "check.title.usage" and d["params"]["limit"] == 100 and d["message"] == "détail français"
    assert "Memory usage" in check.rule_summary(r, "en") and "内存占用" in check.rule_summary(r, "zh")


def test_erreur_codee_serveur(client, tmp_path):
    from e7twin import npu
    e = npu.NpuError("npu.model_missing", model="m.tflite")
    assert str(e).startswith("modèle introuvable") and e.code == "npu.model_missing" and e.params == {"model": "m.tflite"}
    assert e.localized("en") == "model not found: m.tflite"
    a = S._api_err(422, e)
    assert a.code == "npu.model_missing" and a.detail == str(e)
    assert S._api_err(422, ValueError("x")).code == "generic.detail"
    free = npu.NpuError("message libre")
    assert free.code is None and str(free) == "message libre"


def test_doctor_table_langue():
    from e7twin import cli
    t_en = cli.format_doctor_table([{"name": "x", "found": False, "required": True}], "en")
    assert "MISSING" in t_en and "Tool" in t_en
    assert "MANQUANT" in cli.format_doctor_table([{"name": "x", "found": False}])


# ---------------------------------------------------------------- lot D
_LOT_D = ["state.not_run", "state.no_image", "label.npu_of", "sim.thread_error", "profile.no_image",
          "profile.read_failed", "profile.no_data", "core.not_executable", "elf.not_elf", "elf.not_arm32",
          "elf.bad_machine", "guide.title.programme", "guide.title.aidge"]


def test_lot_d_codes_trois_langues_memes_params():
    codes = _LOT_D + [c for c in i18n.CATALOG["fr"] if c.startswith("example.desc.")]
    for c in codes:
        want = set(PARAM.findall(i18n.CATALOG["fr"][c]))
        for lg in ("en", "zh"):
            assert set(PARAM.findall(i18n.CATALOG[lg][c])) == want, (c, lg)


def test_guides_title_code(client):
    for g in client.get("/api/guide").json():
        assert g["title_code"] == f"guide.title.{g['id']}" and g["title_code"] in i18n.CATALOG["en"]


def test_exemples_desc_code(client):
    for e in client.get("/api/examples").json():
        assert "desc_code" in e
        if e["desc_code"]:
            assert e["desc_code"] in i18n.CATALOG["zh"]


def test_status_cores_code_et_elf_refuse():
    st = FakeSource().status()
    assert "cores_code" in st and all(v in i18n.CATALOG["fr"] for v in st["cores_code"].values())
    assert S._check_elf_header(b"abc") == ("elf.not_elf", {})
    hdr = b"\x7fELF\x01\x01" + bytes(12) + (3).to_bytes(2, "little")
    assert S._check_elf_header(hdr) == ("elf.bad_machine", {"machine": 3, "expected": 40})


def test_coeur_non_executable_code():
    with pytest.raises(ValueError) as ei:
        FakeSource().load("a32_0", "x.elf")
    assert ei.value.code == "core.not_executable" and ei.value.params == {"core": "a32_0"}


# ---------------------------------------------------------------- lot D, point 6 : détails de check
_ACCENTS = re.compile("[àâäçéèêëîïôöùûüœÀÉÈÊ≠]")


def test_detail_codes_check_trois_langues_memes_params():
    codes = [c for c in i18n.CATALOG["fr"] if c.startswith("check.detail.")]
    assert len(codes) > 60
    for c in codes:
        want = set(PARAM.findall(i18n.CATALOG["fr"][c]))
        for lg in ("en", "zh"):
            assert set(PARAM.findall(i18n.CATALOG[lg][c])) == want, (c, lg)


def _ex_elf(name):
    p = Path(__file__).resolve().parents[1] / "build" / "examples" / f"{name}.elf"
    if not p.is_file():
        pytest.skip(f"{p.name} non compilé")
    return p


@pytest.mark.parametrize("name,core", [("hello_hp", "m55_hp"), ("too_big", "m55_he")])
def test_detail_check_rendu_sans_francais(name, core):
    from e7twin import check
    rep = check.run(_ex_elf(name), core)
    for r in rep.rules:
        d = r.to_dict()
        assert d["detail_code"] in i18n.CATALOG["fr"] and isinstance(d["detail_params"], dict)
        assert set(d["detail_texts"]) == {"fr", "en", "zh"}
        en = check.render_detail(r.detail_code, r.detail_params, "en")
        assert en and "{" not in en and not _ACCENTS.search(en), (r.id, en)
        for it in r.detail_params.get("items", []):
            assert it["code"] in i18n.CATALOG["fr"]


def test_detail_check_cli_en(monkeypatch, capsys, tmp_path):
    from e7twin import check
    monkeypatch.setattr(check, "get_lang", lambda: "en")
    check.main(_ex_elf("too_big"), "m55_he", out_dir=tmp_path)
    out = capsys.readouterr().out
    rules = [ln for ln in out.splitlines() if ln.startswith("  [")]
    assert rules and not any(_ACCENTS.search(ln) for ln in rules), rules


@pytest.mark.parametrize("name,core", [("hello_hp", "m55_hp"), ("too_big", "m55_he")])
def test_mesure_limite_textes_sans_francais(name, core):
    from e7twin import check
    rep = check.run(_ex_elf(name), core)
    seen = 0
    for r in rep.rules:
        d = r.to_dict()
        for k in ("measured_texts", "limit_texts"):
            if d[k]:
                seen += 1
                assert set(d[k]) == {"fr", "en", "zh"}
                assert not _ACCENTS.search(d[k]["en"]), (r.id, k, d[k]["en"])
        if isinstance(r.limit, str):
            assert r.limit == d["limit_texts"]["fr"]  # `limit` reste le texte français
    assert seen


def test_mesure_arch_boot_sans_mots_francais():
    from e7twin import check
    rep = check.run(_ex_elf("hello_hp"), "m55_hp")
    by = {r.id: r.to_dict() for r in rep.rules}
    for rid in ("arch", "boot"):
        for lg in ("en", "zh"):
            txt = by[rid]["measured_texts"][lg]
            assert txt and not re.search(r"entier|vecteurs|aucun|flottant", txt), (rid, lg, txt)
    assert "vecteurs@" in by["boot"]["measured_texts"]["fr"]


def test_etat_sans_image_emis():
    from e7twin.simsource import SimSource
    st = SimSource().status()
    assert "state.no_image" in st["cores_code"].values()
