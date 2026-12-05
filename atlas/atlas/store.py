"""Runtime state (players, VMs, solves) in SQLite. Content lives in the event pack.

Uniqueness that matters for scoring is enforced by the database, not by locks:
a second submission of the same item by the same player cannot insert a second
solve row (fbctf only guarded this with flock and could double-score).
"""
from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
from typing import Any, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS players (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  token TEXT NOT NULL UNIQUE,
  is_admin INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL
);
-- the one persistent Kali client per player
CREATE TABLE IF NOT EXISTS kali (
  player_id INTEGER PRIMARY KEY REFERENCES players(id),
  ref TEXT, status TEXT NOT NULL, address TEXT, console_url TEXT,
  network TEXT, updated REAL NOT NULL
);
-- one row per (player, location): the launched target(s) for that location
CREATE TABLE IF NOT EXISTS instances (
  player_id INTEGER NOT NULL REFERENCES players(id),
  location_id TEXT NOT NULL,
  status TEXT NOT NULL,          -- starting | running | stopped | destroyed | error
  data TEXT NOT NULL,            -- json: {machine_id: {ref, status, ip, vars: {player-scoped blueprint vars}}}
  resets INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL, updated REAL NOT NULL, expires REAL,
  PRIMARY KEY (player_id, location_id)
);
CREATE TABLE IF NOT EXISTS solves (
  player_id INTEGER NOT NULL REFERENCES players(id),
  machine_id TEXT NOT NULL, item_id TEXT NOT NULL,
  base INTEGER NOT NULL, bonus INTEGER NOT NULL, ts REAL NOT NULL,
  PRIMARY KEY (player_id, machine_id, item_id)
);
CREATE TABLE IF NOT EXISTS attempts (
  id INTEGER PRIMARY KEY, player_id INTEGER NOT NULL,
  machine_id TEXT NOT NULL, item_id TEXT NOT NULL,
  correct INTEGER NOT NULL, ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS hints (
  player_id INTEGER NOT NULL, machine_id TEXT NOT NULL, item_id TEXT NOT NULL,
  idx INTEGER NOT NULL, cost INTEGER NOT NULL, ts REAL NOT NULL,
  PRIMARY KEY (player_id, machine_id, item_id, idx)
);
CREATE TABLE IF NOT EXISTS evidence (
  id INTEGER PRIMARY KEY, player_id INTEGER NOT NULL,
  machine_id TEXT NOT NULL, item_id TEXT NOT NULL,
  text TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS completions (
  player_id INTEGER NOT NULL, location_id TEXT NOT NULL,
  points INTEGER NOT NULL, ts REAL NOT NULL,
  PRIMARY KEY (player_id, location_id)
);
"""


class Store:
    def __init__(self, path: str = ":memory:"):
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        self.lock = threading.RLock()

    def q(self, sql: str, *args) -> list[sqlite3.Row]:
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def one(self, sql: str, *args) -> Optional[sqlite3.Row]:
        r = self.q(sql, *args)
        return r[0] if r else None

    def tx(self):
        """Use as `with store.tx():` for an atomic group of writes."""
        store = self

        class _Tx:
            def __enter__(self):
                store.lock.acquire()
                store.db.execute("BEGIN IMMEDIATE")

            def __exit__(self, et, *_):
                store.db.execute("ROLLBACK" if et else "COMMIT")
                store.lock.release()
        return _Tx()

    # players
    def add_player(self, name: str, is_admin: bool = False) -> sqlite3.Row:
        token = secrets.token_urlsafe(24)
        self.q("INSERT INTO players(name, token, is_admin, created) VALUES (?,?,?,?)",
               name, token, int(is_admin), time.time())
        return self.one("SELECT * FROM players WHERE name=?", name)

    def player_by_token(self, token: str):
        return self.one("SELECT * FROM players WHERE token=?", token)

    # kali
    def set_kali(self, pid: int, **kw):
        cur = self.one("SELECT * FROM kali WHERE player_id=?", pid)
        row = dict(cur) if cur else {"player_id": pid, "ref": None, "status": "none",
                                     "address": None, "console_url": None, "network": None}
        row.update(kw, updated=time.time())
        with self.lock:
            self.db.execute(
                "INSERT OR REPLACE INTO kali(player_id, ref, status, address, console_url, network, updated)"
                " VALUES (:player_id,:ref,:status,:address,:console_url,:network,:updated)", row)

    def kali(self, pid: int):
        return self.one("SELECT * FROM kali WHERE player_id=?", pid)

    # instances
    def instance(self, pid: int, lid: str) -> Optional[dict[str, Any]]:
        r = self.one("SELECT * FROM instances WHERE player_id=? AND location_id=?", pid, lid)
        if not r:
            return None
        d = dict(r)
        d["data"] = json.loads(d["data"])
        return d

    def save_instance(self, pid: int, lid: str, status: str, data: dict,
                      expires: Optional[float] = None, reset: bool = False):
        now = time.time()
        with self.lock:
            self.db.execute(
                "INSERT INTO instances(player_id, location_id, status, data, created, updated, expires)"
                " VALUES (?,?,?,?,?,?,?) ON CONFLICT(player_id, location_id) DO UPDATE SET"
                " status=excluded.status, data=excluded.data, updated=excluded.updated,"
                " expires=COALESCE(excluded.expires, instances.expires),"
                " resets=instances.resets + ?",
                (pid, lid, status, json.dumps(data), now, now, expires, int(reset)))

    def active_instances(self, pid: int) -> list[dict]:
        return [dict(r) for r in self.q(
            "SELECT * FROM instances WHERE player_id=? AND status IN ('starting','running')", pid)]
