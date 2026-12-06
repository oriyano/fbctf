import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from atlas.app import create_app
from atlas.config import Event, load_event
from atlas.blueprints import Blueprint, load_library

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "events" / "demo"
ADMIN = "a" * 32


@pytest.fixture
def client(tmp_path, monkeypatch):
    app = create_app(str(DEMO), str(tmp_path / "t.db"), ADMIN)
    c = TestClient(app)
    # make mock VMs boot instantly
    app_state_game(c).driver.options["boot_seconds"] = 0
    return c


def app_state_game(c):
    return c.app.state.atlas["game"]


def var(c, pid, loc, machine, name):
    g = app_state_game(c)
    l = g.event.location(loc)
    m = [x for x in l.machines if x.id == machine][0]
    return g.machine_vars(pid, l, m)[name]


def clear_field_office(c, h, pid):
    c.post("/api/locations/field-office/launch", headers=h)
    port = var(c, pid, "field-office", "intake-web", "http_port")
    flag = var(c, pid, "field-office", "intake-web", "web_flag")
    for i, v in [("ports", port), ("server", "nginx"), ("webroot-flag", flag)]:
        assert submit(c, h, "field-office", "intake-web", i, v).json()["correct"], i


def player(c, name):
    t = c.post("/api/register", json={"name": name}).json()["token"]
    return {"Authorization": f"Bearer {t}"}


def submit(c, h, loc, m, i, v):
    r = c.post(f"/api/locations/{loc}/submit", headers=h, json={"machine": m, "item": i, "value": v})
    return r


def test_demo_pack_validates():
    e, _ = load_event(DEMO)
    assert len(e.locations) == 5


def test_map_is_earth_with_switchable_layers(client):
    h = player(client, "alice")
    m = client.get("/api/event", headers=h).json()["map"]
    assert [l["id"] for l in m["layers"]] == ["street", "topo", "satellite"]
    assert m["terrain"]["encoding"] == "terrarium" and m["default_3d"] is True
    with pytest.raises(ValueError, match="lat, lon"):
        Event.model_validate({"id": "x", "title": "x", "locations": [
            {"id": "a", "name": "a", "position": [200, 0], "title": "a", "briefing": "", "machines": []}]})


def test_unlock_cycle_rejected():
    with pytest.raises(ValueError):
        Event.model_validate({"id": "x", "title": "x", "locations": [
                                  {"id": "a", "name": "a", "position": [0, 0], "title": "a", "briefing": "",
                                   "unlock_after": ["b"], "machines": []},
                                  {"id": "b", "name": "b", "position": [0, 0], "title": "b", "briefing": "",
                                   "unlock_after": ["a"], "machines": []}]})


def test_core_loop(client):
    h = player(client, "alice")
    ev = client.get("/api/event", headers=h).json()
    states = {l["id"]: l["state"] for l in ev["locations"]}
    assert states["field-office"] == "available" and states["harbour"] == "locked"

    # locked location: no briefing, cannot launch
    assert client.get("/api/locations/harbour", headers=h).json()["briefing"] is None
    assert client.post("/api/locations/harbour/launch", headers=h).status_code == 403

    r = client.post("/api/locations/field-office/launch", headers=h).json()
    assert r["status"] in ("starting", "running")
    loc = client.get("/api/locations/field-office", headers=h).json()
    assert loc["instance"]["status"] == "running"
    assert loc["instance"]["machines"]["intake-web"]["ip"].startswith("10.200.")
    kali = client.get("/api/me", headers=h).json()["kali"]
    assert kali["status"] == "running" and kali["network"] == "10.200.1.0/24"

    # checklist ordering
    assert submit(client, h, "field-office", "intake-web", "server", "nginx").status_code == 409
    port = var(client, 1, "field-office", "intake-web", "http_port")
    assert submit(client, h, "field-office", "intake-web", "ports", "80").json()["correct"] is False
    r = submit(client, h, "field-office", "intake-web", "ports", f" {port} ").json()
    assert r["correct"] and r["rank"] == 1 and r["bonus"] == 30
    r = submit(client, h, "field-office", "intake-web", "server", "NGINX").json()
    assert r["correct"]
    r = submit(client, h, "field-office", "intake-web", "webroot-flag",
               var(client, 1, "field-office", "intake-web", "web_flag")).json()
    assert r["location_completed"] and r["completion_bonus"] == 100
    assert set(r["unlocked"]) == {"harbour", "savings-bank", "skyport"}
    # 25+25+50 items, 3x30 first blood, 100 completion
    assert r["score"]["total"] == 100 + 90 + 100

    # resubmitting never double-scores
    r = submit(client, h, "field-office", "intake-web", "ports", port).json()
    assert r.get("already") and r["score"]["total"] == 290


def test_first_blood_decay_and_hints(client):
    a, b = player(client, "alice"), player(client, "bob")
    for h in (a, b):
        client.post("/api/locations/field-office/launch", headers=h)
    port = var(client, 1, "field-office", "intake-web", "http_port")
    assert submit(client, a, "field-office", "intake-web", "ports", port).json()["bonus"] == 30
    r = client.post("/api/locations/field-office/hint", headers=b,
                    json={"machine": "intake-web", "item": "ports", "index": 0}).json()
    assert r["cost"] == 5 and "65535" in r["text"]
    r = submit(client, b, "field-office", "intake-web", "ports", port).json()
    assert r["bonus"] == 20 and r["score"]["total"] == 25 + 20 - 5
    board = client.get("/api/leaderboard").json()
    assert [x["player"] for x in board] == ["alice", "bob"]


def test_blueprint_flags_are_per_player_and_manual_review(client):
    a, b = player(client, "alice"), player(client, "bob")
    clear_field_office(client, a, 1)
    clear_field_office(client, b, 2)
    for h in (a, b):
        assert client.post("/api/locations/harbour/launch", headers=h).status_code == 200
    fa = var(client, 1, "harbour", "harbour-ssh", "user_flag")
    fb = var(client, 2, "harbour", "harbour-ssh", "user_flag")
    assert fa != fb and fa.startswith("flag{")
    # event-scoped vars (baked into the image) are the same for everyone
    assert var(client, 1, "harbour", "harbour-ssh", "ssh_port") == var(client, 2, "harbour", "harbour-ssh", "ssh_port")
    port = var(client, 1, "harbour", "harbour-ssh", "ssh_port")
    for i, v in [("ssh-port", port), ("ssh-impl", "Erlang/OTP"), ("cve", "cve-2025-32433")]:
        assert submit(client, a, "harbour", "harbour-ssh", i, v).json()["correct"], i
    assert submit(client, a, "harbour", "harbour-ssh", "user-flag", fb).json()["correct"] is False
    assert submit(client, a, "harbour", "harbour-ssh", "user-flag", fa).json()["correct"]
    r = submit(client, a, "harbour", "harbour-ssh", "root-flag",
               var(client, 1, "harbour", "harbour-ssh", "root_flag")).json()
    assert r["location_completed"]  # the manual report is optional

    # manual evidence goes to a judge
    r = submit(client, a, "harbour", "harbour-ssh", "report", "patch OTP; remove sudo on vim").json()
    assert r["pending_review"]
    assert client.get("/api/admin/evidence", headers={"Authorization": "Bearer nope"}).status_code == 403
    ev = client.get("/api/admin/evidence", headers={"Authorization": f"Bearer {ADMIN}"}).json()
    assert len(ev) == 1
    before = client.get("/api/me", headers=a).json()["score"]["total"]
    client.post(f"/api/admin/evidence/{ev[0]['id']}", json={"approve": True},
                headers={"Authorization": f"Bearer {ADMIN}"})
    assert client.get("/api/me", headers=a).json()["score"]["total"] == before + 50 + 30


def test_active_limit_and_stop(client):
    h = player(client, "alice")
    clear_field_office(client, h, 1)
    assert client.post("/api/locations/harbour/launch", headers=h).status_code == 200
    r = client.post("/api/locations/skyport/launch", headers=h)
    assert r.status_code == 409  # limit is 2 running locations
    client.post("/api/locations/field-office/stop", headers=h)
    assert client.post("/api/locations/skyport/launch", headers=h).status_code == 200


def test_assets_do_not_leak_pack_yaml(client):
    assert client.get("/event-assets/event.yaml").status_code == 404
    assert client.get("/event-assets/locations/01-field-office.yaml").status_code == 404
    assert client.get("/event-assets/../atlas/app.py").status_code == 404


def test_blueprint_rendering_is_injection_safe():
    lib = load_library()
    bp = Blueprint.model_validate({
        "id": "t", "vars": {"evil": {"value": "x'; rm -rf / #"}, "f": {"flag": {}}},
        "steps": [{"use": "flag-file", "with": {"file_path": "/tmp/{{evil}}", "value": "{{f}}"}}]})
    bp.validate_against(lib)
    assert bp.phase(bp.steps[0]) == "launch"       # uses a per-player var
    script = bp.render("launch", lib, bp.event_vars("e") | bp.player_vars())
    assert "export FILE_PATH='/tmp/x'\"'\"'; rm -rf / #'" in script
    assert bp.render("build", lib, bp.event_vars("e")).count("step") == 0


def test_blueprint_errors_are_caught():
    lib = load_library()
    with pytest.raises(ValueError, match="unknown component"):
        Blueprint.model_validate({"id": "t", "steps": [{"use": "nope"}]}).validate_against(lib)
    with pytest.raises(ValueError, match="undefined var"):
        Blueprint.model_validate({"id": "t", "steps": [{"use": "flag-file", "with": {
            "file_path": "/x", "value": "{{missing}}"}}]}).validate_against(lib)
    with pytest.raises(ValueError, match="needs input"):
        Blueprint.model_validate({"id": "t", "steps": [{"use": "flag-file"}]}).validate_against(lib)
