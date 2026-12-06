# Atlas Range (prototype)

A map-based cyber range on a real Earth map (street, topographic, satellite,
or a 3D globe with terrain): click a location, read its challenge, click OK, and
your target machine starts on your own isolated network, reachable from your
own Kali Linux client. Each machine has a pentest checklist; checklist progress
is scored. Maps, locations, machines, checklists and scoring are YAML files.

A modern successor to fbctf (map + scoring) and SecGen (randomised vulnerable
machines), on Incus. Design: [docs/DESIGN.md](docs/DESIGN.md).

![Globe](docs/img/globe.png)
![3D terrain](docs/img/terrain-3d.png)

(Screenshots taken in a sandbox that cannot reach the street, topographic and
satellite tile servers, so those layers show labelled placeholders; the 3D
elevation is real.)

## Try it (no VMs needed)

```bash
cd atlas
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m atlas.cli validate events/demo
ATLAS_ADMIN_TOKEN=$(openssl rand -hex 16) .venv/bin/python -m atlas.cli serve events/demo
# open http://127.0.0.1:8000
```

The demo uses the `mock` driver: machines "boot" in 3 seconds and get
believable addresses, but nothing runs. Switch `orchestrator.driver` to
`incus` in `event.yaml` on a host with Incus, then build the images:

```bash
.venv/bin/python -m atlas.cli build events/demo     # one Incus image per blueprint
.venv/bin/python -m atlas.cli render events/demo harbour-ssh   # see exactly what runs
```

## Make your own event

Copy `events/demo`, set the opening view and map layers in `event.yaml`, put
your locations at real `[lat, lon]` positions in `locations/*.yaml`, write `blueprints/*.yaml`, and run `validate`. Components available:
`python -m atlas.cli components`.

## Tests

```bash
.venv/bin/python -m pytest -q
```
