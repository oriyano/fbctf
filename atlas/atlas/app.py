"""HTTP API and static web client.

Run:  ATLAS_EVENT=events/demo ATLAS_ADMIN_TOKEN=... uvicorn atlas.app:app
"""
from __future__ import annotations

import html
import os
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import load_event
from .drivers.base import make_driver
from .game import Game, GameError
from .store import Store

WEB = Path(__file__).resolve().parent.parent / "web"


class Submit(BaseModel):
    machine: str
    item: str
    value: str = Field(max_length=4000)


class HintReq(BaseModel):
    machine: str
    item: str
    index: int


class Register(BaseModel):
    name: str = Field(min_length=2, max_length=32, pattern=r"^[A-Za-z0-9_.-]+$")


class Review(BaseModel):
    approve: bool


def create_app(event_dir: Optional[str] = None, db: Optional[str] = None,
               admin_token: Optional[str] = None) -> FastAPI:
    event_dir = event_dir or os.environ.get("ATLAS_EVENT", "events/demo")
    db = db or os.environ.get("ATLAS_DB", "atlas.db")
    admin_token = admin_token if admin_token is not None else os.environ.get("ATLAS_ADMIN_TOKEN", "")

    app = FastAPI(title="Atlas Range")
    state: dict = {}
    app.state.atlas = state  # tests and admin tooling reach the live game here

    def load():
        event, root = load_event(event_dir)
        state["event"], state["root"] = event, root
        state["game"] = Game(event, state.get("store") or Store(db), make_driver(event))
        state["store"] = state["game"].store

    load()

    @app.exception_handler(GameError)
    async def _ge(_: Request, e: GameError):
        return JSONResponse({"detail": str(e)}, status_code=e.code)

    def game() -> Game:
        return state["game"]

    def player(authorization: str = Header("")):
        token = authorization.removeprefix("Bearer ").strip()
        p = state["store"].player_by_token(token) if token else None
        if not p:
            raise HTTPException(401, "sign in first")
        return p

    def admin(authorization: str = Header("")):
        token = authorization.removeprefix("Bearer ").strip()
        if not admin_token or len(admin_token) < 16 or token != admin_token:
            raise HTTPException(403, "admin only")
        return True

    # --- players ------------------------------------------------------------
    @app.post("/api/register")
    def register(r: Register):
        if state["store"].one("SELECT 1 FROM players WHERE name=?", r.name):
            raise HTTPException(409, "that name is taken")
        p = state["store"].add_player(r.name)
        return {"name": p["name"], "token": p["token"]}

    @app.get("/api/me")
    async def me(p=Depends(player), g: Game = Depends(game)):
        k = g.store.kali(p["id"])
        return {"name": p["name"], "score": g.score(p["id"]),
                "kali": dict(k) if k else None,
                "network": g.driver.range_net(p["id"]).cidr}

    @app.post("/api/kali")
    async def kali(p=Depends(player), g: Game = Depends(game)):
        return await g.kali(p["id"])

    # --- map and locations --------------------------------------------------
    @app.get("/api/event")
    def event(p=Depends(player), g: Game = Depends(game)):
        e = g.event
        return {"id": e.id, "title": e.title, "subtitle": e.subtitle,
                "map": e.map.model_dump() | ({"image": f"/event-assets/{e.map.image}"}
                                             if e.map.type == "image" else {}),
                "limits": e.limits.model_dump(),
                "locations": [{"id": l.id, "name": l.name, "position": l.position,
                               "title": l.title, "difficulty": l.difficulty, "tags": l.tags,
                               "unlock_after": l.unlock_after,
                               "points": sum(i.points for m in l.machines for i in m.checklist),
                               "state": g.location_state(p["id"], l)} for l in e.locations]}

    @app.get("/api/locations/{lid}")
    async def location(lid: str, p=Depends(player), g: Game = Depends(game)):
        loc = g._loc(lid)
        locked = not g.is_unlocked(p["id"], loc)
        return {"id": loc.id, "name": loc.name, "title": loc.title, "difficulty": loc.difficulty,
                "tags": loc.tags, "state": g.location_state(p["id"], loc),
                "unlock_after": [g.event.location(x).name for x in loc.unlock_after],
                "briefing": None if locked else loc.briefing,
                "machines": [] if locked else g.checklist(p["id"], loc),
                "instance": await g.instance(p["id"], lid)}

    @app.post("/api/locations/{lid}/launch")
    async def launch(lid: str, p=Depends(player), g: Game = Depends(game)):
        return await g.launch(p["id"], lid)

    @app.post("/api/locations/{lid}/reset")
    async def reset(lid: str, p=Depends(player), g: Game = Depends(game)):
        return await g.reset(p["id"], lid)

    @app.post("/api/locations/{lid}/stop")
    async def stop(lid: str, p=Depends(player), g: Game = Depends(game)):
        await g.stop(p["id"], lid)
        return {"ok": True}

    @app.post("/api/locations/{lid}/submit")
    def submit(lid: str, s: Submit, p=Depends(player), g: Game = Depends(game)):
        return g.submit(p["id"], lid, s.machine, s.item, s.value)

    @app.post("/api/locations/{lid}/hint")
    def hint(lid: str, h: HintReq, p=Depends(player), g: Game = Depends(game)):
        return g.take_hint(p["id"], lid, h.machine, h.item, h.index)

    @app.get("/api/leaderboard")
    def leaderboard(g: Game = Depends(game)):
        return g.leaderboard()

    # --- admin --------------------------------------------------------------
    @app.get("/api/admin/evidence")
    def evidence(_=Depends(admin), g: Game = Depends(game)):
        return [dict(r) | {"player": g.store.one("SELECT name FROM players WHERE id=?", r["player_id"])["name"]}
                for r in g.store.q("SELECT * FROM evidence WHERE status='pending' ORDER BY ts")]

    @app.post("/api/admin/evidence/{eid}")
    def review(eid: int, r: Review, _=Depends(admin), g: Game = Depends(game)):
        return g.review(eid, r.approve)

    @app.post("/api/admin/reload")
    def reload(_=Depends(admin)):
        """Re-read the event pack (edit YAML, reload, no restart)."""
        load()
        return {"locations": len(state["event"].locations)}

    # --- assets and web client ----------------------------------------------
    @app.get("/event-assets/{path:path}")
    def asset(path: str):
        root = state["root"].resolve()
        f = (root / path).resolve()
        if root not in f.parents or not f.is_file() or f.name.endswith((".yaml", ".yml")):
            raise HTTPException(404)
        return FileResponse(f)

    @app.get("/mock-console", response_class=HTMLResponse)
    def mock_console(player: int = 0):
        net = state["game"].driver.range_net(player)
        return f"""<!doctype html><title>Kali (mock)</title><body style="background:#111;color:#4ade80;
font:14px monospace;padding:24px"><pre>Mock Kali console for player {html.escape(str(player))}
Range network {html.escape(net.cidr)}  (VLAN {net.vlan})
kali@kali:~$ ip -br a
eth0  UP  {html.escape(net.host(10))}/24
kali@kali:~$ _

With the incus driver this is the player's real Kali desktop (noVNC),
proxied by the platform after it checks the player's session.</pre></body>"""

    app.mount("/", StaticFiles(directory=WEB, html=True), name="web")
    return app


app = create_app() if os.environ.get("ATLAS_EVENT") else None
