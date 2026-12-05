"""Tests du dashboard statique (agent 06 ; à signaler à l'agent 07)."""

import re

import pytest
from fastapi.testclient import TestClient

from e7twin.metrics import FakeSource
from e7twin.server import WEB_DIR, create_app

URL_RE = re.compile(r"https?://", re.I)


@pytest.fixture
def client():
    with TestClient(create_app(FakeSource(seed=7))) as c:
        yield c


def test_index_and_assets_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "<title>E7 Twin" in r.text
    for path in ("/app.js", "/style.css", "/vendor/uPlot.iife.min.js", "/vendor/uPlot.min.css", "/vendor/LICENSE"):
        assert client.get(path).status_code == 200, path
    assert "MIT" in client.get("/vendor/LICENSE").text


def test_npu_view_present_and_wired(client):
    html = client.get("/").text
    assert 'id="view-npu"' in html and 'id="npu-select"' in html
    assert "non mesurée sur carte" in html
    js = client.get("/app.js").text
    assert "/api/npu" in js and '"/api/npu/"' in js
    assert "e7twin npu" in js  # état vide explicite


def test_every_local_reference_resolves(client):
    html = client.get("/").text
    refs = re.findall(r'(?:src|href)="([^"#][^"]*)"', html)
    assert refs
    for ref in refs:
        assert client.get("/" + ref).status_code == 200, ref


def test_no_external_url_in_own_files():
    for name in ("index.html", "app.js", "style.css"):
        text = (WEB_DIR / name).read_text(encoding="utf-8")
        assert not URL_RE.search(text), f"URL externe dans web/{name}"


def test_no_hardcoded_board_constants():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    for forbidden in ("m55_hp", "m55_he", "a32_0", "sram0", "itcm", "0x8000"):
        assert forbidden not in js, forbidden


def test_ws_feeds_the_dashboard(client):
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "status"
        client.post("/api/sim/start")
        kinds = set()
        for _ in range(60):
            kinds.add(ws.receive_json()["type"])
            if {"sample", "uart"} <= kinds:
                break
        assert {"sample", "uart"} <= kinds


def test_main_tabs_present(client):
    html = client.get("/").text
    for t in ("programs", "build", "import", "verify", "sim"):
        assert f'data-tab="{t}"' in html and f'id="view-{t}"' in html, t
    for i in ("drop", "src-text", "btn-compile", "btn-start", "btn-pause", "btn-reset", "btn-lang"):
        assert f'id="{i}"' in html, i


def test_app_calls_routes(client):
    js = client.get("/app.js").text
    for route in ("/api/examples", "/api/upload", "/api/build/source", "/api/check/run", "/api/sim/load", '"/api/sim/"'):
        assert route in js, route
    assert "alert(" not in js


def _i18n_keys(js: str) -> dict[str, set[str]]:
    out = {}
    for lang in ("fr", "en"):
        m = re.search(rf"\n    {lang}: \{{(.*?)\n    \}},", js, re.S)
        assert m, lang
        out[lang] = set(re.findall(r"\b([a-z0-9_]+):\s*\"", m.group(1)))
    return out


def test_i18n_same_keys_in_both_languages(client):
    keys = _i18n_keys(client.get("/app.js").text)
    assert keys["fr"] and keys["fr"] == keys["en"], keys["fr"] ^ keys["en"]
    html = client.get("/").text
    used = set(re.findall(r'data-i18n(?:-aria)?="([a-z0-9_]+)"', html))
    assert used <= keys["fr"], used - keys["fr"]


def test_launcher_waits_for_port():
    from pathlib import Path
    cmd = (WEB_DIR.parent / "E7Twin.cmd").read_text(encoding="utf-8", errors="replace")
    assert "TcpClient" in cmd and "30" in cmd
    assert cmd.index("TcpClient") < cmd.index("e7twin.cli serve") or "start \"\" /b" in cmd


def test_display_view_present_and_wired(client):
    html = client.get("/").text
    assert 'id="view-display"' in html and 'id="display-img"' in html
    js = client.get("/app.js").text
    assert '"/api/display"' in js and "/api/display.png?t=" in js
    assert "CDC200" in js and "sans timing DSI" in html


def test_accelerated_checkbox_wired(client):
    html = client.get("/").text
    assert 'id="chk-accel"' in html and "Saute les périodes de veille" in html
    js = client.get("/app.js").text
    assert "/api/sim/speed" in js and "accelerated" in js and "Accelerated" in js


def test_quit_button_wired(client):
    html = client.get("/").text
    assert 'id="btn-quit"' in html
    js = client.get("/app.js").text
    assert "/api/shutdown" in js and "quitting = true" in js and "Stop E7 Twin" in js


def test_new_navigation_tabs_and_programs(client):
    html = client.get("/").text
    order = [html.index(f'data-tab="{t}"') for t in ("programs", "build", "import", "verify", "sim")]
    assert order == sorted(order)
    for i in ("view-programs", "view-build", "view-examples", "view-mine", "nav-prog", "mine-list", "btn-compile", "bld-result"):
        assert f'id="{i}"' in html
    assert 'data-pview="examples"' in html and 'data-pview="mine"' in html
    # la compilation n'est plus dans l'onglet Importer
    imp = html[html.index('id="view-import"'):html.index('id="view-verify"')]
    assert "btn-compile" not in imp and "drop" in imp
    js = client.get("/app.js").text
    assert '"/api/programs"' in js and "/source" in js and '"DELETE"' in js
    assert "My programs" in js and "Mes programmes" in js


def test_no_duplicate_ids_in_index():
    import re
    from collections import Counter
    html = (__import__("pathlib").Path(__file__).resolve().parent.parent / "web" / "index.html").read_text(encoding="utf-8")
    dup = [i for i, n in Counter(re.findall(r'\sid="([^"]+)"', html)).items() if n > 1]
    assert not dup, f"ids en double : {dup}"


def test_example_build_wired():
    js = (__import__("pathlib").Path(__file__).resolve().parent.parent / "web" / "app.js").read_text(encoding="utf-8")
    assert "/build" in js and "ex_build_all" in js


def test_i18n_keys_complete():
    import re
    js = (__import__("pathlib").Path(__file__).resolve().parent.parent / "web" / "app.js").read_text(encoding="utf-8")
    start = js.index("const I18N = {")
    end = js.index("let LANG", start)
    block = js[start:end]
    parts = {m.group(1): m.start() for m in re.finditer(r"^    (fr|en|zh): \{", block, re.M)}
    assert set(parts) == {"fr", "en", "zh"}
    order = sorted(parts, key=parts.get)
    keys = {}
    for i, lang in enumerate(order):
        seg = block[parts[lang]: parts[order[i + 1]] if i + 1 < len(order) else len(block)]
        keys[lang] = set(re.findall(r'\b([a-z][a-z0-9_]*): "', seg))
    for lang in ("en", "zh"):
        assert not keys["fr"] - keys[lang], f"clés manquantes dans {lang}: {keys['fr'] - keys[lang]}"


def test_tests_tab_wired():
    root = __import__("pathlib").Path(__file__).resolve().parent.parent / "web"
    html = (root / "index.html").read_text(encoding="utf-8")
    js = (root / "app.js").read_text(encoding="utf-8")
    assert 'data-tab="tests"' in html and 'id="view-tests"' in html and 'id="tst-list"' in html
    assert "/api/tests" in js and "/run" in js and "board_cmd" in js


def test_sim_advanced_options_wired(client):
    html = client.get("/").text
    for i in ("sim-adv", "adv-se", "adv-uart-tx", "adv-stub", "adv-console", "cam-file"):
        assert 'id="%s"' % i in html
    assert 'accept=".npy,.png,.jpg,.jpeg,.bmp,.webp"' in html
    js = client.get("/app.js").text
    for k in ("/api/camera", "camera_image", "se_mock", "uart_tx_bypass", "stub_fn", "console_uart"):
        assert k in js


def test_sim_options_explicit_camera_list_and_booting(client):
    js = client.get("/app.js").text
    html = client.get("/").text
    # 1. cinq champs toujours envoyés
    assert 'se_mock: $("adv-se").checked' in js and 'camera_image: $("cam-select").value' in js
    assert "OPTVAL.uart || \"uart_send\"" in js and "OPTVAL.stub || \"white_balance\"" in js
    # 3. liste des images caméra
    assert 'id="cam-select"' in html and 'api("/api/camera")' in js and "e7twin-sim-opts" not in js and "/simopts" in js
    # 4. indicateur de démarrage
    assert "S.booted" in js and "T(\"booting\")" in js
    assert "S.streak[id] >= 3" in js and "load_pct > 5" in js and "- S.tBase < 5" in js


def test_sim_options_saved_under_launched_program(client):
    js = client.get("/app.js").text
    assert "let optsDirty = false" in js
    assert 'addEventListener("change", () => { optsDirty = true; setOrigin("manual"); })' in js
    assert "if (optsDirty) { await saveOpts(prog); optsDirty = false; setOrigin(\"manual\"); return; }" in js
    assert "saveOpts(S.simProg)" not in js and "addEventListener(\"change\", saveOpts)" not in js
    # restoreOpts est appelé avant simLoadBody dans simulateElfs : les cases envoyées sont les cases cochées
    i = js.index("async function simulateElfs")
    assert js.index("restoreOpts(", i) < js.index("simLoadBody(core, path)", i)


def test_display_rotation_option_default_on():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    css = (WEB_DIR / "style.css").read_text(encoding="utf-8")
    assert re.search(r'<input type="checkbox" id="display-rot" checked>', html)   # cochée par défaut
    assert 'v !== "0"' in js and "rot180" in js and "rotate(180deg)" in css
    assert js.count("disp_rot:") == 3 and js.count("disp_rot_note:") == 3         # FR/EN/zh


def test_live_camera_wired():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    for i in ("live-src", "live-fps", "live-start", "live-stop", "live-count", "live-msg", "live-video"):
        assert f'id="{i}"' in html
    assert '<option>1</option><option>2</option><option selected>5</option><option>10</option>' in html   # défaut 5 i/s
    assert "getDisplayMedia" in js and "getUserMedia" in js and "/api/camera/live?w=" in js
    assert "application/octet-stream" in js and "LIVE.busy" in js and "r.status === 409" in js and "onended" in js
    assert "e7twin-live" in js and "S.status.state !== \"running\"" in js
    for k in ("live_source", "live_screen", "live_webcam", "live_start", "live_stop", "live_sent", "live_wait"):
        assert js.count(k + ":") == 3, k      # FR/EN/zh
    # jamais de capture sans clic : liveStart n'est appelé que par le bouton
    assert js.count("liveStart(") == 1 and 'addEventListener("click", liveStart)' in js


def test_import_guided_flow_wired():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    for i in ("step1", "step2", "step3", "drop", "elf-file", "link-path", "link-btn", "linked-list", "st2-preset", "st2-adv", "st3-go",
              "opts-origin", "opts-save-proj"):
        assert f'id="{i}"' in html, i
    assert 'accept=".elf,.axf,.out,.c"' in html and ".webp" in html and ".jpeg" in html and ".bmp" in html
    assert "C:" + chr(92) + "Users" + chr(92) in html                       # exemple de chemin Windows en placeholder
    for route in ('"/api/links"', "presetUrl(S.simProg) + \"/save\"", "/api/camera/image?name="):
        assert route in js, route
    assert "createImageBitmap" in js and "squareRgb(bmp" in js and "squareRgb(v, " in js     # recadrage partagé
    assert "linked_missing" in js and "x.exists === false" in js and "link_422" in js and "link_409" in js and "link_404" in js
    assert "opts_save_confirm" in js and "e7twin.json" in js
    assert "e7twin-sim-opts" not in js and "fetchOpts" in js
    for k in ("st1_title", "st2_title", "st3_go", "link_btn", "link_help", "linked_unlink", "preset_project", "preset_auto", "preset_none",
              "orig_user", "orig_project", "orig_auto", "opts_save_proj", "link_422", "up_422", "cam_img_422"):
        assert js.count(k + ":") == 3, k      # FR/EN/zh


def test_recap_view_wired(client):
    html = client.get("/").text
    js = client.get("/app.js").text
    for i in ("btn-recap", "view-recap", "recap-rows", "rp-play", "rp-speed", "rp-bar", "rp-t", "rc-load", "rc-mem", "rp-uart", "rp-frame", "recap-bilan", "toast"):
        assert f'id="{i}"' in html, i
    for route in ('"/api/recap"', '"/api/recaps"', '"/api/recaps/"', "/frames/"):
        assert route in js, route
    assert 's !== "paused"' in js and "e.status === 409" in js
    assert "/api/sim/" not in js[js.index("function openRecap"):]      # relecture : jamais la simulation en cours
    for k in ("recap_btn", "recap_ok", "recap_open", "recap_409", "recap_k_bloquant", "recap_k_ameliorable", "recap_k_non_utilise",
              "recap_limits", "recap_npu_off", "tab_recap"):
        assert js.count(k + ":") == 3, k
    assert "fidelite" in js and "constats" in js and "non_utilise" in js


def test_recap_units_and_npu_summary(client):
    js = client.get("/app.js").text
    assert "c.unite" in js and "jobs_per_virtual_s" in js and "worker_real_ms_mean" in js and "rp-npubar" in js
    assert "busy_s" not in js and "busy_pct" not in js
    for k in ("recap_npu_nodur", "recap_npu_count", "recap_npu_worker"):
        assert js.count(k + ":") == 3, k


def test_guide_view_wired():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    for needle in ('id="tab-guide"', 'id="view-guide"', 'id="guide-sel"', 'id="guide-toc"', 'id="welcome"'):
        assert needle in html, needle
    for needle in ("/api/guide", "mdRender", "escH", "data-copy", "e7twin-welcome", "data-gotab"):
        assert needle in js, needle
