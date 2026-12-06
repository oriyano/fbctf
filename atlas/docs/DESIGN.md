# Atlas Range: design and architecture

A modern successor to fbctf and SecGen. Players pick a location on a real map of the Earth (street, topographic,
satellite, or a 3D globe with terrain), read
that location's challenge, click OK, and the target machine(s) for that
location start on their own isolated network. Each player has one Kali Linux
client for the whole event. Every machine has a checklist of what to pentest,
and a scoring framework turns checklist progress into points. Maps, locations,
challenges, machines, checklists and scoring are all files you edit.

Status: working prototype (`atlas/` in this repo). The game loop, scoring and
blueprint format run and are tested; the Incus driver is written but has not
yet run against a live Incus host.

## 1. What we keep from fbctf and SecGen, and what we drop

| | fbctf | SecGen | Atlas |
|---|---|---|---|
| Map | Fixed SVG world map, countries are levels | none | Real Earth from GIS data: street, topographic and satellite layers, 2D or 3D globe with terrain; pins at any [lat, lon] |
| Challenge | Flag/quiz/"base" level per country | Scenario XML describing VMs | Location = briefing + one or more machines + checklist per machine |
| Targets | none (players bring their own) | Builds VMs with Vagrant + Puppet, 10 to 40 min each | Incus image built once per event; per-player secrets injected at launch, so launch takes seconds |
| Attacker client | none | Optional Kali VM inside each scenario | One persistent Kali per player, on their own range network |
| Scoring | points + first-solver bonus decay + hint penalty | flags only (CTFd export) | fbctf's knobs plus dynamic value, location completion bonus, attempt limits, judged evidence |
| Randomisation | none | Rich, via generators and module selection | Typed variables per blueprint: event-wide or per player |
| Authoring | Admin UI, DB rows | XML + Puppet + Ruby generators | Plain YAML + short bash components |
| Stack | HHVM/Hack, MySQL, memcached (EOL since 2018) | Ruby, Vagrant, Puppet | Python (FastAPI), SQLite/Postgres, MapLibre GL JS, Incus |

Ideas carried over on purpose: fbctf's first-solver bonus and decay, hint
penalties, and per-team views; SecGen's per-build randomised flags, reusable
building blocks with typed inputs, post-build checks run through the
hypervisor (no network path into the guest needed), and per-deployment network
isolation. Dropped on purpose: SecGen's module resolution and XML (powerful but
hard to read), Puppet (slow, hard to debug), Vagrant (not needed with an API
hypervisor); fbctf's whole runtime (end of life).

## 2. Architecture

```
 Browser (player)                         Browser (admin / author)
   map, dialog, checklist, Kali console      reload pack, judge evidence
        │ HTTPS                                    │
 ┌──────▼──────────────────────────────────────────▼───────┐
 │ Atlas platform (FastAPI)                                 │
 │  event pack loader ─ game rules ─ scoring ─ console proxy │
 │  SQLite (dev) / Postgres (prod): players, Kali, instances,│
 │  solves, attempts, hints, evidence, completions           │
 │  driver interface ── mock | incus                         │
 └──────────────┬───────────────────────────────────────────┘
                │ incus client (TLS cert), never player-reachable
 ┌──────────────▼───────────────────────────────────────────┐
 │ Incus host / cluster                                      │
 │  project atlas-p1: network atlas-p1 (10.200.1.0/24)       │
 │     kali (VM)  harbour-ssh (ct)  intake-web (ct)          │
 │  project atlas-p2: network atlas-p2 (10.200.2.0/24) ...   │
 │  images: atlas/<event>/<blueprint>, atlas/kali            │
 └──────────────────────────────────────────────────────────┘
```

Code map (`atlas/`):

| File | Role |
|---|---|
| `atlas/config.py` | Event pack schema (pydantic) and loader, with cross-checks |
| `atlas/blueprints.py` | Blueprint and component format, variables, script rendering |
| `atlas/game.py` | Unlocks, launch/reset/stop, checklist checking, hints, scoring, leaderboard |
| `atlas/store.py` | Runtime state; uniqueness enforced by keys, not locks |
| `atlas/drivers/` | `base.py` interface, `mock.py` (no VMs), `incus.py` |
| `atlas/app.py` | HTTP API, asset serving, admin endpoints |
| `atlas/cli.py` | `validate`, `components`, `render`, `build`, `serve` |
| `web/` | Map client (MapLibre GL JS 5, vendored, BSD-3), no build step |
| `library/` | Shared components and blueprints (Kali) |
| `events/demo/` | Example event: "Operation Port Meridian", 5 locations |

## 3. VM platform: Incus

Incus (Apache 2.0, no cost) runs both system containers and full VMs behind one
API. Linux targets run as containers and start in about a second; Windows
targets, kernel exploits and the Kali client run as VMs. It has projects (one
per player), managed bridge networks, snapshots, image publishing and
clustering, which is everything the platform needs.

Lifecycle of one location for one player:

1. `incus launch atlas/<event>/<blueprint> <machine> --project atlas-pN --network atlas-pN`
2. Run the blueprint's launch phase inside it (`incus exec ... bash -s`, secrets on stdin, never argv).
3. Snapshot `atlas_clean`. Reset = restore this snapshot, so a player's own flags survive a reset.
4. Status and IP come from `incus list --format json`.
5. Stop = delete the instance. Targets expire after `limits.target_ttl_minutes`.

Capacity planning (rough, to validate in phase 2): a Debian service container
idles at 50 to 150 MB RAM; a Kali VM wants 4 GB. So the Kali clients, not the
targets, size the cluster: about 1 host with 128 GB per 25 to 30 players with
2 locations running each. Optionally a lighter Kali container (no desktop,
web terminal only) for large classes.

## 4. The player's single Kali client

* Created on first use (Start Kali, or the first launch), never destroyed during the event.
* Lives in the player's project, on the player's range network at `.10`.
* Every target the player launches joins the same network, so Kali reaches
  exactly that player's targets: nothing of other players, and no internet
  unless the event allows an apt proxy.
* The player reaches Kali only through the platform: a browser desktop (noVNC
  on Kali's port 6080) proxied by the platform after checking the player's
  session. No VPN, no Incus accounts for players. (Phase 1 work: the proxy
  route; the mock console stands in today.)
* Optional later: per-player WireGuard into the range for people who prefer
  their own machine.

## 5. Isolation and safety

* One Incus project + bridge per player; `ipv4.nat=false` so the range has no
  route out. Incus network ACLs add a default-deny for anything not in the
  player's /24.
* Targets are containers in unprivileged mode by default; anything that needs
  privileged containers or kernel-level bugs is a VM.
* Limits: CPU and memory per instance, `max_active_locations` per player,
  TTL on targets, reset quota.
* The platform talks to Incus with a client certificate scoped to the `atlas-*`
  projects (Incus restricted certificates). Players never see Incus.
* Secrets: flags and passwords are generated per player at launch, delivered
  over stdin, stored only in the platform database, compared in constant time.
  Pack YAML (which holds static answers) is never served over HTTP.
* Scoring integrity: a solve is a primary key `(player, machine, item)`, so a
  race cannot double-score (an fbctf bug).
* Content safety: blueprints are deliberately vulnerable; never put the Incus
  host or range bridges on a production network.

## 6. Customisation: the event pack

```
events/<id>/
  event.yaml            title, map view and layers, scoring, Kali, orchestrator, limits
  locations/*.yaml      one file per location
  blueprints/*.yaml     how this event's target machines are built
library/
  components/<name>/    component.yaml + install.sh, shared by all events
  blueprints/*.yaml     shared blueprints (e.g. kali)
```

`python -m atlas.cli validate events/<id>` checks everything before an event:
schema, unknown fields, unlock cycles, duplicate ids, blueprints and components
exist, required inputs present, every `{{var}}` a checklist uses exists.
`POST /api/admin/reload` swaps in edited YAML without a restart.

A location:

```yaml
id: harbour
name: Meridian Container Terminal
position: [51.9244, 4.4777]   # [lat, lon]
zoom: 11                      # how close to fly in when the pin is opened
title: The pre-auth handshake
difficulty: medium
tags: [ssh, cve, privesc]
unlock_after: [field-office]  # unlock graph; must be acyclic
completion_bonus: 150         # optional override
briefing: >
  The harbour's cargo-tracking server exposes an SSH daemon ...
machines:
  - id: harbour-ssh
    name: cargo.harbour.local
    source: {type: blueprint, blueprint: harbour-ssh}   # or {type: image, image: ..., vm: true}
    checklist: [...]
```

## 6a. The map: real Earth from GIS data

The player's map is a real Earth rendered by MapLibre GL JS (BSD-3, no API
key). A switcher on the map changes the base layer between **Street**,
**Topographic** and **Satellite**, and turns the **3D** view on and off. 3D is
a globe projection with real elevation (terrain + hillshade): zoom out for the
whole planet, zoom in and the camera tilts over mountains and coastlines.
Clicking a pin flies the camera to it, then opens its challenge. The player's
choice of layer and 2D/3D is remembered in their browser.

Locations are `[lat, lon]` in WGS84, plus an optional `zoom` for the fly-in.
In `event.yaml` an author sets the opening view (`center`, `zoom`, `pitch`,
`bearing`), which layer and which projection open first, and can replace any
layer or the terrain:

```yaml
map:
  center: [30, 20]
  zoom: 1.6
  default_layer: satellite      # street | topo | satellite | any id you define
  default_3d: true
  layers:                       # optional, replaces the defaults below
    - {id: street, name: Street, tiles: ["https://tiles.example.org/{z}/{x}/{y}.png"],
       attribution: "&copy; OpenStreetMap contributors", max_zoom: 19}
  terrain:                      # optional; null turns the 3D terrain off
    tiles: ["https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"]
    encoding: terrarium
    exaggeration: 1.5
```

### Map data sources and licences

Defaults are open data that need no account, good for development and small
events. Each public tile server has a fair-use policy, so a large or recurring
event should use a provider you have terms with, or host the tiles yourself.

| View | Default source | Licence / terms | For production |
|---|---|---|---|
| Street | OpenStreetMap standard tiles | Data ODbL; tile server fair-use policy, not for heavy use | Self-host a Protomaps PMTiles extract (single file, OSM data), or a commercial provider |
| Topographic | OpenTopoMap | CC-BY-SA; donation-run servers, light use only | Self-host OpenTopoMap rendering, or a provider |
| Satellite | EOX Sentinel-2 cloudless 2016 | CC BY 4.0 (the 2016 mosaic; later years are CC BY-NC-SA) | Self-host the 2016 mosaic, or a provider with a commercial imagery licence |
| 3D terrain | Mapzen terrain tiles on AWS Open Data (terrarium) | Open data, attribution of SRTM, GMTED, ETOPO1 and others | Same tiles mirrored locally, or Mapterhorn |

Isolated ranges: the map runs in the player's browser, not inside the range,
so it only needs the platform to reach the tile URLs. For a fully offline
event, put the tiles behind the platform (a PMTiles file and a terrain tile
mirror) and point `layers`/`terrain` at them. No code change.

## 7. Blueprints: the SecGen replacement

A blueprint is one file: a base image, variables, steps. Each step uses a
component, a folder with `component.yaml` (typed inputs with defaults, checks)
and a short `install.sh`.

```yaml
id: harbour-ssh
base: images:debian/12
kind: container
vars:
  ssh_port:  {port: [2000, 2999]}             # event-wide: baked into the image
  user:      {pick: [dockmaster, tally, cargoops, pilot]}
  user_pass: {password: {words: 2}, per: event}
  user_flag: {flag: {}}                       # per player: injected at launch
  root_flag: {flag: {}}
steps:
  - use: account
    with: {name: "{{user}}", password: "{{user_pass}}"}
  - use: erlang-ssh-preauth-rce
    with: {port: "{{ssh_port}}", run_as: "{{user}}"}
  - use: sudo-gtfobin
    with: {username: "{{user}}", binary: /usr/bin/vim.tiny}
  - use: flag-file
    with: {file_path: "/home/{{user}}/user.txt", value: "{{user_flag}}", owner: "{{user}}"}
  - use: flag-file
    with: {file_path: /root/root.txt, value: "{{root_flag}}"}
```

Why it is easier than SecGen:

* **Two phases, chosen for you.** A step that uses any per-player variable runs
  at launch (seconds); everything else runs once at image build. Slow work
  (apt, compiling OTP) is paid once per event, not per player.
* **What you read is what runs.** `atlas render <event> <blueprint>` prints the
  exact bash for both phases.
* **Safe by construction.** Inputs reach scripts as shell-quoted environment
  variables, never pasted into script text, so a variable cannot inject commands.
* **Checks are part of the blueprint.** Component checks and blueprint checks
  run inside the build/launch and fail it loudly.
* **Variable generators:** `flag`, `password` (random or word-based), `pick`,
  `port`, `int`, `value`; `per: event | player` overrides the default
  (secrets per player, everything else per event).
* **Checklists use the same variables:** `flag: {var: user_flag}`,
  `answer: {exact: "{{ssh_port}}"}`.

Components shipped in the prototype: `account`, `flag-file`, `nginx-site`,
`sudo-gtfobin`, `snmpd-community`, `erlang-ssh-preauth-rce` (CVE-2025-32433,
untested sketch), `kali-desktop`. SecGen's 300+ modules are a good backlog of
ideas to rewrite as components, a handful at a time, each with checks.

Planned additions: variants (`pick_component: [a, b]` so two players get
different vulnerability classes for the same location), multi-machine
blueprints with fixed hostnames on the range, a web authoring UI (form per
component from its typed inputs, live `render` preview), and a "verify" run
that builds, launches, then exploits with an automated solver.

## 8. Checklists and scoring

Checklist item types:

| type | Player submits | Checked by |
|---|---|---|
| `flag` | a flag found on the machine | static string, or the player's own blueprint var |
| `answer` | port, version, CVE, password ... | `exact`, `any_of` or `regex`, optional case-sensitivity, `{{var}}` allowed |
| `manual` | evidence text (later: files/screenshots) | an admin approves in the judge queue |

Per item: `points`, `category` (recon, initial-access, privesc, loot,
reporting ...), `hints` with costs, `requires` (order within a machine),
`required: false` for optional bonus items.

Scoring (all in `event.yaml`):

```
item points   = base (static) or dynamic: base → base × min_ratio over decay_solves
              + first-solver bonus: first_blood_bonus − first_blood_decay × (rank − 1), floor 0
location bonus  when every required item at the location is done (per-location override)
minus           hint costs, wrong-attempt penalty × wrong attempts
limits          max_attempts_per_item; total floored at 0 unless allow_negative_total
leaderboard     total desc, ties to whoever reached it first
```

## 9. Phased roadmap

**Phase 0 (done, this branch):** event pack format, blueprint format,
component library, game loop, scoring, Earth map UI (street, topographic,
satellite, 3D globe with terrain), mock driver, Incus driver code,
10 automated tests.

**Phase 1: first real event on one Incus host (2 to 3 weeks)**
* Stand up Incus, build `atlas/kali` and the demo blueprints, fix what breaks
  (`erlang-ssh-preauth-rce` especially).
* Kali console proxy (noVNC websocket through the platform, session-checked).
* Incus network ACLs, restricted client certificate, TTL reaper job.
* Postgres, proper accounts (local + OIDC), admin pages for evidence and players.
* Docker Compose for the platform itself.
* Choose the production map tile sources (section 6a) and self-host them if the range is offline.

**Phase 2: authoring and scale**
* Authoring UI: map pin placement by click, location/checklist editor, blueprint
  editor with component forms and live render.
* Blueprint variants and multi-machine blueprints; automated solver verification.
* Incus cluster placement, image pre-warming, background launch queue with
  progress events (SSE) instead of polling.
* Teams (shared range per team), live scoreboard view (fbctf's "view mode").

**Phase 3: polish**
* Import from CTFd/fbctf exports; export results (CSV, per-player report).
* Attack/defend "bases" (fbctf's king-of-the-hill), scheduled unlocks, announcements.
* Port the most-used SecGen modules to components.

## 10. Open questions for you

1. Hosting: one machine you own, or a small cluster? This sets Kali sizing.
2. Players: individuals only, or teams sharing a range?
3. Should the Kali client have internet (for apt, exploit downloads) through a filtering proxy, or stay fully offline?
4. Where should the code live long term: a new repository, or replace this fbctf fork?
