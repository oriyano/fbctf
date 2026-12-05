"""atlas command line.

  python -m atlas.cli validate  <event-dir>               check the whole pack
  python -m atlas.cli components                          list the component library
  python -m atlas.cli render    <event-dir> <blueprint>   show both generated phase scripts
  python -m atlas.cli build     <event-dir> [blueprint..] build Incus images (needs incus)
  python -m atlas.cli serve     <event-dir>               run the platform (dev)
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys

from .blueprints import load_library
from .config import load_event


def cmd_validate(a):
    ev, _ = load_event(a.event)
    machines = [m for l in ev.locations for m in l.machines]
    items = [i for m in machines for i in m.checklist]
    print(f"OK  {ev.title}: {len(ev.locations)} locations, {len(machines)} machines, "
          f"{len(items)} checklist items, {sum(i.points for i in items)} points, "
          f"{len(ev.blueprints)} blueprints")


def cmd_components(_):
    for c in load_library().values():
        req = [k for k, v in c.inputs.items() if v.required]
        print(f"{c.name:26} {', '.join(c.tags):30} needs: {', '.join(req) or '-'}")
        print(f"{'':26} {c.description.strip().splitlines()[0]}")


def cmd_render(a):
    ev, _ = load_event(a.event)
    bp = ev.blueprints[a.blueprint]
    values = bp.event_vars(ev.id) | bp.player_vars()
    lib = load_library()
    print(f"# image alias: {bp.image_alias(ev.id)}   base: {bp.base}   kind: {bp.kind}")
    print("# vars: " + ", ".join(f"{k}={'<per player>' if bp.vars[k].scope == 'player' else v}"
                                for k, v in values.items()))
    print(bp.render("build", lib, values))
    print("# ---------------- launch phase (example values for one player) ----------------")
    print(bp.render("launch", lib, values))


def cmd_build(a):
    from .drivers.incus import IncusDriver
    ev, _ = load_event(a.event)
    lib = load_library()
    names = a.blueprint or sorted(ev.blueprints)
    drv = IncusDriver(ev, ev.orchestrator.options)
    for n in names:
        bp = ev.blueprints[n]
        script = bp.render("build", lib, bp.event_vars(ev.id))
        print(f"== {bp.id} -> {bp.image_alias(ev.id)}")
        asyncio.run(drv.build_image(bp.image_alias(ev.id), bp.base, bp.kind == "vm", script))


def cmd_serve(a):
    import uvicorn
    os.environ["ATLAS_EVENT"] = a.event
    from .app import create_app
    uvicorn.run(create_app(a.event), host=a.host, port=a.port)


def main(argv=None):
    p = argparse.ArgumentParser(prog="atlas")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("validate"); s.add_argument("event"); s.set_defaults(f=cmd_validate)
    s = sub.add_parser("components"); s.set_defaults(f=cmd_components)
    s = sub.add_parser("render"); s.add_argument("event"); s.add_argument("blueprint"); s.set_defaults(f=cmd_render)
    s = sub.add_parser("build"); s.add_argument("event"); s.add_argument("blueprint", nargs="*"); s.set_defaults(f=cmd_build)
    s = sub.add_parser("serve"); s.add_argument("event"); s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000); s.set_defaults(f=cmd_serve)
    a = p.parse_args(argv)
    try:
        a.f(a)
    except (ValueError, KeyError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
