"""Tests du récap de simulation (agent 05) : enregistreur, analyse, routes. Aucun Renode."""
import json
import time

import pytest
from fastapi.testclient import TestClient

from e7twin import board as board_mod
from e7twin import recap as R
from e7twin.metrics import FakeSource
from e7twin.server import create_app

BOARD = board_mod.load()


@pytest.fixture
def env(tmp_path):
    src = FakeSource(seed=3)
    with TestClient(create_app(src, recaps_dir=tmp_path / "recaps")) as c:
        yield c, src, tmp_path / "recaps"


def _wait(client, n=15, timeout=10):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if len(R.Recorder.__dict__) and client.app.state.source.status()["t_virtual_s"] > 0:
            break
        time.sleep(0.05)
    time.sleep(0.1 * n / 5)


def _elf(tmp_path):
    p = tmp_path / "hello_hp.elf"
    p.write_bytes(b"\x7fELFxx")
    return p


def test_409_sans_simulation_et_hors_pause(env, tmp_path):
    c, src, _ = env
    assert c.post("/api/recap").status_code == 409  # rien de chargé
    src.load("m55_hp", str(_elf(tmp_path)))
    src.start()
    assert c.post("/api/recap").status_code == 409  # en marche


def test_generation_et_relecture(env, tmp_path):
    c, src, base = env
    src.load("m55_hp", str(_elf(tmp_path)))
    src.start()
    _wait(c)
    src.pause()
    time.sleep(0.3)
    r = c.post("/api/recap")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["id"].startswith("hello_hp_") and (base / body["id"]).is_dir()
    assert body["path"] == str((base / body["id"]).resolve())
    d = base / body["id"]
    for f in ("recap.json", "samples.jsonl", "uart.jsonl", "events.jsonl", "summary.json"):
        assert (d / f).is_file()
    meta = json.loads((d / "recap.json").read_text(encoding="utf-8"))
    assert meta["images"]["m55_hp"]["sha256"] and meta["fidelite"]["npu"] and meta["e7twin_version"]
    assert meta["duration_virtual_s"] > 0
    summ = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    assert set(summ["cores"]) == {"m55_hp", "m55_he"} and set(summ["memory"]) == {m.name for m in BOARD.memories}
    assert summ["npu"]["available"] is False
    assert any(k["sujet"] == "coeur:m55_he" and k["niveau"] == "non_utilise" for k in summ["constats"])
    # relecture
    assert [x["id"] for x in c.get("/api/recaps").json()] == [body["id"]]
    g = c.get(f"/api/recaps/{body['id']}").json()
    assert g["recap"]["id"] == body["id"] and "constats" in g["summary"]
    data = c.get(f"/api/recaps/{body['id']}/data").json()
    assert len(data["samples"]) == summ["samples"] > 0 and data["uart"]
    assert data["npu"] == []


def test_traversee_refusee(env, tmp_path):
    c, _, base = env
    (base / "x").mkdir(parents=True)
    (base / "secret.txt").write_text("s")
    for url in ("/api/recaps/..", "/api/recaps/%2e%2e", "/api/recaps/x",
                "/api/recaps/x/frames/..%2f..%2fsecret.txt", "/api/recaps/x/frames/a.png"):
        assert c.get(url).status_code == 404, url


def _rec(samples, events=(), npu=()):
    r = R.Recorder()
    for s in samples:
        r.add_sample(s)
    r.add_events(list(events))
    r.add_npu(list(npu))
    return r


def _sample(t, hp_load, stack_used=0, size_static=0, region="DTCM_HP"):
    mem = {}
    for m in BOARD.memories:
        mem[m.name] = {"static_bytes": 0, "watermark_bytes": None, "size": m.size}
    reg = BOARD.memories[0]
    for m in BOARD.memories:
        if m.name == region:
            reg = m
    mem[reg.name] = {"static_bytes": size_static, "watermark_bytes": size_static + stack_used, "size": reg.size}
    return {"t_virtual_s": t, "cores": {"m55_hp": {"load_pct": hp_load, "mips": 0, "wfi_pct": 100 - hp_load},
                                        "m55_he": {"load_pct": 0.0, "mips": 0, "wfi_pct": 100.0}},
            "memory": mem, "events": []}


def _constats(rec, images):
    return R.analyze(rec, BOARD, images)["constats"]


def test_regles_constats():
    reg = next(m for m in BOARD.memories if m.name == "DTCM_HP") if any(m.name == "DTCM_HP" for m in BOARD.memories) \
        else BOARD.memories[0]
    imgs = {"m55_hp": "a.elf"}
    # pile > 90 % -> bloquant
    r = _rec([_sample(i + 1, 50, int(reg.size * 0.95), 0, reg.name) for i in range(6)])
    c = _constats(r, imgs)
    assert any(k["niveau"] == "bloquant" and k["sujet"] == f"pile:{reg.name}" for k in c)
    # cœur saturé en continu -> améliorable
    r = _rec([_sample(i + 1, 99.0) for i in range(8)])
    c = _constats(r, imgs)
    assert any(k["niveau"] == "ameliorable" and k["sujet"] == "coeur:m55_hp" for k in c)
    # cœur sans image + image inactive -> non utilisé
    assert any(k["niveau"] == "non_utilise" and k["sujet"] == "coeur:m55_he" for k in c)
    r = _rec([_sample(i + 1, 0.0) for i in range(8)])
    assert any(k["niveau"] == "non_utilise" and k["sujet"] == "coeur:m55_hp" for k in _constats(r, imgs))
    # fault -> bloquant ; NPU : jobs -> available
    r = _rec([_sample(1, 10)], events=[{"t": 1, "kind": "fault", "core": "m55_hp", "detail": "HardFault"}],
             npu=[{"core": "m55_hp", "t_start": 0.1, "t_end": 0.3}])
    s = R.analyze(r, BOARD, imgs)
    assert any(k["niveau"] == "bloquant" and k["sujet"].startswith("fault") for k in s["constats"])
    assert s["npu"]["available"] and s["npu"]["cores"]["m55_hp"]["jobs"] == 1
    assert "busy_pct" not in s["npu"]["cores"]["m55_hp"]
    # sain : pas de constat bloquant
    r = _rec([_sample(i + 1, 40) for i in range(8)])
    assert not [k for k in _constats(r, imgs) if k["niveau"] == "bloquant"]


def test_enregistreur_frames_changement():
    class S:
        def __init__(self): self.d = b"\x00\x00" * 4
        def framebuffer(self): return {"width": 2, "height": 2, "format": "RGB565", "pitch": 4, "data": self.d}
    s, r = S(), R.Recorder()
    assert r.maybe_frame(s, 1.0) and not r.maybe_frame(s, 2.0)  # inchangé : pas de nouvelle image
    s.d = b"\xff\xff" * 4
    assert r.maybe_frame(s, 3.0) and len(r.frames) == 2
    r.add_sample({"t_virtual_s": 5.0, "cores": {}, "memory": {}, "events": []})
    r.add_sample({"t_virtual_s": 1.0, "cores": {}, "memory": {}, "events": []})  # temps qui recule : reset
    assert len(r.samples) == 1 and not r.frames


def _jobs(n, core="m55_he"):
    return [{"core": core, "t_start": 1.0 + i, "t_end": 1.0 + i, "ok": True, "ops": 100 + 100 * (i % 2),
             "real_ms": 10.0 + 10 * (i % 2), "cycles_placeholder": 1, "duree_virtuelle_fidele": False}
            for i in range(n)]


def test_npu_bilan_sans_part_occupee_ni_non_utilise():
    imgs = {"m55_hp": "a.elf", "m55_he": "b.elf"}
    r = _rec([_sample(i + 1, 40) for i in range(10)], npu=_jobs(4))  # jobs sur HE uniquement
    s = R.analyze(r, BOARD, imgs)
    n = s["npu"]
    assert n["available"] and n["jobs"] == 4 and n["duree_virtuelle_fidele"] is False
    assert n["jobs_per_virtual_s"] == 0.4 and n["ops_mean"] == 150.0 and n["worker_real_ms_mean"] == 15.0
    assert "busy_pct" not in n and all("busy_pct" not in c and "busy_s" not in c for c in n["cores"].values())
    assert not [k for k in s["constats"] if k["sujet"].startswith("npu")]  # même pour HP sans job


def test_npu_zero_job_seulement_si_source_suit_les_jobs():
    imgs = {"m55_hp": "a.elf"}
    r = _rec([_sample(i + 1, 40) for i in range(6)])
    assert R.analyze(r, BOARD, imgs)["npu"]["available"] is False
    assert not [k for k in R.analyze(r, BOARD, imgs)["constats"] if k["sujet"].startswith("npu")]
    r.npu_tracked = True
    s = R.analyze(r, BOARD, imgs)
    assert s["npu"]["available"] and s["npu"]["jobs"] == 0
    k = [k for k in s["constats"] if k["sujet"] == "npu:m55_hp"]
    assert k and k[0]["niveau"] == "non_utilise" and k[0]["unite"] == "jobs"


def test_unites_et_regroupement_regions():
    imgs = {"m55_hp": "a.elf", "m55_he": "b.elf"}
    r = _rec([_sample(i + 1, 99.0) for i in range(8)], events=[{"t": 2, "kind": "unmapped", "detail": "0x1"}])
    c = _constats(r, imgs)
    assert all("unite" in k and isinstance(k["valeur"], (int, float, type(None))) for k in c)
    assert next(k for k in c if k["sujet"] == "coeur:m55_hp")["unite"] == "%"
    assert next(k for k in c if k["sujet"] == "acces_non_mappes")["unite"] == "acces"
    grp = [k for k in c if k["niveau"] == "non_utilise" and k["sujet"].startswith("memoire")]
    assert len(grp) == 1 and grp[0]["unite"] == "regions" and grp[0]["valeur"] == len(grp[0]["regions"]) >= 2
    assert all(n in grp[0]["detail"] for n in grp[0]["regions"])
    assert grp[0]["detail"].startswith(f"{len(grp[0]['regions'])} régions jamais utilisées : ")


def test_pile_alias_non_dupliquee_et_taille_reelle():
    alias = next(m for m in BOARD.memories if m.alias_of)
    orig = next(m for m in BOARD.memories if m.name == alias.alias_of)
    s = _sample(1, 10)
    for m in (orig, alias):
        s["memory"][m.name] = {"static_bytes": 0, "watermark_bytes": 960, "size": m.size, "stack_size_bytes": 4096}
    st = R.analyze(_rec([s, _sample(2, 10)]), BOARD, {"m55_hp": "a.elf"})["stack"]
    assert alias.name not in st
    assert st[orig.name]["available_bytes"] == 4096 and st[orig.name]["watermark_bytes"] == 960
