"""VM orchestration interface.

The platform never talks to a hypervisor directly; it asks a driver to
  * ensure a player's single Kali client exists (created once, reused forever),
  * launch the target machine(s) for one location on that player's range network,
  * report status / addresses, reset (revert to snapshot) and destroy.

Network model shared by all drivers: every player gets one isolated range
network (an Incus bridge in a per-player project). Their Kali client and every target they launch sit
on it, so Kali reaches its own targets and nothing else; other players are on
other networks (an Incus project + bridge each). The player reaches Kali only through the platform's browser
console, never by routing into the range.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from ..config import Event, Location


@dataclass
class RangeNet:
    index: int        # stable per player
    vlan: int
    cidr: str
    gateway: Optional[str] = None

    def host(self, n: int) -> str:
        base = self.cidr.split("/")[0].rsplit(".", 1)[0]
        return f"{base}.{n}"


@dataclass
class KaliInfo:
    ref: str
    status: str               # provisioning | running | stopped | error
    address: Optional[str]
    console_url: Optional[str]


@dataclass
class MachineInfo:
    ref: str
    status: str               # starting | running | error
    ip: Optional[str]


@dataclass
class LaunchPlan:
    """What to start for one machine. Built by the game from the event pack."""
    machine_id: str
    image: str                # Incus image alias
    vm: bool
    cores: int
    memory_mb: int
    launch_script: Optional[str] = None   # blueprint launch phase: per-player flags etc.


class Driver:
    name = "base"

    def __init__(self, event: Event, options: dict):
        self.event = event
        self.options = options

    def range_net(self, player_id: int) -> RangeNet:
        base = int(self.options.get("vlan_base", 2000))   # used if ranges are VLAN-backed
        # 10.<200 + i // 250>.<i % 250>.0/24 gives 14k players without overlap
        i = player_id
        return RangeNet(index=i, vlan=base + i,
                        cidr=f"10.{200 + i // 250}.{i % 250}.0/24")

    async def ensure_kali(self, player_id: int, existing: Optional[dict]) -> KaliInfo:
        raise NotImplementedError

    async def kali_status(self, player_id: int, ref: str) -> KaliInfo:
        raise NotImplementedError

    async def launch(self, player_id: int, location: Location,
                     plans: list[LaunchPlan]) -> dict[str, MachineInfo]:
        raise NotImplementedError

    async def status(self, player_id: int, location: Location,
                     data: dict) -> dict[str, MachineInfo]:
        raise NotImplementedError

    async def reset(self, player_id: int, location: Location, data: dict) -> None:
        raise NotImplementedError

    async def destroy(self, player_id: int, location: Location, data: dict) -> None:
        raise NotImplementedError


def make_driver(event: Event) -> Driver:
    kind = event.orchestrator.driver
    opts = event.orchestrator.options
    if kind == "mock":
        from .mock import MockDriver
        return MockDriver(event, opts)
    if kind == "incus":
        from .incus import IncusDriver
        return IncusDriver(event, opts)
    raise ValueError(kind)
