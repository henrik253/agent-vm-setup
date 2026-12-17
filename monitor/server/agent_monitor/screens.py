"""Screenshots of the VMs' displays, taken from the host.

`virsh screenshot` asks the hypervisor for the VM's framebuffer. Nothing runs inside the
VM for this, so it also shows what leaves no trace in any log: a login screen, a
browser, a dialog that waits for a click.

A screenshot is only taken when somebody asks for one, and at most every
CACHE_SECONDS per VM, however many browser tabs are open.
"""

from __future__ import annotations

import asyncio
import io
import os
import re
import shlex
import tempfile
import time

CACHE_SECONDS = 2.0
TIMEOUT_SECONDS = 10.0
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
WIDTHS = (480, 960, 1920)


class ScreenError(Exception):
    pass


class Screens:
    def __init__(self, libvirt_uri: str, domains: dict[str, str] | None = None, command: str = ""):
        self.libvirt_uri = libvirt_uri
        self.domains = domains or {}
        self.command = command
        self._locks: dict[str, asyncio.Lock] = {}
        self._raw: dict[str, tuple[float, bytes]] = {}
        self._jpeg: dict[tuple[str, int], tuple[float, bytes]] = {}

    def _argv(self, domain: str, out: str) -> list[str]:
        if self.command:
            return [part.replace("{domain}", domain).replace("{out}", out) for part in shlex.split(self.command)]
        return ["virsh", "-c", self.libvirt_uri, "screenshot", domain, out]

    async def _capture(self, vm: str) -> bytes:
        domain = self.domains.get(vm, vm)
        if not _NAME.match(domain):
            raise ScreenError("invalid VM name")
        with tempfile.TemporaryDirectory(prefix="agent-monitor-") as folder:
            out = os.path.join(folder, "screen")
            try:
                process = await asyncio.create_subprocess_exec(
                    *self._argv(domain, out), stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
            except FileNotFoundError:
                raise ScreenError("virsh is not installed on this machine")
            try:
                _, stderr = await asyncio.wait_for(process.communicate(), TIMEOUT_SECONDS)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
                raise ScreenError("the screenshot took too long")
            if process.returncode != 0:
                message = stderr.decode(errors="replace").strip().splitlines()
                raise ScreenError(message[-1][:200] if message else "virsh failed")
            try:
                with open(out, "rb") as stream:
                    return stream.read()
            except OSError:
                raise ScreenError("virsh wrote no screenshot")

    async def jpeg(self, vm: str, width: int = 960) -> bytes:
        """A JPEG of the VM's screen, at most `width` pixels wide."""
        if not _NAME.match(vm):
            raise ScreenError("invalid VM name")
        width = min(WIDTHS, key=lambda allowed: abs(allowed - width))
        now = time.monotonic()
        cached = self._jpeg.get((vm, width))
        if cached and now - cached[0] < CACHE_SECONDS:
            return cached[1]
        async with self._locks.setdefault(vm, asyncio.Lock()):
            now = time.monotonic()
            cached = self._jpeg.get((vm, width))
            if cached and now - cached[0] < CACHE_SECONDS:
                return cached[1]
            raw = self._raw.get(vm)
            if not raw or now - raw[0] >= CACHE_SECONDS:
                raw = (time.monotonic(), await self._capture(vm))
                self._raw[vm] = raw
            data = await asyncio.to_thread(_to_jpeg, raw[1], width)
            self._jpeg[(vm, width)] = (raw[0], data)
            return data


def _to_jpeg(raw: bytes, width: int) -> bytes:
    from PIL import Image, UnidentifiedImageError

    try:
        image = Image.open(io.BytesIO(raw))
        image.load()
    except (UnidentifiedImageError, OSError):
        raise ScreenError("the screenshot is not an image this server can read")
    image = image.convert("RGB")
    if image.width > width:
        image = image.resize((width, max(1, round(image.height * width / image.width))), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=80, optimize=True)
    return out.getvalue()
