"""Game rules: unlocks, launches, checklist submissions, hints, scoring."""
from __future__ import annotations

import hmac
import re
import time
from typing import Optional

from .blueprints import load_library, render_text
from .config import ChecklistItem, Event, Location, Machine
from .drivers.base import Driver, LaunchPlan, MachineInfo
from .store import Store


class GameError(Exception):
    def __init__(self, msg: str, code: int = 400):
        super().__init__(msg)
        self.code = code


def _eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


class Game:
    def __init__(self, event: Event, store: Store, driver: Driver):
        self.event, self.store, self.driver = event, store, driver
        self.library = load_library()

    # --- scoring --------------------------------------------------------------
    def item_value(self, mid: str, item: ChecklistItem) -> int:
        """Current base value of an item (dynamic mode falls as solves rise)."""
        s = self.event.scoring
        if s.mode == "static":
            return item.points
        n = self.store.one("SELECT COUNT(*) c FROM solves WHERE machine_id=? AND item_id=?",
                           mid, item.id)["c"]
        lo = item.points * s.dynamic_min_ratio
        frac = min(n, s.dynamic_decay_solves) / s.dynamic_decay_solves
        return int(round(item.points - (item.points - lo) * frac))

    def score(self, pid: int) -> dict:
        s = self.event.scoring
        solves = self.store.q("SELECT machine_id, item_id, base, bonus FROM solves WHERE player_id=?", pid)
        base = 0
        for r in solves:
            if s.mode == "dynamic":
                try:
                    _, _, item = self.event.item(r["machine_id"], r["item_id"])
                    base += self.item_value(r["machine_id"], item)
                except KeyError:
                    base += r["base"]
            else:
                base += r["base"]
        bonus = sum(r["bonus"] for r in solves)
        completion = self.store.one("SELECT COALESCE(SUM(points),0) p FROM completions WHERE player_id=?", pid)["p"]
        hints = self.store.one("SELECT COALESCE(SUM(cost),0) p FROM hints WHERE player_id=?", pid)["p"]
        wrong = self.store.one("SELECT COUNT(*) c FROM attempts WHERE player_id=? AND correct=0", pid)["c"]
        penalty = wrong * s.wrong_attempt_penalty
        total = base + bonus + completion - hints - penalty
        if not s.allow_negative_total:
            total = max(total, 0)
        return {"total": total, "items": base, "first_blood": bonus, "completion": completion,
                "hints": -hints, "penalties": -penalty, "solves": len(solves)}

    def leaderboard(self) -> list[dict]:
        rows = []
        for p in self.store.q("SELECT id, name FROM players WHERE is_admin=0"):
            sc = self.score(p["id"])
            last = self.store.one("SELECT MAX(ts) t FROM solves WHERE player_id=?", p["id"])["t"]
            rows.append({"player": p["name"], **sc, "last_solve": last})
        # ties broken by who got there first
        rows.sort(key=lambda r: (-r["total"], r["last_solve"] or float("inf")))
        for i, r in enumerate(rows):
            r["rank"] = i + 1
        return rows

    # --- progress -------------------------------------------------------------
    def solved(self, pid: int) -> set[tuple[str, str]]:
        return {(r["machine_id"], r["item_id"]) for r in
                self.store.q("SELECT machine_id, item_id FROM solves WHERE player_id=?", pid)}

    def completed_locations(self, pid: int) -> set[str]:
        return {r["location_id"] for r in self.store.q(
            "SELECT location_id FROM completions WHERE player_id=?", pid)}

    def is_unlocked(self, pid: int, loc: Location) -> bool:
        return set(loc.unlock_after) <= self.completed_locations(pid)

    def location_state(self, pid: int, loc: Location) -> str:
        if loc.id in self.completed_locations(pid):
            return "completed"
        if not self.is_unlocked(pid, loc):
            return "locked"
        inst = self.store.instance(pid, loc.id)
        if inst and inst["status"] in ("starting", "running"):
            return "active"
        if any((m.id, i.id) in self.solved(pid) for m in loc.machines for i in m.checklist):
            return "in_progress"
        return "available"

    # --- Kali -----------------------------------------------------------------
    async def kali(self, pid: int) -> dict:
        cur = self.store.kali(pid)
        info = await self.driver.ensure_kali(pid, dict(cur) if cur else None)
        net = self.driver.range_net(pid)
        self.store.set_kali(pid, ref=info.ref, status=info.status, address=info.address,
                            console_url=info.console_url, network=net.cidr)
        return {"status": info.status, "address": info.address,
                "console_url": info.console_url, "network": net.cidr}

    # --- targets --------------------------------------------------------------
    async def launch(self, pid: int, lid: str) -> dict:
        loc = self._loc(lid)
        if not self.is_unlocked(pid, loc):
            raise GameError("this location is still locked", 403)
        inst = self.store.instance(pid, lid)
        if inst and inst["status"] in ("starting", "running"):
            return await self.instance(pid, lid)
        active = [i for i in self.store.active_instances(pid) if i["location_id"] != lid]
        lim = self.event.limits
        if len(active) >= lim.max_active_locations:
            raise GameError(f"you can run {lim.max_active_locations} locations at once;"
                            " stop one first", 409)
        await self.kali(pid)  # the Kali client must exist before targets join its network
        plans, player_vars = self._plans(loc)
        try:
            machines = await self.driver.launch(pid, loc, plans)
        except Exception as e:  # driver errors are shown, not hidden
            self.store.save_instance(pid, lid, "error", {"error": str(e)})
            raise GameError(f"launch failed: {e}", 502)
        data = self._ser(machines)
        for mid, v in player_vars.items():
            data[mid]["vars"] = v
        self.store.save_instance(pid, lid, "starting", data,
                                 expires=time.time() + lim.target_ttl_minutes * 60)
        return await self.instance(pid, lid)

    def _plans(self, loc: Location) -> tuple[list[LaunchPlan], dict[str, dict]]:
        """Turn each machine into a launch plan; draw this player's secrets."""
        plans, pvars = [], {}
        for m in loc.machines:
            src = m.source
            if src.type == "image":
                plans.append(LaunchPlan(m.id, src.image, src.vm, src.cores, src.memory_mb))
                continue
            bp = self.event.blueprints[src.blueprint]
            values = bp.event_vars(self.event.id) | bp.player_vars()
            pvars[m.id] = {k: v for k, v in values.items() if bp.vars[k].scope == "player"}
            plans.append(LaunchPlan(m.id, bp.image_alias(self.event.id), bp.kind == "vm",
                                    bp.cores, bp.memory_mb,
                                    bp.render("launch", self.library, values)))
        return plans, pvars

    def machine_vars(self, pid: int, loc: Location, m: Machine) -> dict[str, str]:
        """Event vars (fixed per event) plus this player's vars from their launch."""
        if m.source.type != "blueprint":
            return {}
        bp = self.event.blueprints[m.source.blueprint]
        inst = self.store.instance(pid, loc.id) or {}
        return bp.event_vars(self.event.id) | (inst.get("data", {}).get(m.id, {}).get("vars") or {})

    async def instance(self, pid: int, lid: str) -> Optional[dict]:
        loc = self._loc(lid)
        inst = self.store.instance(pid, lid)
        if not inst:
            return None
        if inst["status"] in ("starting", "running"):
            if inst["expires"] and time.time() > inst["expires"]:
                await self.stop(pid, lid)
                inst = self.store.instance(pid, lid)
            else:
                st = await self.driver.status(pid, loc, inst["data"])
                overall = "running" if all(m.status == "running" for m in st.values()) else "starting"
                data = self._ser(st)
                for mid in data:  # keep the player's vars alongside fresh status
                    data[mid]["vars"] = inst["data"].get(mid, {}).get("vars")
                self.store.save_instance(pid, lid, overall, data)
                inst = self.store.instance(pid, lid)
        return {"status": inst["status"], "expires": inst["expires"], "resets": inst["resets"],
                "machines": {mid: {"status": d.get("status"), "ip": d.get("ip")}
                             for mid, d in inst["data"].items() if isinstance(d, dict)},
                "error": inst["data"].get("error") if isinstance(inst["data"].get("error"), str) else None}

    async def reset(self, pid: int, lid: str) -> dict:
        loc, inst = self._loc(lid), self.store.instance(pid, lid)
        if not inst or inst["status"] not in ("starting", "running"):
            raise GameError("nothing running at this location", 409)
        if inst["resets"] >= self.event.limits.resets_per_location:
            raise GameError("no resets left for this location", 409)
        await self.driver.reset(pid, loc, inst["data"])
        self.store.save_instance(pid, lid, "starting", inst["data"], reset=True)
        return await self.instance(pid, lid)

    async def stop(self, pid: int, lid: str) -> None:
        loc, inst = self._loc(lid), self.store.instance(pid, lid)
        if inst and inst["status"] in ("starting", "running"):
            await self.driver.destroy(pid, loc, inst["data"])
            # keep the player's vars, so a flag found before stopping still counts
            self.store.save_instance(pid, lid, "destroyed", inst["data"])

    # --- checklist ------------------------------------------------------------
    def checklist(self, pid: int, loc: Location) -> list[dict]:
        done = self.solved(pid)
        used = {(r["machine_id"], r["item_id"], r["idx"]) for r in
                self.store.q("SELECT machine_id, item_id, idx FROM hints WHERE player_id=?", pid)}
        pending = {(r["machine_id"], r["item_id"]) for r in self.store.q(
            "SELECT machine_id, item_id FROM evidence WHERE player_id=? AND status='pending'", pid)}
        out = []
        for m in loc.machines:
            items = []
            for i in m.checklist:
                blocked = [r for r in i.requires if (m.id, r) not in done]
                items.append({
                    "id": i.id, "title": i.title, "description": i.description, "type": i.type,
                    "category": i.category, "question": i.question, "required": i.required,
                    "points": self.item_value(m.id, i), "done": (m.id, i.id) in done,
                    "pending_review": (m.id, i.id) in pending,
                    "blocked_by": blocked,
                    "hints": [{"index": k, "cost": h.cost,
                               "text": h.text if (m.id, i.id, k) in used else None}
                              for k, h in enumerate(i.hints)],
                })
            out.append({"id": m.id, "name": m.name, "os": m.os, "items": items})
        return out

    def _check(self, pid, loc, m, item, value: str) -> bool:
        value = value.strip()
        values = self.machine_vars(pid, loc, m)
        if item.type == "flag":
            if item.flag.static is not None:
                return _eq(value, item.flag.static)
            exp = values.get(item.flag.var)
            if exp is None:
                raise GameError("launch this location first: your flags are generated at launch", 409)
            return _eq(value, exp)
        a = item.answer
        norm = (lambda x: x) if a.case_sensitive else str.lower
        v = norm(value)
        if a.exact is not None:
            return _eq(v, norm(render_text(a.exact, values)))
        if a.any_of is not None:
            return any(_eq(v, norm(render_text(x, values))) for x in a.any_of)
        return re.fullmatch(a.regex, value, 0 if a.case_sensitive else re.I) is not None

    def submit(self, pid: int, lid: str, mid: str, iid: str, value: str) -> dict:
        loc = self._loc(lid)
        m, item = self._machine_item(loc, mid, iid)
        if not self.is_unlocked(pid, loc):
            raise GameError("this location is still locked", 403)
        done = self.solved(pid)
        if (mid, iid) in done:
            return {"correct": True, "already": True, "score": self.score(pid)}
        missing = [r for r in item.requires if (mid, r) not in done]
        if missing:
            raise GameError(f"finish {', '.join(missing)} first", 409)
        s = self.event.scoring
        if s.max_attempts_per_item:
            n = self.store.one("SELECT COUNT(*) c FROM attempts WHERE player_id=? AND machine_id=?"
                               " AND item_id=?", pid, mid, iid)["c"]
            if n >= s.max_attempts_per_item:
                raise GameError("no attempts left for this item", 429)
        if item.type == "manual":
            if not value.strip():
                raise GameError("describe what you did and paste your evidence")
            self.store.q("INSERT INTO evidence(player_id, machine_id, item_id, text, ts) VALUES (?,?,?,?,?)",
                         pid, mid, iid, value.strip(), time.time())
            return {"correct": None, "pending_review": True, "score": self.score(pid)}
        ok = self._check(pid, loc, m, item, value)
        result = {"correct": ok}
        with self.store.tx():
            self.store.db.execute("INSERT INTO attempts(player_id, machine_id, item_id, correct, ts)"
                                  " VALUES (?,?,?,?,?)", (pid, mid, iid, int(ok), time.time()))
            if ok:
                result.update(self._award(pid, loc, mid, item))
        result["score"] = self.score(pid)
        return result

    def _award(self, pid, loc, mid, item) -> dict:
        """Insert the solve (inside the caller's transaction)."""
        s = self.event.scoring
        rank = self.store.db.execute("SELECT COUNT(*) FROM solves WHERE machine_id=? AND item_id=?",
                                     (mid, item.id)).fetchone()[0] + 1
        bonus = max(0, s.first_blood_bonus - s.first_blood_decay * (rank - 1)) if s.first_blood_bonus else 0
        cur = self.store.db.execute(
            "INSERT OR IGNORE INTO solves(player_id, machine_id, item_id, base, bonus, ts) VALUES (?,?,?,?,?,?)",
            (pid, mid, item.id, item.points, bonus, time.time()))
        if cur.rowcount == 0:
            return {"already": True}
        out = {"rank": rank, "bonus": bonus}
        # location completion: every required item on every machine solved
        solved = {(r[0], r[1]) for r in self.store.db.execute(
            "SELECT machine_id, item_id FROM solves WHERE player_id=?", (pid,))}
        if all((m.id, i.id) in solved for m in loc.machines for i in m.checklist if i.required):
            pts = loc.completion_bonus if loc.completion_bonus is not None else s.completion_bonus
            c = self.store.db.execute("INSERT OR IGNORE INTO completions(player_id, location_id, points, ts)"
                                      " VALUES (?,?,?,?)", (pid, loc.id, pts, time.time()))
            if c.rowcount:
                out["location_completed"] = True
                out["completion_bonus"] = pts
                out["unlocked"] = [l.id for l in self.event.locations
                                   if loc.id in l.unlock_after and self.is_unlocked_tx(pid, l)]
        return out

    def is_unlocked_tx(self, pid, l) -> bool:
        done = {r[0] for r in self.store.db.execute(
            "SELECT location_id FROM completions WHERE player_id=?", (pid,))}
        return set(l.unlock_after) <= done

    def review(self, evidence_id: int, approve: bool) -> dict:
        ev = self.store.one("SELECT * FROM evidence WHERE id=?", evidence_id)
        if not ev or ev["status"] != "pending":
            raise GameError("no such pending evidence", 404)
        loc, _, item = self.event.item(ev["machine_id"], ev["item_id"])
        with self.store.tx():
            self.store.db.execute("UPDATE evidence SET status=? WHERE id=?",
                                  ("approved" if approve else "rejected", evidence_id))
            out = self._award(ev["player_id"], loc, ev["machine_id"], item) if approve else {}
        return {"status": "approved" if approve else "rejected", **out}

    def take_hint(self, pid: int, lid: str, mid: str, iid: str, idx: int) -> dict:
        loc = self._loc(lid)
        _, item = self._machine_item(loc, mid, iid)
        if not 0 <= idx < len(item.hints):
            raise GameError("no such hint", 404)
        h = item.hints[idx]
        self.store.q("INSERT OR IGNORE INTO hints(player_id, machine_id, item_id, idx, cost, ts)"
                     " VALUES (?,?,?,?,?,?)", pid, mid, iid, idx, h.cost, time.time())
        return {"text": h.text, "cost": h.cost, "score": self.score(pid)}

    # --- helpers --------------------------------------------------------------
    def _loc(self, lid: str) -> Location:
        try:
            return self.event.location(lid)
        except KeyError:
            raise GameError("no such location", 404)

    def _machine_item(self, loc, mid, iid):
        for m in loc.machines:
            if m.id == mid:
                for i in m.checklist:
                    if i.id == iid:
                        return m, i
        raise GameError("no such checklist item", 404)

    @staticmethod
    def _ser(machines: dict[str, MachineInfo]) -> dict:
        return {k: {"ref": v.ref, "status": v.status, "ip": v.ip}
                for k, v in machines.items()}
