"""Event pack: the customisable content of an event, loaded from YAML.

An event pack is a directory:

    events/<id>/
      event.yaml            # title, map, scoring, kali, orchestrator, limits
      locations/*.yaml      # one file per location: briefing, machines, checklists

Everything a player sees (map, pins, briefings, machines, checklist items,
points, hints, unlock order) comes from these files, so a new event is a new
directory, not a code change.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Literal, Optional, Union

import yaml
from pydantic import BaseModel, Field, model_validator

ID = r"^[a-z0-9][a-z0-9_-]*$"


class Strict(BaseModel):
    model_config = {"extra": "forbid"}


# --- map ---------------------------------------------------------------------
# A real Earth map from GIS data, with switchable base layers (street,
# topographic, satellite) and a 3D globe with terrain. Locations are [lat, lon].
# Defaults use open data that needs no API key; for an event, point the URLs at
# a provider you have terms with, or at tiles you host yourself (an isolated
# range may have no internet: see docs/DESIGN.md, "Map data").

class BaseLayer(Strict):
    id: str = Field(pattern=ID)
    name: str
    tiles: list[str]                 # XYZ raster tile URL templates
    attribution: str
    max_zoom: int = 18
    tile_size: int = 256


class Terrain(Strict):
    """Elevation tiles for the 3D view (raster-dem)."""
    tiles: list[str] = ["https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"]
    encoding: Literal["terrarium", "mapbox"] = "terrarium"
    attribution: str = "Terrain: Mapzen / AWS Open Data (SRTM, GMTED, ETOPO1 and others)"
    max_zoom: int = 15
    exaggeration: float = 1.5


DEFAULT_LAYERS = [
    BaseLayer(id="street", name="Street",
              tiles=["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
              attribution="&copy; OpenStreetMap contributors", max_zoom=19),
    BaseLayer(id="topo", name="Topographic",
              tiles=["https://a.tile.opentopomap.org/{z}/{x}/{y}.png",
                     "https://b.tile.opentopomap.org/{z}/{x}/{y}.png",
                     "https://c.tile.opentopomap.org/{z}/{x}/{y}.png"],
              attribution="&copy; OpenStreetMap contributors, SRTM | style &copy; OpenTopoMap (CC-BY-SA)",
              max_zoom=17),
    BaseLayer(id="satellite", name="Satellite",
              tiles=["https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless_3857/default/g/{z}/{y}/{x}.jpg"],
              attribution="Sentinel-2 cloudless 2016 by EOX IT Services GmbH "
                          "(contains modified Copernicus Sentinel data 2016), CC BY 4.0",
              max_zoom=14),
]


class EarthMap(Strict):
    center: tuple[float, float] = (25.0, 10.0)   # [lat, lon]
    zoom: float = 1.6
    pitch: float = 0
    bearing: float = 0
    default_layer: str = "satellite"
    default_3d: bool = True                      # open on the 3D globe
    layers: list[BaseLayer] = DEFAULT_LAYERS
    terrain: Optional[Terrain] = Terrain()       # null disables the 3D terrain

    @model_validator(mode="after")
    def _default(self):
        ids = [l.id for l in self.layers]
        if len(ids) != len(set(ids)):
            raise ValueError("map layer ids must be unique")
        if self.default_layer not in ids:
            raise ValueError(f"map.default_layer {self.default_layer!r} is not one of {ids}")
        return self


# --- checklist ---------------------------------------------------------------

class Hint(Strict):
    text: str
    cost: int = 0


class Answer(Strict):
    """How an 'answer' item is checked. Exactly one of these."""
    exact: Optional[str] = None
    any_of: Optional[list[str]] = None
    regex: Optional[str] = None
    case_sensitive: bool = False

    @model_validator(mode="after")
    def _one(self):
        if sum(x is not None for x in (self.exact, self.any_of, self.regex)) != 1:
            raise ValueError("answer needs exactly one of exact, any_of, regex")
        if self.regex:
            re.compile(self.regex)
        return self


class FlagSource(Strict):
    """Where a flag's value comes from.

    static:  a fixed string written in the pack (for prebuilt images).
    var:     a variable of the machine's blueprint, usually a per-player
             `flag: {}` var, so every player's flag is different.
    """
    static: Optional[str] = None
    var: Optional[str] = None

    @model_validator(mode="after")
    def _one(self):
        if (self.static is None) == (self.var is None):
            raise ValueError("flag needs exactly one of static, var")
        return self


class ChecklistItem(Strict):
    id: str = Field(pattern=ID)
    title: str
    description: str = ""
    # flag:   player submits a flag found on the target
    # answer: player answers a question (port, version, CVE, password ...)
    # manual: player submits evidence text; an admin approves it
    type: Literal["flag", "answer", "manual"]
    points: int = Field(ge=0)
    question: Optional[str] = None
    answer: Optional[Answer] = None
    flag: Optional[FlagSource] = None
    hints: list[Hint] = []
    required: bool = True          # counts towards "location complete"
    requires: list[str] = []       # item ids (same machine) that must be done first
    category: Optional[str] = None  # e.g. recon, initial-access, privesc, loot

    @model_validator(mode="after")
    def _kind(self):
        if self.type == "flag" and not self.flag:
            raise ValueError(f"{self.id}: flag items need 'flag'")
        if self.type == "answer" and not self.answer:
            raise ValueError(f"{self.id}: answer items need 'answer'")
        return self


# --- machines ----------------------------------------------------------------

class ImageSource(Strict):
    """Launch an existing Incus image as is (anything you built by hand,
    a Windows VM image, an image from another tool)."""
    type: Literal["image"]
    image: str                 # Incus image alias, e.g. atlas-bank-portal or images:debian/12
    vm: bool = False           # full VM instead of a system container
    cores: int = 1
    memory_mb: int = 1024


class BlueprintSource(Strict):
    """Build from an Atlas blueprint (blueprints/<id>.yaml): randomised per
    event at build time and per player at launch. See atlas/blueprints.py."""
    type: Literal["blueprint"]
    blueprint: str


class Machine(Strict):
    id: str = Field(pattern=ID)
    name: str
    os: str = "linux"
    source: Union[ImageSource, BlueprintSource] = Field(discriminator="type")
    checklist: list[ChecklistItem]

    @model_validator(mode="after")
    def _ids(self):
        ids = [i.id for i in self.checklist]
        if len(ids) != len(set(ids)):
            raise ValueError(f"{self.id}: duplicate checklist ids")
        for i in self.checklist:
            for r in i.requires:
                if r not in ids:
                    raise ValueError(f"{self.id}/{i.id}: requires unknown item {r}")
        return self


# --- locations ---------------------------------------------------------------

class Location(Strict):
    id: str = Field(pattern=ID)
    name: str
    position: tuple[float, float]   # [lat, lon], WGS84
    zoom: Optional[float] = None    # how close to fly in when opened
    title: str                  # challenge title shown in the dialog
    briefing: str               # markdown-ish text shown before launch
    difficulty: Literal["easy", "medium", "hard", "insane"] = "medium"
    tags: list[str] = []
    unlock_after: list[str] = []   # location ids that must be completed first
    completion_bonus: Optional[int] = None  # overrides scoring.completion_bonus
    machines: list[Machine]


# --- scoring -----------------------------------------------------------------

class Scoring(Strict):
    """Points for a correct item =
         base points (or dynamic value)
       + first-solver bonus: first_blood_bonus - first_blood_decay * (rank - 1), floor 0
    minus hint costs, wrong-attempt penalties; plus a bonus for completing every
    required item at a location. Same knobs fbctf had (bonus / bonus_dec /
    hint penalty) plus dynamic scoring and completion bonuses."""
    mode: Literal["static", "dynamic"] = "static"
    # dynamic: value falls from base to base*min_ratio as more players solve it
    dynamic_min_ratio: float = Field(0.5, ge=0, le=1)
    dynamic_decay_solves: int = Field(10, ge=1)
    first_blood_bonus: int = 0
    first_blood_decay: int = 0
    completion_bonus: int = 0
    wrong_attempt_penalty: int = 0
    max_attempts_per_item: Optional[int] = None
    allow_negative_total: bool = False


# --- infrastructure ----------------------------------------------------------

class KaliSpec(Strict):
    image: str = "atlas/kali"   # build it from library/blueprints/kali.yaml
    vm: bool = True
    cores: int = 2
    memory_mb: int = 4096


class OrchestratorSpec(Strict):
    driver: Literal["mock", "incus"] = "mock"
    # options passed to the driver (incus remote, storage pool, ...)
    # credentials never live here: drivers read them from environment variables.
    options: dict = {}


class Limits(Strict):
    max_active_locations: int = 2      # targets running at once per player
    target_ttl_minutes: int = 120      # auto-destroy idle targets
    resets_per_location: int = 5


class Event(Strict):
    id: str = Field(pattern=ID)
    title: str
    subtitle: str = ""
    map: EarthMap = EarthMap()
    scoring: Scoring = Scoring()
    kali: KaliSpec = KaliSpec()
    orchestrator: OrchestratorSpec = OrchestratorSpec()
    limits: Limits = Limits()
    locations: list[Location] = []
    blueprints: dict = {}      # id -> Blueprint, filled by load_event

    @model_validator(mode="after")
    def _graph(self):
        ids = [l.id for l in self.locations]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate location ids")
        for l in self.locations:
            lat, lon = l.position
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError(f"{l.id}: position must be [lat, lon] in degrees")
        for l in self.locations:
            for dep in l.unlock_after:
                if dep not in ids:
                    raise ValueError(f"{l.id}: unlock_after unknown location {dep}")
        m = [m.id for l in self.locations for m in l.machines]
        if len(m) != len(set(m)):
            raise ValueError("machine ids must be unique across the event")
        # unlock graph must be acyclic, or some locations can never open
        state: dict[str, int] = {}
        deps = {l.id: l.unlock_after for l in self.locations}

        def visit(n):
            if state.get(n) == 1:
                raise ValueError(f"unlock_after cycle through {n}")
            if state.get(n) == 2:
                return
            state[n] = 1
            for d in deps[n]:
                visit(d)
            state[n] = 2
        for n in deps:
            visit(n)
        return self

    # lookups
    def location(self, lid: str) -> Location:
        for l in self.locations:
            if l.id == lid:
                return l
        raise KeyError(lid)

    def item(self, machine_id: str, item_id: str) -> tuple[Location, Machine, ChecklistItem]:
        for l in self.locations:
            for m in l.machines:
                if m.id == machine_id:
                    for i in m.checklist:
                        if i.id == item_id:
                            return l, m, i
        raise KeyError(f"{machine_id}/{item_id}")


def load_event(path: str | Path) -> tuple[Event, Path]:
    from .blueprints import LIBRARY, load_blueprints, load_library

    root = Path(path)
    data = yaml.safe_load((root / "event.yaml").read_text())
    locs = list(data.pop("locations", []) or [])
    for f in sorted((root / "locations").glob("*.y*ml")):
        locs.append(yaml.safe_load(f.read_text()))
    data["locations"] = locs
    event = Event.model_validate(data)
    lib = load_library()
    event.blueprints = load_blueprints(root, LIBRARY, lib=lib)
    # every blueprint a machine names must exist, and every var it uses too
    for loc in event.locations:
        for m in loc.machines:
            if m.source.type != "blueprint":
                for i in m.checklist:
                    if i.flag and i.flag.var:
                        raise ValueError(f"{m.id}/{i.id}: flag var needs a blueprint machine")
                continue
            bp = event.blueprints.get(m.source.blueprint)
            if not bp:
                raise ValueError(f"{m.id}: no blueprint {m.source.blueprint!r}")
            for i in m.checklist:
                names = [i.flag.var] if i.flag and i.flag.var else []
                if i.answer:
                    for t in [i.answer.exact, *(i.answer.any_of or [])]:
                        names += VAR_RE.findall(t or "")
                for n in names:
                    if n not in bp.vars:
                        raise ValueError(f"{m.id}/{i.id}: blueprint {bp.id} has no var {n!r}")
    return event, root


VAR_RE = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}")
