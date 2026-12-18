"""Install subscription credentials and an optional GitHub token without evaluating dotenv content or logging secrets."""

import argparse
import base64
import binascii
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib


class SetupError(Exception):
    pass


# Reject competing credentials instead of silently switching to API/cloud billing.
CONFLICTING_ENV = (
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
    "ANTHROPIC_PROFILE", "ANTHROPIC_FEDERATION_RULE_ID",
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
    "OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "OPENAI_BASE_URL",
    "OPENAI_IDENTITY_TOKEN_FILE", "OPENAI_FEDERATION_RULE_ID",
)
INPUT_KEYS = {"CLAUDE_CODE_OAUTH_TOKEN", "CODEX_AUTH_JSON_B64"}
OPTIONAL_KEYS = {"GH_TOKEN", "AGENT_MAIL_ADDRESS", "AGENT_MAIL_APP_PASSWORD"}
MAIL_KEYS = ("AGENT_MAIL_ADDRESS", "AGENT_MAIL_APP_PASSWORD")
# gh refuses to store a login while one of these is set.
GH_TOKEN_ENV = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")


def read_env(path):
    if path.is_symlink() or not path.is_file():
        raise SetupError("Credential input must be a regular file, not a symlink.")
    if path.stat().st_uid != os.getuid():
        raise SetupError("Credential input must belong to the current user.")
    path.chmod(0o600)
    values = {}
    for number, line in enumerate(path.read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"(?:export\s+)?([A-Z][A-Z0-9_]*)\s*=\s*(.*)", line)
        if not match:
            raise SetupError(f"Invalid dotenv assignment at line {number}.")
        key, value = match.groups()
        if key not in INPUT_KEYS | OPTIONAL_KEYS:
            raise SetupError(f"Unsupported credential variable at line {number}; use the example file.")
        if key in values:
            raise SetupError(f"Duplicate credential variable at line {number}.")
        if value.startswith(("'", '"')):
            if len(value) < 2 or value[-1] != value[0]:
                raise SetupError(f"Unclosed quote at line {number}.")
            value = value[1:-1]
        # Google shows an app password in groups of four, so there it may hold spaces.
        allowed = value.replace(" ", "") if key == "AGENT_MAIL_APP_PASSWORD" else value
        if not allowed or re.search(r"[\s\x00-\x1f\x7f]", allowed):
            raise SetupError(f"Missing or invalid credential value at line {number}.")
        values[key] = value
    if not INPUT_KEYS <= values.keys():
        raise SetupError("Both CLAUDE_CODE_OAUTH_TOKEN and CODEX_AUTH_JSON_B64 are required.")
    gh_token = values.get("GH_TOKEN")
    if gh_token is not None and not re.fullmatch(r"[A-Za-z0-9_]+", gh_token):
        raise SetupError("GH_TOKEN must be a GitHub personal access token.")
    token = values["CLAUDE_CODE_OAUTH_TOKEN"]
    if not re.fullmatch(r"[A-Za-z0-9._~-]+", token) or token.startswith("sk-ant-api"):
        raise SetupError("Use the subscription token printed by claude setup-token.")
    try:
        auth = json.loads(base64.b64decode(values["CODEX_AUTH_JSON_B64"], validate=True))
    except (ValueError, UnicodeError, binascii.Error):
        raise SetupError("CODEX_AUTH_JSON_B64 must contain base64-encoded auth.json.") from None
    validate_codex_auth(auth)
    return token, auth, gh_token, read_mail(values)


def read_mail(values):
    """The mail account for the agent-mail tool, or None when the input has none."""
    given = [key for key in MAIL_KEYS if values.get(key)]
    if not given:
        return None
    if len(given) != len(MAIL_KEYS):
        raise SetupError("Give both AGENT_MAIL_ADDRESS and AGENT_MAIL_APP_PASSWORD, or neither.")
    address = values["AGENT_MAIL_ADDRESS"]
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", address):
        raise SetupError("AGENT_MAIL_ADDRESS must be an email address.")
    # Google shows app passwords in groups of four letters; the spaces are not part of it.
    password = values["AGENT_MAIL_APP_PASSWORD"].replace(" ", "")
    if not re.fullmatch(r"[A-Za-z0-9]{8,64}", password):
        raise SetupError("AGENT_MAIL_APP_PASSWORD must be an app password (letters and digits).")
    return {"AGENT_MAIL_ADDRESS": address, "AGENT_MAIL_APP_PASSWORD": password}


def install_mail(mail, mail_dir):
    """Write the account file that tools/agent-mail reads, private to this user."""
    path = mail_dir / "account.env"
    mail_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    mail_dir.chmod(0o700)
    private_write(path, "".join(f"{key}={value}\n" for key, value in mail.items()))
    print("Installed the mail account for the agent-mail tool (read-only access).")


def validate_codex_auth(auth):
    if not isinstance(auth, dict) or auth.get("OPENAI_API_KEY"):
        raise SetupError("Codex credentials must use ChatGPT login, not an API key.")
    if auth.get("auth_mode") not in (None, "chatgpt"):
        raise SetupError("Codex credentials must use ChatGPT login.")
    tokens = auth.get("tokens")
    if not isinstance(tokens, dict) or any(
        not isinstance(tokens.get(key), str) or not tokens[key].strip()
        for key in ("id_token", "access_token", "refresh_token")
    ):
        raise SetupError("Codex credentials need the complete ChatGPT login token set.")


def check_path(path, directory=False):
    if path.is_symlink():
        raise SetupError("A credential destination is a symlink; use a regular path.")
    if path.exists():
        info = path.stat()
        valid_type = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
        if info.st_uid != os.getuid() or not valid_type:
            raise SetupError("Credential destinations must belong to the current user and have the correct type.")


def private_write(path, text):
    # Replace atomically, with private permissions even while the file is being written.
    fd, name = tempfile.mkstemp(prefix=".agent-auth-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(text)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def codex_config(text):
    config = tomllib.loads(text)
    required = {"forced_login_method": "chatgpt", "cli_auth_credentials_store": "file"}
    # Preserve existing TOML verbatim. Conflicting explicit settings require a conscious edit.
    for key, expected in required.items():
        if key in config and config[key] != expected:
            raise SetupError(f"Set {key} = {json.dumps(expected)} in the VM's Codex config first.")
    if config.get("model_provider", "openai") != "openai":
        raise SetupError("The VM's Codex model_provider must be openai for this subscription setup.")
    prefix = "".join(f"{key} = {json.dumps(value)}\n" for key, value in required.items() if key not in config)
    return prefix + text


def has_full_login(claude_dir):
    """Whether Claude Code has its own sign-in (`claude auth login`) in claude_dir.

    Remote control needs it; the long-lived token from `claude setup-token` is limited to
    model requests. Where it exists, the token must not be set as well: it would win.
    """
    try:
        oauth = json.loads((claude_dir / ".credentials.json").read_text()).get("claudeAiOauth") or {}
    except (OSError, ValueError, AttributeError):
        return False
    return isinstance(oauth.get("refreshToken"), str) and bool(oauth["refreshToken"])


def install_credentials(env_file, claude_dir, codex_dir, replace_codex, mail_dir=None):
    token, auth, gh_token, mail = read_env(env_file)
    if gh_token and not shutil.which("gh"):
        raise SetupError("gh is missing; run setup-agent-vm.sh first, or remove GH_TOKEN from the input.")
    settings_path = claude_dir / "settings.json"
    config_path = codex_dir / "config.toml"
    auth_path = codex_dir / "auth.json"
    # Validate every input and destination before changing agent configuration.
    for directory in (claude_dir, codex_dir):
        check_path(directory, directory=True)
    mail_dir = mail_dir or Path.home() / ".config/agent-mail"
    for path in (settings_path, config_path, auth_path):
        check_path(path)
    if mail:
        check_path(mail_dir, directory=True)
        check_path(mail_dir / "account.env")
    settings = json.loads(settings_path.read_text()) if settings_path.exists() else {}
    if not isinstance(settings, dict) or not isinstance(settings.get("env", {}), dict):
        raise SetupError("Claude user settings must contain a JSON object and an env object.")
    env = settings.setdefault("env", {})
    if any(env.get(key) for key in CONFLICTING_ENV) or settings.get("apiKeyHelper"):
        raise SetupError("Remove API/cloud credentials from Claude user settings first.")
    if settings.get("forceLoginMethod", "claudeai") != "claudeai":
        raise SetupError("Remove the conflicting forceLoginMethod from Claude user settings first.")
    full_login = has_full_login(claude_dir)
    if full_login:
        env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
    else:
        env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    settings["forceLoginMethod"] = "claudeai"
    config = codex_config(config_path.read_text() if config_path.exists() else "")
    preserve_codex = auth_path.exists() and not replace_codex
    if preserve_codex:
        # A running Codex refreshes its cache. Do not restore stale refresh tokens on a rerun.
        validate_codex_auth(json.loads(auth_path.read_text()))
    for directory in (claude_dir, codex_dir):
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        directory.chmod(0o700)
    private_write(settings_path, json.dumps(settings, indent=2) + "\n")
    private_write(config_path, config)
    if preserve_codex:
        auth_path.chmod(0o600)
        print("Kept existing Codex ChatGPT credentials (including any refreshed tokens).")
    else:
        private_write(auth_path, json.dumps(auth, indent=2) + "\n")
    print("Installed subscription credentials with private file permissions.")
    if full_login:
        print("Claude Code keeps its own sign-in (remote control needs it); the long-lived token was not set.")
    if mail:
        install_mail(mail, mail_dir)
    return gh_token


def install_gh_token(gh_token):
    # The token goes to gh on stdin only, never through arguments or the environment.
    # --insecure-storage keeps it in gh's private hosts.yml, so it also works over SSH
    # and for agents that run without an unlocked desktop keyring.
    env = {key: value for key, value in os.environ.items() if key not in GH_TOKEN_ENV}
    steps = (
        (["auth", "login", "--hostname", "github.com", "--with-token", "--insecure-storage"], gh_token + "\n"),
        (["auth", "setup-git", "--hostname", "github.com"], ""),
    )
    for args, stdin_text in steps:
        try:
            result = subprocess.run(
                ["gh", *args], env=env, cwd=Path.home(), input=stdin_text,
                capture_output=True, text=True, timeout=60, check=False,
            )
            accepted = result.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            accepted = False
        # Never forward gh output: it can echo account names or the token.
        if not accepted:
            raise SetupError("gh did not accept GH_TOKEN; check that it is valid, unexpired and has the scopes in the README.")
    print("Signed gh in with GH_TOKEN and set it up as the git credential helper.")


def check_auth(claude_dir, codex_dir):
    failures = []
    env = dict(os.environ, CLAUDE_CONFIG_DIR=str(claude_dir), CODEX_HOME=str(codex_dir))
    # Start outside the repository to avoid project configuration affecting the checks.
    for tool, args in (("claude", ["auth", "status"]), ("codex", ["login", "status"])):
        try:
            result = subprocess.run(
                [tool, *args], env=env, cwd=Path.home(), capture_output=True, text=True,
                timeout=45, check=False,
            )
            if tool == "claude":
                status = json.loads(result.stdout)
                valid = isinstance(status, dict) and status.get("loggedIn") is True and status.get("authMethod") in ("claude.ai", "oauth_token")
            else:
                valid = "chatgpt" in (result.stdout + result.stderr).lower()
            valid = result.returncode == 0 and valid
        except (OSError, subprocess.TimeoutExpired, ValueError):
            valid = False
        # Never forward CLI output: it can contain account identifiers or credentials.
        print(f"{tool}: {'subscription login recognized' if valid else 'authentication check FAILED'}")
        if not valid:
            failures.append(tool)
    if failures:
        raise SetupError("Login checks failed. Credentials may be expired or overridden; inspect the tool locally and renew if needed.")
    print("Local login checks passed. No paid model request was made; server access and remaining quota were not tested.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("env_file", nargs="?", type=Path, help="subscription .env transferred over SSH")
    parser.add_argument("--check", action="store_true", help="only check installed subscription logins")
    parser.add_argument("--replace-codex-auth", action="store_true", help="replace an existing cache with a freshly authorized login")
    args = parser.parse_args()
    if args.check and (args.env_file or args.replace_codex_auth):
        parser.error("--check does not accept a credential file or --replace-codex-auth")
    if not args.check and not args.env_file:
        parser.error("provide a .env path, or use --check")
    if os.geteuid() == 0:
        raise SetupError("Run as the normal VM user, not root or sudo.")
    conflicts = [key for key in CONFLICTING_ENV if os.environ.get(key)]
    if conflicts:
        raise SetupError("Unset competing API/cloud credential variables first: " + ", ".join(conflicts))
    for tool in ("claude", "codex"):
        if not shutil.which(tool):
            raise SetupError(f"{tool} is missing; run setup-agent-vm.sh first.")
    claude_dir = Path(os.environ.get("CLAUDE_CONFIG_DIR", str(Path.home() / ".claude"))).expanduser().absolute()
    codex_dir = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))).expanduser().absolute()
    if not args.check:
        gh_token = install_credentials(args.env_file, claude_dir, codex_dir, args.replace_codex_auth)
        if gh_token:
            install_gh_token(gh_token)
    check_auth(claude_dir, codex_dir)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (SetupError, OSError, ValueError, UnicodeError) as error:
        # Parser exception messages may include snippets of secret input; never print them.
        message = str(error) if isinstance(error, SetupError) else "Cannot read or write credentials/configuration; check paths, permissions and JSON/TOML syntax."
        print("ERROR: " + message, file=sys.stderr)
        sys.exit(1)
