"""Incus driver (Apache 2.0, no cost). Not yet run against a live Incus host.

Layout on the Incus side, per player N:
  project  atlas-pN   holds the player's Kali client and every target they launch
  network  atlas-pN   a bridge with no uplink NAT: the player's range, 10.x.y.0/24
So Kali reaches that player's targets and nothing else, and one `incus delete
--project atlas-pN` cleans a player up. Players reach Kali only through the
platform (browser console), never by routing into the range.

Machines are system containers (start in about a second) unless the image or
plan says vm (Windows, kernel exploits, anything needing its own kernel).

Credentials: the `incus` client's own TLS certificate for the configured
remote; nothing secret lives in the event pack or on a command line.
Options: remote (default: local daemon), storage_pool, profile.
"""
from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path

from .base import Driver, KaliInfo, LaunchPlan, MachineInfo


class IncusDriver(Driver):
    name = "incus"

    async def _incus(self, *args, stdin: bytes | None = None) -> str:
        p = await asyncio.create_subprocess_exec(
            "incus", *args, stdin=asyncio.subprocess.PIPE if stdin else None,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await p.communicate(stdin)
        if p.returncode:
            raise RuntimeError(err.decode(errors="replace").strip() or f"incus {args[0]} failed")
        return out.decode()

    def _r(self, name: str) -> str:
        """Prefix an instance/project name with the configured remote."""
        remote = self.options.get("remote")
        return f"{remote}:{name}" if remote else name

    def _proj(self, pid: int) -> str:
        return f"atlas-p{pid}"

    async def _ensure_range(self, pid: int) -> None:
        proj, net = self._proj(pid), self.range_net(pid)
        try:
            await self._incus("project", "create", self._r(proj),
                              "-c", "features.networks=true", "-c", "features.images=false",
                              "-c", "features.profiles=false")
        except RuntimeError as e:
            if "already exists" not in str(e):
                raise
        try:
            await self._incus("network", "create", self._r(proj), "--project", proj,
                              f"ipv4.address={net.host(1)}/24", "ipv4.nat=false",
                              "ipv4.dhcp=true", "ipv6.address=none")
        except RuntimeError as e:
            if "already exists" not in str(e):
                raise

    async def _start(self, pid: int, name: str, image: str, vm: bool, cores: int,
                     memory_mb: int, script: str | None) -> None:
        proj = self._proj(pid)
        args = ["launch", image, self._r(name), "--project", proj, "--network", proj,
                "-c", f"limits.cpu={cores}", "-c", f"limits.memory={memory_mb}MiB"]
        if vm:
            args.append("--vm")
        if self.options.get("storage_pool"):
            args += ["--storage", self.options["storage_pool"]]
        await self._incus(*args)
        if script:
            # per-player secrets go in via stdin, so they never appear in argv
            await self._wait_agent(proj, name)
            await self._incus("exec", self._r(name), "--project", proj, "--", "bash", "-s",
                              stdin=script.encode())
        await self._incus("snapshot", "create", self._r(name), "atlas_clean", "--project", proj)

    async def _wait_agent(self, proj: str, name: str, tries: int = 60) -> None:
        for _ in range(tries):
            try:
                await self._incus("exec", self._r(name), "--project", proj, "--", "true")
                return
            except RuntimeError:
                await asyncio.sleep(2)
        raise TimeoutError(f"{name} never became reachable")

    async def _info(self, pid: int, name: str) -> tuple[str, str | None]:
        data = json.loads(await self._incus("list", self._r(name), "--project", self._proj(pid),
                                            "--format", "json"))
        data = [d for d in data if d["name"] == name]
        if not data:
            return "missing", None
        st = data[0].get("state") or {}
        for iface, v in (st.get("network") or {}).items():
            if iface == "lo":
                continue
            for a in v.get("addresses", []):
                if a.get("family") == "inet" and a.get("scope") == "global":
                    return data[0]["status"].lower(), a["address"]
        return data[0]["status"].lower(), None

    # --- Driver API -----------------------------------------------------------
    async def ensure_kali(self, pid, existing):
        await self._ensure_range(pid)
        if not (existing and existing.get("ref")):
            k = self.event.kali
            await self._start(pid, "kali", k.image, k.vm, k.cores, k.memory_mb, None)
        return await self.kali_status(pid, "kali")

    async def kali_status(self, pid, ref):
        st, ip = await self._info(pid, ref)
        # The Kali image runs a browser desktop (noVNC) on :6080; the platform's
        # /console route proxies it after checking the player's session.
        return KaliInfo(ref=ref, status="running" if st == "running" and ip else "provisioning",
                        address=ip, console_url="/console/kali")

    async def launch(self, pid, location, plans: list[LaunchPlan]):
        await self._ensure_range(pid)
        out = {}
        for p in plans:
            await self._start(pid, p.machine_id, p.image, p.vm, p.cores, p.memory_mb, p.launch_script)
            out[p.machine_id] = MachineInfo(ref=p.machine_id, status="starting", ip=None)
        return out

    async def status(self, pid, location, data):
        out = {}
        for mid, d in data.items():
            st, ip = await self._info(pid, d["ref"])
            out[mid] = MachineInfo(ref=d["ref"], status="running" if st == "running" and ip else "starting", ip=ip)
        return out

    async def reset(self, pid, location, data):
        for d in data.values():
            await self._incus("snapshot", "restore", self._r(d["ref"]), "atlas_clean",
                              "--project", self._proj(pid))

    async def destroy(self, pid, location, data):
        for d in data.values():
            await self._incus("delete", self._r(d["ref"]), "--force", "--project", self._proj(pid))

    # --- image building (atlas build) ------------------------------------------
    async def build_image(self, alias: str, base: str, vm: bool, script: str,
                          log=print) -> None:
        """Launch the base, run the blueprint's build phase, publish an image."""
        tmp = f"atlas-build-{abs(hash(alias)) % 10**8}"
        args = ["launch", base, self._r(tmp)] + (["--vm"] if vm else [])
        log(f"launching {base} as {tmp}")
        await self._incus(*args)
        try:
            await self._wait_agent("default", tmp)
            log("running build phase")
            await self._incus("exec", self._r(tmp), "--", "bash", "-s", stdin=script.encode())
            await self._incus("stop", self._r(tmp))
            try:
                await self._incus("image", "delete", self._r(alias))
            except RuntimeError:
                pass
            log(f"publishing {alias}")
            await self._incus("publish", self._r(tmp), f"--alias={alias}")
        finally:
            try:
                await self._incus("delete", self._r(tmp), "--force")
            except RuntimeError:
                pass
