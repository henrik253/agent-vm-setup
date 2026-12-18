import base64
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("setup_agent_auth", ROOT / "scripts/setup_agent_auth.py")
auth_setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(auth_setup)


class SubscriptionAuthTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.claude_dir = self.home / ".claude"
        self.codex_dir = self.home / ".codex"
        self.env_file = self.home / "credentials.env"
        self.token = "sk-ant-oat01-FAKE-SUBSCRIPTION-TOKEN"
        self.auth = {
            "auth_mode": "chatgpt", "OPENAI_API_KEY": None,
            "tokens": {"access_token": "fake-access", "id_token": "fake-id", "refresh_token": "fake-refresh"},
            "last_refresh": "2026-11-03T00:00:00Z",
        }
        self.write_env()

    def write_env(self, auth=None):
        encoded = base64.b64encode(json.dumps(self.auth if auth is None else auth).encode()).decode()
        self.env_file.write_text(f"CLAUDE_CODE_OAUTH_TOKEN={self.token}\nCODEX_AUTH_JSON_B64={encoded}\n")

    def install(self, replace=False):
        auth_setup.install_credentials(self.env_file, self.claude_dir, self.codex_dir, replace)

    def test_install_private_subscription_configuration(self):
        self.install()
        settings = json.loads((self.claude_dir / "settings.json").read_text())
        self.assertEqual(settings["env"]["CLAUDE_CODE_OAUTH_TOKEN"], self.token)
        self.assertEqual(settings["forceLoginMethod"], "claudeai")
        self.assertEqual(json.loads((self.codex_dir / "auth.json").read_text()), self.auth)
        for directory in (self.claude_dir, self.codex_dir):
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
            for path in directory.iterdir():
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.env_file.stat().st_mode & 0o777, 0o600)

    def test_a_full_claude_sign_in_is_not_overridden_by_the_token(self):
        # Remote control needs the full sign-in; the long-lived token would win over it.
        self.claude_dir.mkdir(mode=0o700)
        (self.claude_dir / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {"refreshToken": "r"}}))
        (self.claude_dir / "settings.json").write_text(json.dumps({"env": {"CLAUDE_CODE_OAUTH_TOKEN": "old", "OTHER": "kept"}}))
        self.install()
        settings = json.loads((self.claude_dir / "settings.json").read_text())
        self.assertEqual(settings["env"], {"OTHER": "kept"})
        self.assertEqual(settings["forceLoginMethod"], "claudeai")
        self.assertEqual(json.loads((self.codex_dir / "auth.json").read_text()), self.auth)

    def test_preserves_unrelated_json_and_toml_settings(self):
        self.claude_dir.mkdir()
        self.codex_dir.mkdir()
        (self.claude_dir / "settings.json").write_text(json.dumps({"theme": "dark", "env": {"OTHER": "kept"}}))
        toml = '# retained comment\nmodel = "example-model"\n[projects."/work"]\ntrust_level = "trusted"\n'
        (self.codex_dir / "config.toml").write_text(toml)
        self.install()
        settings = json.loads((self.claude_dir / "settings.json").read_text())
        self.assertEqual(settings["theme"], "dark")
        self.assertEqual(settings["env"]["OTHER"], "kept")
        text = (self.codex_dir / "config.toml").read_text()
        self.assertTrue(text.endswith(toml))
        self.assertEqual(auth_setup.tomllib.loads(text)["forced_login_method"], "chatgpt")

    def test_rerun_preserves_refreshed_codex_tokens(self):
        self.install()
        path = self.codex_dir / "auth.json"
        refreshed = json.loads(path.read_text())
        refreshed["tokens"]["refresh_token"] = "newly-rotated-token"
        path.write_text(json.dumps(refreshed))
        before_config = (self.codex_dir / "config.toml").read_text()
        self.install()
        self.assertEqual(json.loads(path.read_text()), refreshed)
        self.assertEqual((self.codex_dir / "config.toml").read_text(), before_config)
        self.install(replace=True)
        self.assertEqual(json.loads(path.read_text()), self.auth)

    def test_accepts_crlf_quotes_and_export(self):
        text = self.env_file.read_text().splitlines()
        self.env_file.write_bytes(("# comment\r\nexport " + text[0].replace("=", "='", 1) + "'\r\n" + text[1].replace("=", '=\"', 1) + '"\r\n').encode())
        self.install()

    def test_rejects_dotenv_shell_code_without_executing(self):
        marker = self.home / "must-not-exist"
        self.env_file.write_text(f"CLAUDE_CODE_OAUTH_TOKEN=$(touch {marker})\nCODEX_AUTH_JSON_B64=invalid\n")
        with self.assertRaises(auth_setup.SetupError):
            self.install()
        self.assertFalse(marker.exists())
        self.assertFalse(self.claude_dir.exists())

    def test_rejects_duplicate_missing_unknown_and_invalid_base64(self):
        original = self.env_file.read_text()
        for content in (
            original + f"CLAUDE_CODE_OAUTH_TOKEN={self.token}\n",
            original.splitlines()[0],
            original + "OPENAI_API_KEY=must-not-be-used\n",
            f"CLAUDE_CODE_OAUTH_TOKEN={self.token}\nCODEX_AUTH_JSON_B64=not-base64!\n",
        ):
            with self.subTest(content_type=content.count("\n")):
                self.env_file.write_text(content)
                with self.assertRaises(auth_setup.SetupError):
                    self.install()
                self.assertFalse(self.claude_dir.exists())

    def test_rejects_api_key_and_incomplete_codex_cache(self):
        for payload in (
            {"OPENAI_API_KEY": "fake-api-key"},
            dict(self.auth, OPENAI_API_KEY="fake-api-key"),
            dict(self.auth, auth_mode="apikey"),
            {"auth_mode": "chatgpt", "tokens": {"access_token": "incomplete"}},
        ):
            with self.subTest(mode=payload.get("auth_mode")):
                self.write_env(payload)
                with self.assertRaises(auth_setup.SetupError):
                    self.install()
                self.assertFalse(self.claude_dir.exists())

    def test_rejects_conflicting_settings_before_any_agent_write(self):
        self.codex_dir.mkdir()
        path = self.codex_dir / "config.toml"
        for text in ('forced_login_method = "api"\n', 'cli_auth_credentials_store = "keyring"\n', 'model_provider = "other"\n'):
            path.write_text(text)
            with self.assertRaises(auth_setup.SetupError):
                self.install()
            self.assertFalse(self.claude_dir.exists())
            self.assertEqual(path.read_text(), text)

    def test_rejects_claude_api_configuration(self):
        self.claude_dir.mkdir()
        path = self.claude_dir / "settings.json"
        for settings in ({"env": {"ANTHROPIC_API_KEY": "fake-key"}}, {"apiKeyHelper": "some-command"}):
            path.write_text(json.dumps(settings))
            before = path.read_text()
            with self.assertRaises(auth_setup.SetupError):
                self.install()
            self.assertEqual(path.read_text(), before)
            self.assertFalse(self.codex_dir.exists())

    def test_refuses_symlink_input_and_destination(self):
        linked = self.home / "linked.env"
        linked.symlink_to(self.env_file)
        with self.assertRaises(auth_setup.SetupError):
            auth_setup.read_env(linked)
        target = self.home / "outside.json"
        target.write_text("{}")
        self.claude_dir.mkdir()
        (self.claude_dir / "settings.json").symlink_to(target)
        with self.assertRaises(auth_setup.SetupError):
            self.install()
        self.assertEqual(target.read_text(), "{}")

    def add_github_token(self, value="github_pat_FAKE_token_123"):
        with self.env_file.open("a") as stream:
            stream.write(f"GH_TOKEN={value}\n")
        return value

    def test_optional_github_token_is_parsed_and_validated(self):
        self.assertIsNone(auth_setup.read_env(self.env_file)[2])
        gh_token = self.add_github_token()
        self.assertEqual(auth_setup.read_env(self.env_file)[2], gh_token)
        self.write_env()
        self.add_github_token("not-a-token!")
        with self.assertRaises(auth_setup.SetupError):
            auth_setup.read_env(self.env_file)

    def test_github_token_without_gh_fails_before_any_write(self):
        self.add_github_token()
        with mock.patch.object(auth_setup.shutil, "which", return_value=None):
            with self.assertRaises(auth_setup.SetupError):
                self.install()
        self.assertFalse(self.claude_dir.exists())
        self.assertFalse(self.codex_dir.exists())

    def fake_cli_environment(self, failure=False):
        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        program = '''#!/usr/bin/env python3
import json, os, pathlib, sys, tomllib
tool = pathlib.Path(sys.argv[0]).name
if os.environ.get("FAKE_FAIL"):
    print("SECRET-THAT-MUST-NOT-BE-LOGGED", file=sys.stderr)
    sys.exit(1)
if tool == "gh":
    call = {
        "args": sys.argv[1:], "stdin": sys.stdin.read(),
        "token_in_env": any(os.environ.get(name) for name in ("GH_TOKEN", "GITHUB_TOKEN")),
    }
    with (pathlib.Path(os.environ["HOME"]) / "gh-calls.jsonl").open("a") as stream:
        stream.write(json.dumps(call) + "\\n")
    print("GH-OUTPUT-THAT-MUST-NOT-BE-LOGGED")
    sys.exit(1 if os.environ.get("FAKE_GH_FAIL") else 0)
if tool == "claude":
    data = json.loads((pathlib.Path(os.environ["CLAUDE_CONFIG_DIR"]) / "settings.json").read_text())
    assert data["forceLoginMethod"] == "claudeai"
    assert data["env"]["CLAUDE_CODE_OAUTH_TOKEN"].startswith("sk-ant-oat01-")
    print(json.dumps({"loggedIn": True, "authMethod": "oauth_token"}))
else:
    home = pathlib.Path(os.environ["CODEX_HOME"])
    config = tomllib.loads((home / "config.toml").read_text())
    assert config["forced_login_method"] == "chatgpt"
    assert config["cli_auth_credentials_store"] == "file"
    data = json.loads((home / "auth.json").read_text())
    assert data["auth_mode"] == "chatgpt" and not data.get("OPENAI_API_KEY")
    print("Logged in using ChatGPT", file=sys.stderr)
'''
        for tool in ("claude", "codex", "gh"):
            path = bin_dir / tool
            path.write_text(program)
            path.chmod(0o700)
        env = {
            "HOME": str(self.home),
            "PATH": os.pathsep.join([str(bin_dir), str(Path(sys.executable).parent), "/usr/bin", "/bin"]),
        }
        if failure:
            env["FAKE_FAIL"] = "1"
        return env

    def run_entrypoint(self, env, *args):
        return subprocess.run(
            [shutil.which("bash"), str(ROOT / "setup-agent-auth.sh"), *map(str, args)],
            env=env, capture_output=True, text=True, check=False,
        )

    @unittest.skipIf(os.geteuid() == 0, "entrypoint intentionally rejects root")
    def test_ssh_entrypoint_and_repeatable_status_check(self):
        env = self.fake_cli_environment()
        result = self.run_entrypoint(env, self.env_file)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("subscription login recognized", result.stdout)
        self.assertNotIn(self.token, result.stdout + result.stderr)
        self.env_file.unlink()
        result = self.run_entrypoint(env, "--check")
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipIf(os.geteuid() == 0, "entrypoint intentionally rejects root")
    def test_status_failure_is_nonzero_and_cli_output_is_redacted(self):
        result = self.run_entrypoint(self.fake_cli_environment(failure=True), self.env_file)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FAILED", result.stdout)
        self.assertNotIn("SECRET-THAT-MUST-NOT-BE-LOGGED", result.stdout + result.stderr)
        self.assertNotIn(self.token, result.stdout + result.stderr)

    @unittest.skipIf(os.geteuid() == 0, "entrypoint intentionally rejects root")
    def test_competing_environment_api_key_is_rejected_without_printing_value(self):
        env = self.fake_cli_environment()
        env["OPENAI_API_KEY"] = "PRIVATE-FAKE-API-KEY"
        result = self.run_entrypoint(env, self.env_file)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(env["OPENAI_API_KEY"], result.stdout + result.stderr)
        self.assertFalse(self.claude_dir.exists())

    def gh_calls(self):
        return [json.loads(line) for line in (self.home / "gh-calls.jsonl").read_text().splitlines()]

    @unittest.skipIf(os.geteuid() == 0, "entrypoint intentionally rejects root")
    def test_github_token_reaches_gh_on_stdin_only(self):
        gh_token = self.add_github_token()
        env = self.fake_cli_environment()
        env["GH_TOKEN"] = "ambient-token-that-must-be-stripped"
        result = self.run_entrypoint(env, self.env_file)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.gh_calls()
        self.assertEqual([call["args"][:2] for call in calls], [["auth", "login"], ["auth", "setup-git"]])
        self.assertIn("--with-token", calls[0]["args"])
        self.assertIn("--insecure-storage", calls[0]["args"])
        self.assertEqual(calls[0]["stdin"], gh_token + "\n")
        self.assertEqual(calls[1]["stdin"], "")
        for call in calls:
            self.assertNotIn(gh_token, call["args"])
            self.assertFalse(call["token_in_env"])
        output = result.stdout + result.stderr
        self.assertNotIn(gh_token, output)
        self.assertNotIn("GH-OUTPUT-THAT-MUST-NOT-BE-LOGGED", output)
        self.assertIn("subscription login recognized", result.stdout)

    @unittest.skipIf(os.geteuid() == 0, "entrypoint intentionally rejects root")
    def test_without_github_token_gh_is_never_called(self):
        result = self.run_entrypoint(self.fake_cli_environment(), self.env_file)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.home / "gh-calls.jsonl").exists())

    @unittest.skipIf(os.geteuid() == 0, "entrypoint intentionally rejects root")
    def test_rejected_github_token_is_nonzero_and_redacted(self):
        gh_token = self.add_github_token()
        env = self.fake_cli_environment()
        env["FAKE_GH_FAIL"] = "1"
        result = self.run_entrypoint(env, self.env_file)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.gh_calls()), 1)
        output = result.stdout + result.stderr
        self.assertIn("gh did not accept GH_TOKEN", output)
        self.assertNotIn(gh_token, output)
        self.assertNotIn("GH-OUTPUT-THAT-MUST-NOT-BE-LOGGED", output)


if __name__ == "__main__":
    unittest.main()
