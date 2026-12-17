"""Keep secrets and bulk out of the monitor's database.

Agents read credential files, print environments and paste tokens into commands, and
all of that lands in their session logs. Before a record leaves the VM, two things
happen to its text:

  1. Secrets are replaced by [REDACTED]: first the literal values this VM actually
     holds (read from its credential files), then anything that has the shape of a
     well-known secret.
  2. Long text is cut. The monitor shows what an agent did, it is not a second copy of
     every file the agent read.

This is a safety net with holes, not a guarantee: a secret in a shape nobody listed
here passes through.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .records import Batch, one_line

MARK = "[REDACTED]"
BODY_CHARS = 8000       # stored size of an event body or a tool input
PRECLIP_CHARS = 200_000  # cut before the regexes run, so a huge body costs no time

_SECRET_NAME = r"(?:TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|PRIVATE_KEY|_PW|_KEY)"

_RULES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----", re.S),
     "[REDACTED PRIVATE KEY]"),
    # scheme://user:password@host, as in a MongoDB connection string
    (re.compile(r"\b([a-zA-Z][a-zA-Z0-9+.\-]*://[^\s:/@]+:)[^\s@/]+@"), rf"\1{MARK}@"),
    # Anthropic and OpenAI keys and tokens
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}"), MARK),
    # GitHub tokens
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"), MARK),
    # JSON web tokens (the ChatGPT login is one)
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{4,}"), MARK),
    # AWS, Google, Slack, Tailscale
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), MARK),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), MARK),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"), MARK),
    (re.compile(r"\btskey-[a-z]+-[A-Za-z0-9\-]{10,}"), MARK),
    # HTTP credentials
    (re.compile(r"(?i)\b(authorization\s*[:=]\s*[\"']?(?:bearer|basic|token)\s+)[^\s\"']+"), rf"\1{MARK}"),
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/\-]{20,}=*"), rf"\1{MARK}"),
    # NAME=value in the form of an env file or a shell export, where the name says it
    # is a secret. Upper case and no spaces only: `token = get_token()` in source code
    # is not a secret, and blanking it would make the agent's work unreadable.
    (re.compile(rf"\b([A-Z][A-Z0-9_]*{_SECRET_NAME}[A-Z0-9_]*=)([\"']?)(?!\$)[^\s\"']{{6,}}\2"),
     rf"\1\2{MARK}\2"),
    # "some_token": "value" in JSON
    (re.compile(r"(?i)(\"[a-z0-9_\-]*(?:token|secret|password|passwd|api_?key)\"\s*:\s*\")[^\"]{6,}(\")"),
     rf"\1{MARK}\2"),
]


class Redactor:
    def __init__(self, literals=()):
        # Longest first, so a secret that contains another is replaced whole.
        self.literals = sorted({s for s in literals if isinstance(s, str) and len(s) >= 8},
                               key=len, reverse=True)

    def text(self, value: str) -> str:
        if not value:
            return value
        for literal in self.literals:
            if literal in value:
                value = value.replace(literal, MARK)
        for pattern, replacement in _RULES:
            value = pattern.sub(replacement, value)
        return value


def clip(text: str, limit: int = BODY_CHARS, tail: float = 0.25) -> tuple[str, bool]:
    """Cut text to about limit characters, keeping the start and the end.

    The end is kept because the last lines of a command's output usually say how it
    went. Returns the text and whether anything was cut.
    """
    if len(text) <= limit:
        return text, False
    keep_tail = int(limit * tail)
    keep_head = limit - keep_tail
    cut = len(text) - limit
    middle = f"\n… [{cut} characters cut] …\n"
    return text[:keep_head] + middle + (text[-keep_tail:] if keep_tail else ""), True


def _clean_text(text, redactor: Redactor, limit: int = BODY_CHARS) -> tuple[str, bool]:
    if not isinstance(text, str):
        text = json.dumps(text, ensure_ascii=False, default=str)
    text, cut_early = clip(text, PRECLIP_CHARS)
    text, cut = clip(redactor.text(text), limit)
    return text, cut or cut_early


def clean_batch(batch: Batch, redactor: Redactor) -> Batch:
    """Redact and cut every text in the batch, in place."""
    for event in batch.events:
        truncated = False
        event["summary"] = one_line(redactor.text(event.get("summary") or ""))
        if event.get("body") is not None:
            event["body"], cut = _clean_text(event["body"], redactor)
            truncated = truncated or cut
        tool = event.get("tool")
        if tool and tool.get("input") is not None:
            tool["input"], cut = _clean_text(tool["input"], redactor)
            truncated = truncated or cut
        if truncated:
            event["truncated"] = True
    for session in batch.sessions.values():
        for key in ("title", "first_prompt", "last_prompt", "last_action", "last_message"):
            if isinstance(session.get(key), str):
                session[key] = one_line(redactor.text(session[key]))
        subagent = session.get("subagent")
        if subagent and isinstance(subagent.get("description"), str):
            subagent["description"] = one_line(redactor.text(subagent["description"]))
    return batch


# ------------------------------------------------------------------ this VM's own secrets

def _json_strings(value, found: set[str]) -> None:
    if isinstance(value, str):
        if len(value) >= 16:
            found.add(value)
    elif isinstance(value, dict):
        for item in value.values():
            _json_strings(item, found)
    elif isinstance(value, list):
        for item in value:
            _json_strings(item, found)


def _env_values(path: Path, found: set[str], only_secret_names: bool) -> None:
    for line in path.read_text(errors="replace").splitlines():
        name, sep, value = line.strip().removeprefix("export ").partition("=")
        value = value.strip().strip("\"'")
        if not sep or not value or name.lstrip().startswith("#"):
            continue
        if only_secret_names and not re.search(_SECRET_NAME, name.upper()):
            continue
        found.add(value)
        # The password inside a connection string, on its own as well.
        in_uri = re.match(r"[a-zA-Z][a-zA-Z0-9+.\-]*://[^\s:/@]+:([^\s@/]+)@", value)
        if in_uri:
            found.add(in_uri.group(1))


def local_secrets(home: Path) -> set[str]:
    """The secret values stored in this user's credential files.

    Best effort: a file that is missing or unreadable is skipped. The values are used
    only to blank them out of records.
    """
    found: set[str] = set()

    def attempt(reader, *args) -> None:
        try:
            reader(*args)
        except (OSError, ValueError):
            pass

    for env_file in sorted((home / ".config/agent-vm").glob("*.env")):
        attempt(_env_values, env_file, found, False)
    attempt(_env_values, home / ".hermes/.env", found, True)
    for json_file in (".codex/auth.json", ".claude/.credentials.json", ".hermes/auth.json"):
        attempt(lambda p: _json_strings(json.loads(p.read_text()), found), home / json_file)
    attempt(lambda p: found.update(
        v for k, v in (json.loads(p.read_text()).get("env") or {}).items()
        if isinstance(v, str) and re.search(_SECRET_NAME, k.upper())), home / ".claude/settings.json")
    attempt(lambda p: found.update(
        m.group(1) for m in re.finditer(r"oauth_token:\s*(\S+)", p.read_text())), home / ".config/gh/hosts.yml")
    return {s for s in found if len(s) >= 8}
