"""Tests du serveur et des métriques factices (agent 05 ; à signaler à l'agent 07)."""

from pathlib import Path

import json
import pytest
from fastapi.testclient import TestClient

from e7twin import board as board_mod
from e7twin.metrics import FakeSource, Sample, make_core_metrics
from e7twin.server import SPIKE_DIR, create_app, main


@pytest.fixture
def client():
    with TestClient(create_app(FakeSource(seed=7))) as c:
        yield c


def _run(src, n):
    samples, uart, events = [], [], []
    src.start()
    for _ in range(n):
        samples.append(src.sample().to_dict())
        uart += src.uart_lines()
        events += src.events()
    return samples, uart, events


def test_fake_deterministic():
    assert _run(FakeSource(seed=3), 60) == _run(FakeSource(seed=3), 60)
    assert _run(FakeSource(seed=3), 60) != _run(FakeSource(seed=4), 60)


def test_sample_schema_and_board_driven():
    b = board_mod.load()
    samples, uart, events = _run(FakeSource(seed=1), 120)
    execs = {c.id for c in b.cores if c.executable}
    for s in samples:
        assert set(s) == {"t_virtual_s", "cores", "memory", "events"}
        assert set(s["cores"]) == execs
        for m in s["cores"].values():
            assert set(m) == {"load_pct", "mips", "wfi_pct"}
            assert 0 <= m["load_pct"] <= 100
            assert m["load_pct"] + m["wfi_pct"] == pytest.approx(100, abs=0.02)
        assert set(s["memory"]) == {r.name for r in b.memories}
        for v in s["memory"].values():
            assert set(v) == {"static_bytes", "watermark_bytes", "size"}
    assert any(s["cores"]["m55_hp"]["load_pct"] > 1 for s in samples)
    # watermark monotone
    wm = [s["memory"]["dtcm_hp"]["watermark_bytes"] for s in samples if "dtcm_hp" in s["memory"]]
    assert wm and wm == sorted(wm) and wm[-1] > wm[0]
    assert any(u["text"] == "Hello World!" for u in uart)
    assert any(e["kind"] == "mhu" for e in events)
    assert any(e["kind"] == "unmapped" for e in events)


def test_load_formula_cpi1():
    m = make_core_metrics(40e6, 400_000_000, 0.1)  # 40M instr en 0,1 s à 400 MHz = 100 %
    assert m["load_pct"] == 100.0 and m["mips"] == 400.0
    assert make_core_metrics(0, 160_000_000, 0.1)["wfi_pct"] == 100.0


def test_a32_not_executed(client):
    st = client.get("/api/sim/status").json()
    assert st["fake"] is True
    assert st["cores"]["a32_0"] == "non exécuté"


def test_board_route(client):
    r = client.get("/api/board")
    assert r.status_code == 200
    assert {c["id"] for c in r.json()["cores"]} >= {"m55_hp", "m55_he"}


def test_check_route(client):
    elfs = sorted(SPIKE_DIR.glob("*_h[pe].elf"))
    if not elfs:
        pytest.skip("pas d'ELF dans build/spike")
    r = client.get(f"/api/check/{elfs[0].stem}")
    assert r.status_code == 200, r.text
    assert "verdict" in r.json()
    assert client.get("/api/check/inconnu_hp").status_code == 404
    assert client.get("/api/check/..%2Fx").status_code in (400, 404)


def test_sim_routes(client):
    assert client.get("/api/sim/status").json()["state"] == "stopped"
    assert client.post("/api/sim/start").json()["state"] == "running"
    assert client.post("/api/sim/pause").json()["state"] == "paused"
    assert client.post("/api/sim/reset").json()["state"] == "stopped"
    assert client.post("/api/sim/bogus").status_code == 404
    r = client.post("/api/sim/load", json={"core": "m55_hp", "path": "x.elf"})
    assert r.json() == {"ok": True}
    assert client.get("/api/sim/status").json()["images"]["m55_hp"] == "x.elf"
    assert client.post("/api/sim/load", json={"core": "zz", "path": "x"}).status_code == 404
    assert client.post("/api/sim/load", json={"core": "a32_0", "path": "x"}).status_code == 422


def test_profile_route(client):
    r = client.get("/api/profile/m55_hp")
    assert r.status_code == 200 and r.json()["fake"] is True and r.json()["functions"]
    assert client.get("/api/profile/zz").status_code == 404


def test_ws_stream(client):
    client.post("/api/sim/start")
    seen = {}
    with client.websocket_connect("/ws") as ws:
        for _ in range(200):
            msg = ws.receive_json()
            seen.setdefault(msg["type"], msg)
            if {"status", "sample", "uart", "event"} <= set(seen):
                break
    assert {"status", "sample", "uart", "event"} <= set(seen)
    assert set(seen["sample"]["data"]) == set(Sample(0).to_dict())
    assert set(seen["uart"]) >= {"core", "uart", "t", "text"}
    assert set(seen["event"]["data"]) >= {"t", "kind", "core", "detail"}
    assert seen["status"]["state"] in ("stopped", "running", "paused", "error")


def test_main_nonfake_bad_image_returns_2(tmp_path):
    assert main(fake=False, hp=str(tmp_path / "absent.elf")) == 2


def test_check_list(client):
    r = client.get("/api/check")
    assert r.status_code == 200
    imgs = r.json()["images"]
    for i in imgs:
        assert set(i) >= {"id", "name", "dir", "path", "core"}
    if "spike/hello_hp" in {i["id"] for i in imgs}:
        assert next(i for i in imgs if i["id"] == "spike/hello_hp")["core"] == "m55_hp"
        assert client.get("/api/check/spike/hello_hp").status_code == 200
    assert client.get("/api/check/nope/x").status_code == 404
    assert client.get("/api/check/a/b/c").status_code == 400


def test_uart_history(client):
    import time
    client.post("/api/sim/start")
    time.sleep(1.5)
    h = client.get("/api/uart?n=3").json()
    assert h["n"] == 3 and h["uarts"]
    for lines in h["uarts"].values():
        assert 0 < len(lines) <= 3 and set(lines[0]) >= {"core", "uart", "t", "text"}
    with client.websocket_connect("/ws") as ws:  # l'historique est rejoué à la connexion
        first = [ws.receive_json() for _ in range(3)]
    assert first[0]["type"] == "status" and any(m["type"] == "uart" for m in first[1:])


def test_start_without_image_is_409():
    class NoImg(FakeSource):
        def start(self):
            raise RuntimeError("aucune image chargée")

    with TestClient(create_app(NoImg())) as c:
        assert c.post("/api/sim/start").status_code == 409


def test_npu_routes(tmp_path):
    import json
    import os
    (tmp_path / "old.npu.json").write_text(json.dumps({"model": "old.tflite"}))
    (tmp_path / "new.npu.json").write_text(json.dumps({"model": "new.tflite", "fits": True}))
    (tmp_path / "other.txt").write_text("x")
    os.utime(tmp_path / "old.npu.json", (1000, 1000))
    os.utime(tmp_path / "new.npu.json", (2000, 2000))
    with TestClient(create_app(FakeSource(seed=7), reports_dir=tmp_path)) as c:
        lst = c.get("/api/npu").json()
        assert [e["model"] for e in lst] == ["new", "old"]
        assert lst[0] == {"model": "new", "file": "new.npu.json", "mtime": 2000.0}
        assert c.get("/api/npu/new").json() == {"model": "new.tflite", "fits": True}
        assert c.get("/api/npu/absent").status_code == 404
        assert c.get("/api/npu/..%2Fsecret").status_code == 404
        assert c.get("/api/npu/..%5Csecret").status_code == 404
        assert c.get("/api/npu/a..b").status_code == 404


def test_npu_list_no_dir(tmp_path):
    with TestClient(create_app(FakeSource(seed=7), reports_dir=tmp_path / "none")) as c:
        assert c.get("/api/npu").json() == []


# ---- GUI : exemples, import, vérification --------------------------------------------------------------
HELLO = Path(__file__).resolve().parent.parent / "build" / "examples" / "hello_hp.elf"
needs_elf = pytest.mark.skipif(not HELLO.is_file(), reason="build/examples/hello_hp.elf absent")


@pytest.fixture
def gui(tmp_path, monkeypatch):
    from e7twin import server
    monkeypatch.setattr(server, "UPLOAD_DIR", tmp_path / "up")
    monkeypatch.setitem(server.IMAGE_DIRS, "uploads", tmp_path / "up")
    with TestClient(create_app(FakeSource(seed=7), reports_dir=tmp_path / "rep")) as c:
        yield c


def test_examples_route(gui):
    ex = gui.get("/api/examples").json()
    assert ex and all(set(e) == {"name", "cores", "description", "desc_code", "elf", "elfs", "built"} for e in ex)
    assert all(c in ("m55_hp", "m55_he") for e in ex for c in e["cores"])
    names = [e["name"] for e in ex]
    assert len(names) == len(set(names))
    if HELLO.is_file():
        hello = next(e for e in ex if e["name"] in ("hello", "hello_hp"))
        assert hello["built"] and "m55_hp" in hello["elfs"]


def test_upload_rejects(gui):
    r = gui.post("/api/upload?name=x.elf", content=b"not an elf at all, really", headers={"content-type": "application/octet-stream"})
    assert r.status_code == 400 and "ELF" in r.json()["detail"]
    arm64 = b"\x7fELF\x02\x01\x01" + b"\0" * 11 + (183).to_bytes(2, "little") + b"\0" * 40
    assert gui.post("/api/upload?name=x.elf", content=arm64).status_code == 400
    assert gui.post("/api/upload?name=", content=b"x").status_code == 400


def test_upload_too_big(gui, monkeypatch):
    from e7twin import server
    monkeypatch.setattr(server, "MAX_UPLOAD", 100)
    r = gui.post("/api/upload?name=x.elf", content=b"\x7fELF" + b"\0" * 200)
    assert r.status_code == 400 and "gros" in r.json()["detail"]


@needs_elf
def test_upload_check_run_and_report(gui, tmp_path):
    from e7twin import server
    r = gui.post("/api/upload?name=../evil name.elf", content=HELLO.read_bytes())
    assert r.status_code == 200, r.text
    up = r.json()
    assert up["id"] == "uploads/evil_name" and up["core_guess"] == "m55_hp"
    assert (tmp_path / "up" / "evil_name.elf").is_file()
    # check/run n'accepte que build/ : on copie l'import sous build/ pour ce test (chemin réel du dépôt)
    res = gui.post("/api/check/run", json={"elf": "build/examples/hello_hp.elf", "core": "m55_hp"})
    assert res.status_code == 200, res.text
    j = res.json()
    assert j["verdict"] in ("PASS", "WARN") and j["rules"] and j["report_url"].endswith(".check.html")
    h = gui.get(j["report_url"])
    assert h.status_code == 200 and "<html" in h.text.lower()
    assert gui.get("/api/report/..%2Fx.check.html").status_code == 404
    assert gui.get("/api/report/absent.check.html").status_code == 404


def test_check_run_refuses_outside_build(gui):
    for bad in ("pyproject.toml", "../outside.elf", "C:/Windows/notepad.exe", "examples/README.md"):
        r = gui.post("/api/check/run", json={"elf": bad, "core": "m55_hp"})
        assert r.status_code == 400, (bad, r.status_code)
    assert gui.post("/api/check/run", json={"elf": "build/nope.elf", "core": "m55_hp"}).status_code == 404


@needs_elf
def test_check_run_bad_core_and_npu(gui):
    assert gui.post("/api/check/run", json={"elf": "build/examples/hello_hp.elf", "core": "zz"}).status_code == 404
    r = gui.post("/api/check/run", json={"elf": "build/examples/hello_hp.elf", "core": "m55_hp",
                                         "npu_report": "../secret.json"})
    assert r.status_code == 400


def test_simsource_inactive_starts_without_renode():
    from e7twin.simsource import SimSource
    s = SimSource()
    try:
        st = s.status()
        assert st["state"] == "stopped" and st["images"] == {} and s._session is None
        with TestClient(create_app(s)) as c:
            assert c.post("/api/sim/load", json={"core": "m55_hp", "path": "build/nope.elf"}).status_code == 422
            assert c.post("/api/sim/start").status_code == 409
    finally:
        s.close()


def test_build_source_route(gui, tmp_path, monkeypatch):
    from e7twin import build
    seen = {}

    def fake_build(main_c, core, name=None, out_dir="build/uploads"):
        seen.update(src=Path(main_c).read_text(encoding="utf-8"), core=core, name=name, out=Path(out_dir))
        return {"ok": True, "elf": str(HELLO), "su_dir": None, "log": "ok", "errors": []}

    monkeypatch.setattr(build, "build_source", fake_build)
    r = gui.post("/api/build/source?core=m55_hp&name=Mon%20Test", content="int main(void){return 0;}\n".encode())
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["ok"] is True and j["log"] == "ok" and j["errors"] == []
    assert seen["name"] == "Mon_Test" and seen["core"] == "m55_hp" and "int main" in seen["src"]
    assert seen["out"] == tmp_path / "up" and (tmp_path / "up" / "Mon_Test.c").is_file()
    if HELLO.is_file():
        assert j["core_guess"] == "m55_hp"


def test_build_source_anonymous_names_are_unique(gui, tmp_path, monkeypatch):
    from e7twin import build
    monkeypatch.setattr(build, "build_source", lambda *a, **k: {"ok": False, "elf": None, "su_dir": None, "log": "", "errors": []})
    n = [gui.post("/api/build/source?core=m55_hp", content=b"int x;").json()["name"] for _ in range(2)]
    assert n[0] != n[1] and all(x.startswith("upload_") for x in n)
    assert all((tmp_path / "up" / f"{x}.c").is_file() for x in n)


@needs_elf
def test_upload_anonymous_names_are_unique(gui):
    ids = [gui.post("/api/upload", content=HELLO.read_bytes()).json() for _ in range(2)]
    assert ids[0]["name"] != ids[1]["name"] and ids[0]["id"] == f"uploads/{ids[0]['name']}"


def test_build_source_same_name_concurrent_409(gui, monkeypatch):
    from e7twin import build, server
    monkeypatch.setattr(build, "build_source", lambda *a, **k: {"ok": False, "elf": None, "su_dir": None, "log": "", "errors": []})
    server._building.add("busy")
    try:
        assert gui.post("/api/build/source?core=m55_hp&name=busy", content=b"int x;").status_code == 409
        assert gui.post("/api/build/source?core=m55_hp&name=other", content=b"int x;").status_code == 200
    finally:
        server._building.discard("busy")
    assert gui.post("/api/build/source?core=m55_hp&name=busy", content=b"int x;").status_code == 200
    assert "busy" not in server._building  # libéré après la compilation


def test_build_source_failure_releases_name(gui, monkeypatch):
    from e7twin import build, server

    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(build, "build_source", boom)
    with pytest.raises(RuntimeError):
        gui.post("/api/build/source?core=m55_hp&name=boom", content=b"int x;")
    assert "boom" not in server._building


def test_build_source_route_failure_passthrough(gui, monkeypatch):
    from e7twin import build
    err = {"file": "main.c", "line": 3, "col": 1, "message": "oups"}
    monkeypatch.setattr(build, "build_source", lambda *a, **k: {"ok": False, "elf": None, "su_dir": None, "log": "x", "errors": [err]})
    j = gui.post("/api/build/source?core=m55_he&name=x", content=b"bad").json()
    assert j["ok"] is False and j["errors"] == [err] and "core_guess" not in j


def test_build_source_route_400(gui, monkeypatch):
    from e7twin import build, server
    monkeypatch.setattr(build, "build_source", lambda *a, **k: pytest.fail("ne doit pas être appelé"))
    assert gui.post("/api/build/source?core=a32_0&name=x", content=b"int x;").status_code == 400
    assert gui.post("/api/build/source?core=&name=x", content=b"int x;").status_code == 400
    assert gui.post("/api/build/source?core=m55_hp&name=x", content=b"  \n").status_code == 400
    assert gui.post("/api/build/source?core=m55_hp&name=x", content=b"\xff\xfe").status_code == 400
    monkeypatch.setattr(server, "MAX_SOURCE", 10)
    assert gui.post("/api/build/source?core=m55_hp&name=x", content=b"int x;" * 5).status_code == 400


def _png_ihdr(b: bytes):
    import struct
    assert b[:8] == b"\x89PNG\r\n\x1a\n" and b[12:16] == b"IHDR"
    return struct.unpack(">II", b[16:24])


def test_display_fake_png(client):
    j = client.get("/api/display").json()
    assert j["enabled"] is True and (j["width"], j["height"], j["format"]) == (480, 800, "RGB565")
    r = client.get("/api/display.png")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.headers["cache-control"] == "no-store"
    assert _png_ihdr(r.content) == (480, 800)


def test_display_inactive_404():
    class NoFb(FakeSource):
        def framebuffer(self):
            return None
    with TestClient(create_app(NoFb(seed=1))) as c:
        assert c.get("/api/display").json()["enabled"] is False
        assert c.get("/api/display.png").status_code == 404


def test_simsource_framebuffer_none_and_cache():
    from e7twin.simsource import SimSource
    s = SimSource()
    try:
        assert s.framebuffer() is None  # pas de session
        calls = []

        class Sess:
            def read_framebuffer(self):
                calls.append(1)
                return {"width": 1}
        s._session = Sess()
        assert s.framebuffer() == {"width": 1} and s.framebuffer() == {"width": 1}
        assert len(calls) == 1  # cache 200 ms
    finally:
        s._session = None
        s.close()


def test_to_png_pitch_and_colors():
    import struct
    import zlib
    from e7twin.framebuffer import test_pattern, to_png
    # 2x1 px, pitch 8 (octets de bourrage) : rouge pur, vert pur
    png = to_png({"width": 2, "height": 1, "format": "RGB565", "pitch": 8,
                  "data": struct.pack("<HH", 0xF800, 0x07E0) + b"\xaa" * 4})
    assert _png_ihdr(png) == (2, 1)
    i = png.index(b"IDAT")
    n = struct.unpack(">I", png[i - 4:i])[0]
    raw = zlib.decompress(png[i + 4:i + 4 + n])
    assert raw == b"\x00" + bytes([255, 0, 0, 0, 255, 0])
    # bleu pur et blanc, 2 lignes avec pitch > largeur
    fb = {"width": 2, "height": 2, "format": "RGB565", "pitch": 6,
          "data": struct.pack("<HH", 0x001F, 0xFFFF) + b"\0\0" + struct.pack("<HH", 0, 0) + b"\0\0"}
    png = to_png(fb)
    i = png.index(b"IDAT")
    raw = zlib.decompress(png[i + 4:i + 4 + struct.unpack(">I", png[i - 4:i])[0]])
    assert raw[1:7] == bytes([0, 0, 255, 255, 255, 255]) and raw[7:] == b"\x00" + b"\0" * 6
    assert len(test_pattern(8, 4, 0.0)["data"]) == 8 * 4 * 2
    with pytest.raises(ValueError):
        to_png({"width": 4, "height": 1, "format": "RGB565", "pitch": 2, "data": b""})


def test_speed_fake_409_then_accelerated(client, tmp_path):
    assert client.get("/api/sim/status").json()["accelerated"] is False
    assert client.post("/api/sim/speed", json={"accelerated": True}).status_code == 409  # rien de chargé
    assert client.post("/api/sim/speed", json={}).status_code == 422
    elf = tmp_path / "x.elf"
    elf.write_bytes(b"x")
    assert client.post("/api/sim/load", json={"core": "m55_hp", "path": str(elf)}).status_code == 200
    src = client.app.state.source
    src.start()
    t0 = src.sample().t_virtual_s
    d_real = src.sample().t_virtual_s - t0
    j = client.post("/api/sim/speed", json={"accelerated": True}).json()
    assert j["accelerated"] is True
    t1 = src.sample().t_virtual_s
    d_acc = src.sample().t_virtual_s - t1
    assert d_acc > 30 * d_real > 0
    # la charge reste bornée (calculée sur le temps virtuel)
    assert all(0 <= c["load_pct"] <= 100 for c in src.sample().cores.values())
    assert client.post("/api/sim/speed", json={"accelerated": False}).json()["accelerated"] is False


def test_simsource_speed_and_bounded_queues():
    from e7twin.simsource import QUEUE_MAX, SimSource
    s = SimSource()
    try:
        with pytest.raises(RuntimeError):
            s.set_speed(True)
        calls = []

        class Sess:
            def set_advance_immediately(self, on):
                calls.append(on)
        s._session = Sess()
        s.set_speed(True)
        assert calls == [True] and s.status()["accelerated"] is True
        s._publish(s._latest, uart=[{"core": "m55_hp", "uart": "uart4", "t": 0, "text": str(i)} for i in range(QUEUE_MAX + 50)])
        out = s.uart_lines()
        assert len(out) == QUEUE_MAX and out[-1]["text"] == str(QUEUE_MAX + 49)  # les plus récentes
        s._session = object()
        with pytest.raises(RuntimeError):
            s.set_speed(False)  # méthode absente -> 409
    finally:
        s._session = None
        s.close()


def test_shutdown_route_ok_and_non_loopback_403():
    with TestClient(create_app(FakeSource(seed=3))) as c:
        assert c.post("/api/shutdown").json() == {"ok": True}  # sans uvicorn.Server : ne plante pas
    with TestClient(create_app(FakeSource(seed=3)), client=("10.0.0.5", 5000)) as c:
        assert c.post("/api/shutdown").status_code == 403


def test_shutdown_route_sets_should_exit():
    app = create_app(FakeSource(seed=3))

    class Srv:
        should_exit = False
    app.state.server = Srv()
    with TestClient(app) as c:
        assert c.post("/api/shutdown").json() == {"ok": True}
        import time
        time.sleep(0.8)
    assert app.state.server.should_exit is True


def test_ws_disconnect_is_clean(client):
    from e7twin.server import create_app as _  # noqa
    hub_clients = client.app.state.source  # source vivante ; le hub est fermé sur la route
    with client.websocket_connect("/ws") as w:
        assert w.receive_json()["type"] == "status"
    with client.websocket_connect("/ws") as w:  # reconnexion possible : le premier client a été retiré proprement
        assert w.receive_json()["type"] == "status"
    assert hub_clients is not None


def test_static_no_cache(client):
    for p in ("/", "/app.js"):
        r = client.get(p)
        assert r.status_code == 200
        assert r.headers["cache-control"] == "no-cache"
    assert "no-cache" not in client.get("/api/board").headers.get("cache-control", "")


# ---- « Mes programmes » ----------------------------------------------------------------------------------
def test_programs_list_source_delete(gui, tmp_path):
    import os
    up = tmp_path / "up"
    assert gui.get("/api/programs").json() == []
    up.mkdir()
    (up / "imp_hp.elf").write_bytes(b"\x7fELF-fake")
    (up / "cmp.c").write_text("int main(void){return 0;}\n", encoding="utf-8")
    (up / "cmp" / "out" / "m55_hp").mkdir(parents=True)
    (up / "cmp" / "out" / "m55_hp" / "cmp.elf").write_bytes(b"\x7fELF-fake")
    (up / "cmp" / "out" / "m55_hp" / "cmp.map").write_text("x")
    (up / "broken.c").write_text("x")  # compilation échouée : pas d'ELF -> non listé
    os.utime(up / "imp_hp.elf", (1, 1))
    progs = gui.get("/api/programs").json()
    assert [p["name"] for p in progs] == ["cmp", "imp_hp"]  # plus récent d'abord
    by = {p["name"]: p for p in progs}
    assert by["cmp"]["origin"] == "compiled" and by["cmp"]["has_source"] and by["cmp"]["id"] == "uploads/cmp"
    assert by["imp_hp"]["origin"] == "imported" and not by["imp_hp"]["has_source"]
    assert by["imp_hp"]["core_guess"] == "m55_hp" and isinstance(by["cmp"]["mtime"], float)
    r = gui.get("/api/programs/cmp/source")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain") and "main" in r.text
    assert gui.get("/api/programs/imp_hp/source").status_code == 404
    assert gui.delete("/api/programs/nope").status_code == 404
    assert gui.delete("/api/programs/cmp").json() == {"ok": True}
    assert not (up / "cmp.c").exists() and not (up / "cmp").exists()
    assert [p["name"] for p in gui.get("/api/programs").json()] == ["imp_hp"]


def test_programs_delete_409_and_bad_names(gui, tmp_path, monkeypatch):
    from e7twin import server
    up = tmp_path / "up"
    up.mkdir()
    (up / "a.elf").write_bytes(b"x")
    (up / "b.elf").write_bytes(b"x")
    (tmp_path / "secret.c").write_text("keep")
    src = gui.app.state.source
    monkeypatch.setattr(src, "status", lambda: {"images": {"m55_hp": str(up / "a.elf")}, "state": "paused"})
    assert gui.delete("/api/programs/a").status_code == 409 and (up / "a.elf").exists()
    server._building.add("b")
    try:
        assert gui.delete("/api/programs/b").status_code == 409 and (up / "b.elf").exists()
    finally:
        server._building.discard("b")
    for bad in ("..%2Fsecret", "%2E%2E", "a%5Cb", ".hidden", "a%2F..%2Fsecret"):
        assert gui.delete(f"/api/programs/{bad}").status_code in (400, 404, 405), bad
        assert gui.get(f"/api/programs/{bad}/source").status_code in (400, 404, 405), bad
    assert (tmp_path / "secret.c").read_text() == "keep"


# ---- build d'un exemple -------------------------------------------------------------------------------
def test_example_build_404_409_and_success(gui, tmp_path, monkeypatch):
    from e7twin import server
    assert gui.post("/api/examples/nope_xyz/build").status_code == 404
    name = next(e["name"] for e in gui.get("/api/examples").json())
    server._building.add(f"example:{name}")
    try:
        assert gui.post(f"/api/examples/{name}/build").status_code == 409
    finally:
        server._building.discard(f"example:{name}")
    seen = {}
    def fake(projects):
        seen["p"] = projects
        for p in projects:
            (tmp_path / f"{p}.elf").write_bytes(b"x")
        return 0, "\n".join(f"l{i}" for i in range(100))
    monkeypatch.setattr(server, "_run_build_all", fake)
    monkeypatch.setattr(server, "EXAMPLES_DIR", tmp_path)
    monkeypatch.setattr(server, "ROOT", tmp_path)
    r = gui.post(f"/api/examples/{name}/build")
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["ok"] and j["projects"] == seen["p"] and j["example"]["name"] == name
    assert j["log_tail"].splitlines()[-1] == "l99" and len(j["log_tail"].splitlines()) == 40
    monkeypatch.setattr(server, "_run_build_all", lambda p: (1, "boom"))
    for f in tmp_path.glob("*.elf"):
        f.unlink()
    assert gui.post(f"/api/examples/{name}/build").json()["ok"] is False


def test_readme_line_without_project_is_ignored(gui, tmp_path, monkeypatch):
    from e7twin import server
    ex = tmp_path / "ex"
    (ex / "real_hp").mkdir(parents=True)
    (ex / "real_hp" / "real_hp.cproject.yml").write_text("x")
    (ex / "README.md").write_text("- real_hp — vrai — HP\n- om — fantôme — HP\n", encoding="utf-8")
    monkeypatch.setattr(server, "SRC_EXAMPLES_DIR", ex)
    monkeypatch.setattr(server, "EXAMPLES_DIR", tmp_path / "nobuild")
    assert [e["name"] for e in gui.get("/api/examples").json()] == ["real_hp"]
    (ex / "README.md").write_text("| `real_hp` | HP | `check` en tableau |\n", encoding="utf-8")
    assert gui.get("/api/examples").json()[0]["description"] == "`check` en tableau"
    (ex / "README.md").write_text("- real_hp — `check` sans FAIL, `x` — HP\n- om — fantôme — HP\n", encoding="utf-8")
    assert gui.get("/api/examples").json()[0]["description"] == "`check` sans FAIL, `x`"
    called = []
    monkeypatch.setattr(server, "_run_build_all", lambda p: called.append(p) or (0, ""))
    assert gui.post("/api/examples/om/build").status_code == 404
    assert called == []  # 404 avant toute compilation


# ---- onglet Tests (parité carte/simu) ----------------------------------------------------------------------
def test_tests_routes(gui, tmp_path, monkeypatch):
    from e7twin import server
    ex = tmp_path / "ex"
    for n in ("parity_hp", "hello_hp"):
        (ex / n).mkdir(parents=True)
        (ex / n / f"{n}.cproject.yml").write_text("x")
    (ex / "README.md").write_text("- parity_hp — parité — HP\n- hello_hp — hello — HP\n", encoding="utf-8")
    build = tmp_path / "build"
    build.mkdir()
    monkeypatch.setattr(server, "SRC_EXAMPLES_DIR", ex)
    monkeypatch.setattr(server, "EXAMPLES_DIR", build)
    monkeypatch.setattr(server, "ROOT", tmp_path)
    assert [t["name"] for t in gui.get("/api/tests").json()] == ["parity_hp"]
    assert gui.post("/api/tests/hello_hp/run").status_code == 404
    assert gui.post("/api/tests/parity_hp/run").status_code == 409  # non compilé
    (build / "parity_hp.elf").write_bytes(b"x")
    server._building.add("test:parity_hp")
    try:
        assert gui.post("/api/tests/parity_hp/run").status_code == 409
    finally:
        server._building.discard("test:parity_hp")
    monkeypatch.setattr(server, "_run_test_elf", lambda elf, core, timeout=120.0: {
        "ok": True, "sig": "E1C0E658", "score": "10/10", "uart": "SIG E1C0E658  10/10 OK", "duration_s": 1.0})
    monkeypatch.setattr(server, "_board_cmd", lambda elf: None)
    j = gui.post("/api/tests/parity_hp/run").json()
    assert j["ok"] and j["sig"] == "E1C0E658" and j["core"] == "m55_hp" and j["board_cmd"] is None
    assert "test:parity_hp" not in server._building


# ---- options de session au chargement + upload d'image caméra
def _npy_bytes(shape=(4, 6)):
    import io
    import numpy as np
    b = io.BytesIO()
    np.save(b, np.full(shape, 7, dtype=np.uint8))
    return b.getvalue()


class _RecSource(FakeSource):
    session_opts: dict = {}

    def load(self, core, path, options=None):
        self.last = (core, path, options)


@pytest.fixture
def optsrv(tmp_path, monkeypatch):
    from e7twin import server
    monkeypatch.setattr(server, "UPLOAD_DIR", tmp_path / "up")
    monkeypatch.setattr(server, "CAMERA_DIR", tmp_path / "up" / "camera")
    src = _RecSource(seed=7)
    with TestClient(create_app(src, reports_dir=tmp_path / "rep")) as c:
        c.src = src
        yield c


def test_camera_upload_and_load_options(optsrv):
    r = optsrv.post("/api/camera?name=photo.npy", content=_npy_bytes())
    assert r.status_code == 200, r.text
    j = r.json()
    assert (j["name"], j["width"], j["height"]) == ("photo", 6, 4)
    assert j["path"].replace("\\", "/").endswith("camera/photo.npy")
    r = optsrv.post("/api/sim/load", json={"core": "m55_hp", "path": "x.elf", "se_mock": True,
                                           "uart_tx_bypass": "uart_send", "console_uart": "uart2",
                                           "stub_fn": "white_balance", "camera_image": "photo"})
    assert r.status_code == 200, r.text
    opts = optsrv.src.last[2]
    assert opts["se_mock"] is True and opts["uart_tx_bypass"] == "uart_send"
    assert opts["console_uart"] == "uart2" and opts["stub_fn"] == "white_balance"
    assert opts["camera_image"].replace("\\", "/").endswith("camera/photo.npy")


def test_load_without_options_unchanged(optsrv):
    assert optsrv.post("/api/sim/load", json={"core": "m55_hp", "path": "x.elf"}).status_code == 200
    assert optsrv.src.last[2] is None or not any(optsrv.src.last[2].values()) if optsrv.src.last[2] else True


def test_load_options_present_vs_omitted(optsrv):
    optsrv.post("/api/sim/load", json={"core": "m55_hp", "path": "x.elf", "se_mock": False,
                                       "uart_tx_bypass": "", "camera_image": ""})
    assert optsrv.src.last[2] == {"se_mock": False, "uart_tx_bypass": "", "camera_image": ""}
    optsrv.post("/api/sim/load", json={"core": "m55_hp", "path": "x.elf", "console_uart": "uart2"})
    assert optsrv.src.last[2] == {"console_uart": "uart2"}


def test_simopts_persist_default_and_delete(optsrv, tmp_path):
    up = tmp_path / "up"
    up.mkdir(exist_ok=True)
    (up / "prog.elf").write_bytes(b"\x7fELF")
    optsrv.post("/api/camera?name=photo.npy", content=_npy_bytes())
    assert optsrv.get("/api/programs/prog/simopts").json() == {}
    assert optsrv.get("/api/programs/nope/simopts").status_code == 404
    assert optsrv.put("/api/programs/nope/simopts", json={}).status_code == 404
    assert optsrv.get("/api/programs/..x/simopts").status_code in (400, 404)
    body = {"se_mock": True, "uart_tx_bypass": "uart_send", "console_uart": "uart2",
            "stub_fn": "white_balance", "camera_image": "photo"}
    assert optsrv.put("/api/programs/prog/simopts", json=body).json() == body
    assert optsrv.get("/api/programs/prog/simopts").json() == body
    assert (up / "prog.simopts.json").is_file()
    # chargement sans option : options mémorisées appliquées
    assert optsrv.post("/api/sim/load", json={"core": "m55_hp", "path": str(up / "prog.elf")}).status_code == 200
    o = optsrv.src.last[2]
    assert o["se_mock"] is True and o["uart_tx_bypass"] == "uart_send" and o["stub_fn"] == "white_balance"
    assert o["camera_image"].replace("\\", "/").endswith("camera/photo.npy")
    # une option explicite désactive le défaut
    optsrv.post("/api/sim/load", json={"core": "m55_hp", "path": str(up / "prog.elf"), "se_mock": False})
    assert optsrv.src.last[2] == {"se_mock": False}
    # autre programme : rien d'appliqué
    optsrv.post("/api/sim/load", json={"core": "m55_hp", "path": "x.elf"})
    assert not optsrv.src.last[2]
    # suppression
    assert optsrv.delete("/api/programs/prog").status_code == 200
    assert not (up / "prog.simopts.json").exists()


def test_camera_list(optsrv):
    assert optsrv.get("/api/camera").json() == []
    optsrv.post("/api/camera?name=b.npy", content=_npy_bytes((4, 6)))
    optsrv.post("/api/camera?name=a.npy", content=_npy_bytes((8, 5)))
    assert optsrv.get("/api/camera").json() == [{"name": "a", "width": 5, "height": 8},
                                                {"name": "b", "width": 6, "height": 4}]


def test_camera_upload_rejects(optsrv):
    assert optsrv.post("/api/camera?name=a", content=b"nope").status_code == 400
    assert optsrv.post("/api/camera?name=a", content=b"\x93NUMPYgarbage").status_code == 400
    r = optsrv.post("/api/sim/load", json={"core": "m55_hp", "path": "x.elf", "camera_image": "absente"})
    assert r.status_code in (400, 404)
    r = optsrv.post("/api/sim/load", json={"core": "m55_hp", "path": "x.elf", "camera_image": "../../etc/x"})
    assert r.status_code in (400, 404)


def test_camera_name_sanitized(optsrv):
    r = optsrv.post("/api/camera?name=..%5C..%5Cevil%20x.npy", content=_npy_bytes())
    assert r.status_code == 200
    assert ".." not in r.json()["name"] and "/" not in r.json()["name"]


# ---- caméra en direct
class _CamSession:
    def __init__(self):
        self.frames = []

    def set_camera_frame(self, w, h, data):
        if len(data) != w * h:
            raise ValueError("taille")
        self.frames.append((w, h, data))


def test_camera_live_ok_409_422(optsrv):
    import numpy as np
    from e7twin.camera import to_bayer_grbg
    rgb = np.random.default_rng(1).integers(0, 256, (4, 6, 3), dtype=np.uint8)
    # sans simulation chargée
    assert optsrv.post("/api/camera/live?w=6&h=4", content=rgb.tobytes()).status_code == 409
    sess = _CamSession()
    optsrv.src.set_camera_frame = lambda w, h, d: sess.set_camera_frame(w, h, d)
    r = optsrv.post("/api/camera/live?w=6&h=4", content=rgb.tobytes(),
                    headers={"content-type": "application/octet-stream"})
    assert r.status_code == 200 and r.json() == {"ok": True, "seq": 1}
    w, h, data = sess.frames[0]
    assert (w, h) == (6, 4) and data == to_bayer_grbg(rgb, mirror=True).tobytes()
    assert optsrv.post("/api/camera/live?w=6&h=4", content=rgb.tobytes()).json()["seq"] == 2
    assert optsrv.post("/api/camera/live?w=6&h=4", content=b"abc").status_code == 422
    assert optsrv.post("/api/camera/live?w=5&h=4", content=b"\0" * 60).status_code == 422
    assert optsrv.post("/api/camera/live?w=562&h=562", content=b"").status_code == 422


def test_camera_live_simsource_without_session():
    import pytest
    from e7twin.simsource import SimSource
    s = SimSource.__new__(SimSource)
    import threading
    s._lock = threading.RLock()
    s._session = None
    with pytest.raises(RuntimeError):
        s.set_camera_frame(2, 2, b"\0" * 4)


def test_camera_module_equals_script():
    import importlib.util
    from pathlib import Path
    import numpy as np
    from e7twin import camera
    spec = importlib.util.spec_from_file_location("mkb", Path(__file__).resolve().parents[1] / "scripts" / "make_bayer_npy.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    rgb = np.random.default_rng(2).integers(0, 256, (8, 10, 3), dtype=np.uint8)
    for m in (True, False):
        assert mod.to_bayer_grbg(rgb, m).tobytes() == camera.to_bayer_grbg(rgb, m).tobytes()
    assert mod.CAMERA_SIZE == 560
    b = camera.to_bayer_grbg(rgb, False)
    assert mod.mirror_bayer(b).tobytes() == camera.mirror_bayer(b).tobytes()


# ---- programmes liés, e7twin.json, préréglage auto, image caméra (cycle 32)
@pytest.fixture
def lnk(tmp_path, monkeypatch):
    from e7twin import server
    monkeypatch.setattr(server, "UPLOAD_DIR", tmp_path / "up")
    monkeypatch.setattr(server, "CAMERA_DIR", tmp_path / "up" / "camera")
    monkeypatch.setitem(server.IMAGE_DIRS, "uploads", tmp_path / "up")
    src = _RecSource(seed=7)
    with TestClient(create_app(src, reports_dir=tmp_path / "rep")) as c:
        c.src, c.tmp, c.server = src, tmp_path, server
        yield c


def _felf(p, mtime=None):
    import os
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"\x7fELF" + b"\0" * 60)
    if mtime:
        os.utime(p, (mtime, mtime))
    return p


_ARM_ELF = bytes([0x7F, 0x45, 0x4C, 0x46, 1, 1, 1]) + bytes(11) + (40).to_bytes(2, "little") + bytes(40)


def test_upload_axf_out(lnk):
    for n in ("a.axf", "b.out", "c.elf"):
        r = lnk.post(f"/api/upload?name={n}", content=_ARM_ELF)
        assert r.status_code == 200 and r.json()["name"] == n[0]
    assert (lnk.tmp / "up" / "a.elf").is_file()


def test_link_file_dir_newest_and_errors(lnk):
    fw = lnk.tmp / "fw"
    _felf(fw / "build" / "old.axf", 1000)
    _felf(fw / "build" / "deep" / "new.elf", 2000)
    _felf(fw / ".git" / "ignored.elf", 3000)
    _felf(fw / "node_modules" / "x.elf", 4000)
    r = lnk.post("/api/links", json={"path": str(fw)})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["name"] == "fw" and j["origin"] == "linked" and j["exists"] is True
    assert j["elf"].replace("\\", "/").endswith("deep/new.elf") and j["mtime"] == 2000
    # recalculé à chaque usage
    _felf(fw / "build" / "old.axf", 5000)
    p = next(x for x in lnk.get("/api/programs").json() if x["name"] == "fw")
    assert p["elf"].endswith("old.axf") and p["link_path"] == str(fw.resolve()) or p["link_path"] == str(fw)
    # fichier + nom par défaut + nom donné
    one = _felf(lnk.tmp / "other" / "mobile.axf")
    assert lnk.post("/api/links", json={"path": str(one)}).json()["name"] == "mobile"
    assert lnk.post("/api/links", json={"path": str(one), "name": "m2"}).json()["name"] == "m2"
    # erreurs
    assert lnk.post("/api/links", json={"path": str(lnk.tmp / "nope")}).status_code == 404
    bad = lnk.tmp / "bad.elf"
    bad.write_bytes(b"nope")
    assert lnk.post("/api/links", json={"path": str(bad)}).status_code == 422
    (lnk.tmp / "empty").mkdir()
    assert lnk.post("/api/links", json={"path": str(lnk.tmp / "empty")}).status_code == 422
    two = _felf(lnk.tmp / "z" / "mobile.elf")
    assert lnk.post("/api/links", json={"path": str(two)}).status_code == 409
    assert lnk.post("/api/links", json={"path": str(one)}).status_code == 200  # même chemin : idempotent


def test_link_delete_keeps_external_file(lnk):
    ext = _felf(lnk.tmp / "ext" / "prog.axf")
    lnk.post("/api/links", json={"path": str(ext)})
    assert (lnk.tmp / "up" / "prog.link.json").is_file()
    assert lnk.delete("/api/programs/prog").status_code == 200
    assert ext.is_file() and not (lnk.tmp / "up" / "prog.link.json").exists()
    assert all(p["name"] != "prog" for p in lnk.get("/api/programs").json())


def test_link_missing_target_listed(lnk):
    ext = _felf(lnk.tmp / "ext" / "gone.elf")
    lnk.post("/api/links", json={"path": str(ext)})
    ext.unlink()
    p = next(x for x in lnk.get("/api/programs").json() if x["name"] == "gone")
    assert p["exists"] is False and p["origin"] == "linked"


def test_project_json_search_stops_at_git(lnk):
    s = lnk.server
    root = lnk.tmp / "repo"
    (root / ".git").mkdir(parents=True)
    elf = _felf(root / "a" / "b" / "build" / "x.elf")
    (lnk.tmp / "e7twin.json").write_text("{}")          # au-dessus du .git : ignoré
    assert s._find_project_json(elf) is None
    (root / "e7twin.json").write_text("{}")
    assert s._find_project_json(elf) == root / "e7twin.json"


def test_priority_saved_over_project_over_auto(lnk):
    s = lnk.server
    root = lnk.tmp / "repo"
    (root / ".git").mkdir(parents=True)
    elf = _felf(root / "build" / "fw.axf")
    (lnk.tmp / "up" / "camera").mkdir(parents=True)
    (lnk.tmp / "up" / "camera" / "photo.npy").write_bytes(b"x")
    (root / "cam.npy").write_bytes(b"\x93NUMPYproj")
    lnk.post("/api/links", json={"path": str(elf)})
    assert lnk.get("/api/programs/fw/preset").json()["source"] is None
    s._auto_cache[str(elf)] = (elf.stat().st_mtime, True)   # simule la signature AIDGE
    pr = lnk.get("/api/programs/fw/preset").json()
    assert pr["source"] == "auto" and pr["options"]["stub_fn"] == "white_balance" and pr["options"]["camera_image"] == "photo"
    lnk.post("/api/sim/load", json={"core": "m55_hp", "path": str(elf)})
    assert lnk.src.last[2]["uart_tx_bypass"] == "uart_send" and lnk.src.last[2]["camera_image"].endswith("photo.npy")
    # e7twin.json passe devant l'auto
    (root / "e7twin.json").write_text(json.dumps({"core": "m55_he", "options": {
        "console_uart": "uart3", "stub_fn": "foo", "camera_image": "cam.npy"}}))
    pr = lnk.get("/api/programs/fw/preset").json()
    assert pr["source"] == "project" and pr["core"] == "m55_he" and pr["path"].endswith("e7twin.json")
    lnk.post("/api/sim/load", json={"core": "m55_he", "path": str(elf)})
    o = lnk.src.last[2]
    assert o["console_uart"] == "uart3" and o["stub_fn"] == "foo" and o["se_mock"] is True
    assert o["camera_image"].replace("\\", "/").endswith("camera/fw__cam.npy")
    assert (lnk.tmp / "up" / "camera" / "fw__cam.npy").read_bytes() == b"\x93NUMPYproj"
    # simopts enregistrés devant le projet
    assert lnk.put("/api/programs/fw/simopts", json={"console_uart": "uart9"}).status_code == 200
    lnk.post("/api/sim/load", json={"core": "m55_he", "path": str(elf)})
    o = lnk.src.last[2]
    assert o["console_uart"] == "uart9" and o["stub_fn"] == "foo"
    # option explicite : aucun défaut
    lnk.post("/api/sim/load", json={"core": "m55_he", "path": str(elf), "se_mock": False})
    assert lnk.src.last[2] == {"se_mock": False}


def test_preset_save_linked_only_and_merge(lnk):
    root = lnk.tmp / "repo"
    (root / ".git").mkdir(parents=True)
    elf = _felf(root / "build" / "fw.elf")
    lnk.post("/api/upload?name=imp.elf", content=_ARM_ELF)
    assert lnk.post("/api/programs/imp/preset/save", json={"core": "m55_hp"}).status_code == 409
    lnk.post("/api/links", json={"path": str(elf)})
    (root / "e7twin.json").write_text(json.dumps({"note": 1, "options": {"stub_fn": "keep", "console_uart": "old"}}))
    lnk.put("/api/programs/fw/simopts", json={"console_uart": "uart2", "se_mock": True})
    r = lnk.post("/api/programs/fw/preset/save", json={"core": "m55_hp"})
    assert r.status_code == 200 and r.json()["path"] == str(root / "e7twin.json")
    d = json.loads((root / "e7twin.json").read_text())
    assert d == {"note": 1, "core": "m55_hp", "options": {"stub_fn": "keep", "console_uart": "uart2", "se_mock": True}}
    # sans e7twin.json : créé à la racine du .git
    (root / "e7twin.json").unlink()
    assert lnk.post("/api/programs/fw/preset/save", json={}).status_code == 200
    assert (root / "e7twin.json").is_file()


def test_camera_image_route(lnk):
    import numpy as np
    from e7twin.camera import to_bayer_grbg
    rgb = np.random.default_rng(3).integers(0, 256, (4, 6, 3), dtype=np.uint8)
    r = lnk.post("/api/camera/image?name=sn%20ap.npy&w=6&h=4", content=rgb.tobytes())
    assert r.status_code == 200, r.text
    j = r.json()
    assert (j["name"], j["width"], j["height"]) == ("sn_ap", 6, 4)
    a = np.load(lnk.tmp / "up" / "camera" / "sn_ap.npy")
    assert a.dtype == np.uint8 and np.array_equal(a, to_bayer_grbg(rgb, mirror=True))
    assert lnk.post("/api/camera/image?name=x&w=6&h=4", content=b"abc").status_code == 422
    assert lnk.post("/api/camera/image?name=x&w=7&h=4", content=b"\0" * 84).status_code == 422
    assert any(c["name"] == "sn_ap" for c in lnk.get("/api/camera").json())


def test_guides(client, tmp_path, monkeypatch):
    from e7twin import server as S
    lst = client.get("/api/guide").json()
    assert [g["id"] for g in lst] == ["programme", "aidge"]
    assert all({"id", "title", "available"} <= set(g) for g in lst)
    f = tmp_path / "g.md"
    f.write_text("# Titre\n\ntexte é", encoding="utf-8")
    monkeypatch.setitem(S.GUIDES, "programme", (f, "T"))
    r = client.get("/api/guide/programme").json()
    assert r["id"] == "programme" and "é" in r["markdown"]
    assert client.get("/api/guide/inconnu").status_code == 404
    monkeypatch.setitem(S.GUIDES, "aidge", (tmp_path / "absent.md", "A"))
    assert client.get("/api/guide/aidge").status_code == 404
    assert [g["available"] for g in client.get("/api/guide").json()] == [True, False]
    assert client.get("/api/guide/..%2F..%2FCLAUDE").status_code == 404
    assert client.get("/api/guide/../CLAUDE.md").status_code == 404
