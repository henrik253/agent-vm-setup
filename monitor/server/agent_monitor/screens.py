"""Screenshots of the VMs' displays, taken from the host.

`virsh screenshot` asks the hypervisor for the VM's framebuffer. Nothing runs inside the
VM for this, so it also shows what leaves no trace in any log: a login screen, a
browser, a dialog that waits for a click.

A screenshot is only taken when somebody asks for one, and at most every
CACHE_SECONDS per VM, however many browser tabs are open. The JPEG quality is chosen by
the page, in steps of QUALITY_STEP between MIN_QUALITY and MAX_QUALITY.
"""

from __future__ import annotations

import asyncio
import io
import os
import re
import shlex
import tempfile
import time

CACHE_SECONDS = 0.5   # so at most 120 pictures a minute per VM
MIN_QUALITY, MAX_QUALITY, QUALITY_STEP = 20, 95, 5
DEFAULT_QUALITY = 80
TIMEOUT_SECONDS = 10.0
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
WIDTHS = (480, 960, 1920)


class ScreenError(Exception):
    pass


def allowed_quality(quality: int) -> int:
    """The nearest JPEG quality the server makes: few steps, so few cached copies."""
    quality = min(MAX_QUALITY, max(MIN_QUALITY, quality))
    return round(quality / QUALITY_STEP) * QUALITY_STEP


class Screens:
    def __init__(self, libvirt_uri: str, domains: dict[str, str] | None = None, command: str = ""):
        self.libvirt_uri = libvirt_uri
        self.domains = domains or {}
        self.command = command
        self._locks: dict[str, asyncio.Lock] = {}
        self._raw: dict[str, tuple[float, bytes]] = {}
        self._jpeg: dict[tuple[str, int, int], tuple[float, bytes]] = {}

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

    async def jpeg(self, vm: str, width: int = 960, quality: int = DEFAULT_QUALITY) -> bytes:
        """A JPEG of the VM's screen, at most `width` pixels wide."""
        if not _NAME.match(vm):
            raise ScreenError("invalid VM name")
        width = min(WIDTHS, key=lambda allowed: abs(allowed - width))
        quality = allowed_quality(quality)
        key = (vm, width, quality)
        now = time.monotonic()
        cached = self._jpeg.get(key)
        if cached and now - cached[0] < CACHE_SECONDS:
            return cached[1]
        async with self._locks.setdefault(vm, asyncio.Lock()):
            now = time.monotonic()
            cached = self._jpeg.get(key)
            if cached and now - cached[0] < CACHE_SECONDS:
                return cached[1]
            raw = self._raw.get(vm)
            if not raw or now - raw[0] >= CACHE_SECONDS:
                raw = (time.monotonic(), await self._capture(vm))
                self._raw[vm] = raw
            data = await asyncio.to_thread(_to_jpeg, raw[1], width, quality)
            # Drop copies of older captures, so the cache holds one picture per setting.
            self._jpeg = {k: v for k, v in self._jpeg.items() if k[0] != vm or v[0] == raw[0]}
            self._jpeg[key] = (raw[0], data)
            return data


def _to_jpeg(raw: bytes, width: int, quality: int = DEFAULT_QUALITY) -> bytes:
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
    image.save(out, "JPEG", quality=quality, optimize=True)
    return out.getvalue()
