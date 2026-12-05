"""Blueprints: how a target machine is made. Atlas's replacement for SecGen scenarios.

A blueprint is one small YAML file: a base image, some randomised variables,
and a list of steps. Each step uses a *component* from the library, a folder
with a component.yaml (its inputs) and a plain bash script. No Puppet, no XML,
no module resolution: what you read is what runs.

    # blueprints/intake-web.yaml
    id: intake-web
    base: images:debian/12
    kind: container            # or vm (Windows, kernel exploits)
    vars:
      http_port: {port: [8000, 8999]}      # chosen once per event build
      web_flag:  {flag: {}}                # chosen per player, at launch
    steps:
      - use: nginx-site
        with: {port: "{{http_port}}", autoindex: "true"}
      - use: flag-file
        with: {path: /var/www/html/backup/flag.txt, value: "{{web_flag}}"}

Two phases, decided automatically:
  * build:  steps whose inputs only use event-scoped vars run once, while
            building the Incus image (`atlas build`). Slow work (apt, compiles)
            lives here, so launching is fast.
  * launch: steps that use any player-scoped var (flags, passwords by default)
            run inside the player's fresh instance in seconds, so every player
            gets their own flags without a per-player image build.

Checklist items refer to vars: `flag: {var: web_flag}`, or an answer such as
`exact: "{{http_port}}"`.
"""
from __future__ import annotations

import hashlib
import random
import re
import shlex
from pathlib import Path
from typing import Literal, Optional

import yaml
from pydantic import BaseModel, Field, model_validator

LIBRARY = Path(__file__).resolve().parent.parent / "library"
VAR = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}")
NAME = r"^[a-z0-9][a-z0-9_-]*$"

WORDS = ["harbour", "anchor", "tidewater", "lighthouse", "meridian", "compass", "seagull",
         "ferry", "quay", "beacon", "cargo", "dockyard", "starboard", "gangway", "mooring"]


class Strict(BaseModel):
    model_config = {"extra": "forbid"}


# --- variables -----------------------------------------------------------------

class VarSpec(Strict):
    """Exactly one generator. `per` defaults to player for secrets, else event."""
    flag: Optional[dict] = None              # {prefix: "flag"} -> flag{<hex>}
    password: Optional[dict] = None          # {length: 12} or {words: 2}
    pick: Optional[list[str]] = None
    port: Optional[tuple[int, int]] = None
    int_: Optional[tuple[int, int]] = Field(None, alias="int")
    value: Optional[str] = None
    per: Optional[Literal["event", "player"]] = None

    model_config = {"extra": "forbid", "populate_by_name": True}

    @model_validator(mode="after")
    def _one(self):
        gens = [self.flag, self.password, self.pick, self.port, self.int_, self.value]
        if sum(g is not None for g in gens) != 1:
            raise ValueError("a var needs exactly one of flag, password, pick, port, int, value")
        return self

    @property
    def scope(self) -> str:
        if self.per:
            return self.per
        return "player" if (self.flag is not None or self.password is not None) else "event"

    def generate(self, rng: random.Random) -> str:
        if self.flag is not None:
            prefix = self.flag.get("prefix", "flag")
            return f"{prefix}{{{''.join(rng.choice('0123456789abcdef') for _ in range(24))}}}"
        if self.password is not None:
            if "words" in self.password:
                return "".join(rng.choice(WORDS) for _ in range(int(self.password["words"]))) + str(rng.randint(10, 99))
            n = int(self.password.get("length", 12))
            alpha = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
            return "".join(rng.choice(alpha) for _ in range(n))
        if self.pick is not None:
            return rng.choice(self.pick)
        if self.port is not None:
            return str(rng.randint(*self.port))
        if self.int_ is not None:
            return str(rng.randint(*self.int_))
        return self.value


# --- components ------------------------------------------------------------------

class InputSpec(Strict):
    description: str = ""
    required: bool = False
    default: Optional[str] = None


class Component(Strict):
    name: str = Field(pattern=NAME)
    description: str
    tags: list[str] = []
    os: list[str] = ["debian", "ubuntu", "kali"]
    inputs: dict[str, InputSpec] = {}
    checks: list[str] = []          # shell commands that must exit 0 after the step
    script: str = ""                # filled from install.sh

    @classmethod
    def load(cls, folder: Path) -> "Component":
        data = yaml.safe_load((folder / "component.yaml").read_text())
        data["script"] = (folder / "install.sh").read_text()
        return cls.model_validate(data)


def load_library(root: Path = LIBRARY) -> dict[str, Component]:
    return {c.name: c for c in (Component.load(d) for d in sorted((root / "components").iterdir())
                                if (d / "component.yaml").exists())}


# --- blueprints --------------------------------------------------------------------

class Step(Strict):
    use: str
    with_: dict[str, str] = Field({}, alias="with")
    model_config = {"extra": "forbid", "populate_by_name": True}


class Blueprint(Strict):
    id: str = Field(pattern=NAME)
    description: str = ""
    base: str = "images:debian/12"
    kind: Literal["container", "vm"] = "container"
    cores: int = 1
    memory_mb: int = 1024
    vars: dict[str, VarSpec] = {}
    steps: list[Step]
    checks: list[str] = []

    def validate_against(self, lib: dict[str, Component]) -> None:
        for n, s in enumerate(self.steps):
            if s.use not in lib:
                raise ValueError(f"{self.id}: step {n + 1} uses unknown component {s.use!r}")
            comp = lib[s.use]
            unknown = set(s.with_) - set(comp.inputs)
            if unknown:
                raise ValueError(f"{self.id}: {s.use} has no input(s) {sorted(unknown)}")
            missing = [k for k, v in comp.inputs.items() if v.required and k not in s.with_]
            if missing:
                raise ValueError(f"{self.id}: {s.use} needs input(s) {missing}")
            for val in s.with_.values():
                for v in VAR.findall(str(val)):
                    if v not in self.vars:
                        raise ValueError(f"{self.id}: {s.use} refers to undefined var {{{{{v}}}}}")
        for c in self.checks:
            for v in VAR.findall(c):
                if v not in self.vars:
                    raise ValueError(f"{self.id}: check refers to undefined var {{{{{v}}}}}")

    def phase(self, step: Step) -> str:
        used = {v for val in step.with_.values() for v in VAR.findall(str(val))}
        return "launch" if any(self.vars[v].scope == "player" for v in used) else "build"

    def image_alias(self, event_id: str) -> str:
        return f"atlas/{event_id}/{self.id}"

    # --- variable resolution -----------------------------------------------------
    def event_vars(self, event_id: str) -> dict[str, str]:
        """Event-scoped vars: deterministic per (event, blueprint), so the image
        built once and the answers checked later always agree."""
        out = {}
        for name, spec in self.vars.items():
            if spec.scope == "event":
                seed = hashlib.sha256(f"{event_id}:{self.id}:{name}".encode()).hexdigest()
                out[name] = spec.generate(random.Random(seed))
        return out

    def player_vars(self) -> dict[str, str]:
        """Player-scoped vars: fresh randomness at every launch (kept in the DB)."""
        rng = random.SystemRandom()
        return {n: s.generate(rng) for n, s in self.vars.items() if s.scope == "player"}

    # --- rendering -----------------------------------------------------------------
    def render(self, phase: str, lib: dict[str, Component], values: dict[str, str]) -> str:
        """A bash script for one phase. Inputs reach each component as
        environment variables (upper-cased input names), shell-quoted: values
        are never pasted into script text, so a var cannot inject commands."""
        out = ["#!/bin/bash", "set -euo pipefail", "export DEBIAN_FRONTEND=noninteractive",
               f"# Atlas blueprint {self.id}: {phase} phase (generated)"]
        for n, step in enumerate(self.steps):
            if self.phase(step) != phase:
                continue
            comp = lib[step.use]
            out.append(f"\n# --- step {n + 1}: {comp.name} ---")
            out.append("(")
            for key, spec in comp.inputs.items():
                raw = step.with_.get(key, spec.default)
                if raw is None:
                    continue
                val = VAR.sub(lambda m: values[m.group(1)], str(raw))
                out.append(f"  export {key.upper()}={shlex.quote(val)}")
            out.append(comp.script.rstrip())
            for chk in comp.checks:
                out.append(f"  ( {chk} ) >/dev/null || {{ echo 'check failed: {comp.name}: "
                           f"{chk.replace(chr(39), '')}' >&2; exit 1; }}")
            out.append(")")
        if phase == "launch" and self.checks:
            # blueprint checks see every var as ATLAS_<NAME>, again never as script text
            out.append("\n# --- blueprint checks ---")
            for k, v in values.items():
                out.append(f"export ATLAS_{k.upper()}={shlex.quote(v)}")
            for n, chk in enumerate(self.checks):
                c = VAR.sub(lambda m: "${ATLAS_" + m.group(1).upper() + "}", chk)
                out.append(f"( {c} ) >/dev/null || {{ echo 'blueprint check {n + 1} failed' >&2; exit 1; }}")
        return "\n".join(out) + "\n"


def load_blueprints(*roots: Path, lib: Optional[dict[str, Component]] = None) -> dict[str, Blueprint]:
    lib = lib if lib is not None else load_library()
    out: dict[str, Blueprint] = {}
    for root in roots:
        d = root / "blueprints"
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.y*ml")):
            bp = Blueprint.model_validate(yaml.safe_load(f.read_text()))
            bp.validate_against(lib)
            out.setdefault(bp.id, bp)   # event pack wins over the shared library
    return out


def render_text(text: str, values: dict[str, str]) -> str:
    """Fill {{var}} in checklist answers; unknown names are left as written."""
    return VAR.sub(lambda m: values.get(m.group(1), m.group(0)), text)


