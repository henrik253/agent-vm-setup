"""The dashboard's login: one password, a signed cookie, and a limit on wrong attempts.

Only the standard library is used, so setup-host-monitor.sh can call this file to hash
the password before anything else is installed:

    python3 auth.py hash      reads the password from stdin, prints the hash
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import sys
import time

COOKIE = "agent_monitor"
SESSION_SECONDS = 30 * 86400
_SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}  # about 32 MB and 0.1 s per check
MIN_PASSWORD = 10


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, dklen=32, maxmem=2 ** 27, **_SCRYPT)
    return f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, expected = stored.split("$")
        if scheme != "scrypt":
            return False
        digest = hashlib.scrypt(password.encode(), salt=_unb64(salt), n=int(n), r=int(r), p=int(p),
                                dklen=len(_unb64(expected)), maxmem=2 ** 27)
        return hmac.compare_digest(digest, _unb64(expected))
    except (ValueError, TypeError):
        return False


def _signature(secret: str, password_hash: str, payload: bytes) -> bytes:
    # The password's hash is part of the key: a new password ends every old session.
    key = hashlib.sha256(f"{secret}\0{password_hash}".encode()).digest()
    return hmac.new(key, payload, hashlib.sha256).digest()


def make_session(secret: str, password_hash: str, now: float | None = None) -> str:
    now = time.time() if now is None else now
    payload = json.dumps({"exp": int(now) + SESSION_SECONDS, "v": 1}).encode()
    return f"{_b64(payload)}.{_b64(_signature(secret, password_hash, payload))}"


def check_session(secret: str, password_hash: str, cookie: str | None, now: float | None = None) -> bool:
    if not cookie or cookie.count(".") != 1:
        return False
    now = time.time() if now is None else now
    try:
        encoded, signature = cookie.split(".")
        payload = _unb64(encoded)
        if not hmac.compare_digest(_unb64(signature), _signature(secret, password_hash, payload)):
            return False
        return json.loads(payload).get("exp", 0) > now
    except (ValueError, TypeError, AttributeError):
        return False


class LoginLimiter:
    """At most `attempts` wrong passwords per address within `window` seconds."""

    def __init__(self, attempts: int = 5, window: float = 300.0):
        self.attempts, self.window = attempts, window
        self._failures: dict[str, list[float]] = {}

    def _recent(self, address: str, now: float) -> list[float]:
        recent = [t for t in self._failures.get(address, []) if now - t < self.window]
        if recent:
            self._failures[address] = recent
        else:
            self._failures.pop(address, None)
        return recent

    def retry_after(self, address: str, now: float | None = None) -> int:
        """Seconds until this address may try again; 0 if it may try now."""
        now = time.time() if now is None else now
        recent = self._recent(address, now)
        if len(recent) < self.attempts:
            return 0
        return max(1, int(self.window - (now - recent[0])) + 1)

    def failed(self, address: str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        if len(self._failures) > 10000:  # never grow without bound
            self._failures.clear()
        self._failures.setdefault(address, []).append(now)

    def succeeded(self, address: str) -> None:
        self._failures.pop(address, None)


def _main(argv: list[str]) -> int:
    if argv[1:] != ["hash"]:
        print((__doc__ or "").strip(), file=sys.stderr)
        return 2
    password = sys.stdin.readline().rstrip("\n")
    if len(password) < MIN_PASSWORD:
        print(f"the password needs at least {MIN_PASSWORD} characters", file=sys.stderr)
        return 1
    print(hash_password(password))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv))
