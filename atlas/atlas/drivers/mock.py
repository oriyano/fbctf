"""In-process driver for development and demos: no VMs, believable state.

Machines take `boot_seconds` (default 3) to go from starting to running.
Launch scripts (per-player flags) are not run: there is nothing to run them in.
"""
from __future__ import annotations

import time

from .base import Driver, KaliInfo, MachineInfo


class MockDriver(Driver):
    name = "mock"

    def _boot(self) -> float:
        return float(self.options.get("boot_seconds", 3))

    async def ensure_kali(self, player_id, existing):
        net = self.range_net(player_id)
        ref = existing["ref"] if existing and existing.get("ref") else f"mock-kali-{player_id}"
        return KaliInfo(ref=ref, status="running", address=net.host(10),
                        console_url=f"/mock-console?player={player_id}")

    async def kali_status(self, player_id, ref):
        return await self.ensure_kali(player_id, {"ref": ref})

    async def launch(self, player_id, location, plans):
        net = self.range_net(player_id)
        start = time.time()
        out = {}
        for idx, p in enumerate(plans):
            # deterministic address per (player, machine) inside the player's /24
            host = 100 + (sum(map(ord, p.machine_id)) + idx) % 150
            out[p.machine_id] = MachineInfo(ref=f"mock-{player_id}-{p.machine_id}-{start}",
                                            status="starting", ip=net.host(host))
        return out

    async def status(self, player_id, location, data):
        out = {}
        for mid, d in data.items():
            started = float(d["ref"].rsplit("-", 1)[1])
            st = "running" if time.time() - started >= self._boot() else "starting"
            out[mid] = MachineInfo(ref=d["ref"], status=st, ip=d.get("ip"))
        return out

    async def reset(self, player_id, location, data):
        return None

    async def destroy(self, player_id, location, data):
        return None
