from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from provider_contract.fixture_tool import ToolRefusedError, read_fixture_line  # noqa: E402
from provider_contract.probe import chat_url, default_ssl_context, load_config  # noqa: E402
from provider_contract.redact import redact  # noqa: E402
from provider_contract.suite import run_suite  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "code-index-045"


class TestProviderContract(unittest.TestCase):
    def test_example_config_keeps_cloud_off_and_has_no_secret(self) -> None:
        path = ROOT / "configs" / "providers" / "gigachat.example.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertIs(payload["cloud_mode"], False)
        self.assertNotIn("authorization_key", payload)
        self.assertNotIn("access_token", payload)
        config = load_config(path)
        self.assertFalse(config.cloud_mode)
        self.assertEqual(config.wire, "gigachat_functions")
        self.assertEqual(config.secret_env, "GIGACHAT_AUTHORIZATION_KEY")

    def test_tls_verification_stays_enabled(self) -> None:
        context = default_ssl_context()
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode.name, "CERT_REQUIRED")

    def test_deepseek_example_config_keeps_cloud_off(self) -> None:
        path = ROOT / "configs" / "providers" / "deepseek.example.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertIs(payload["cloud_mode"], False)
        self.assertNotIn("api_key", payload)
        config = load_config(path)
        self.assertEqual(config.wire, "openai_chat_tools")
        self.assertEqual(config.model, "deepseek-flash")
        self.assertEqual(config.secret_env, "DEEPSEEK_API_KEY")
        self.assertEqual(config.thinking, "disabled")

    def test_chat_url_keeps_the_provider_base_path(self) -> None:
        self.assertEqual(chat_url("https://api.giga.chat/v1"), "https://api.giga.chat/v1/chat/completions")
        self.assertEqual(chat_url("https://api.deepseek.com"), "https://api.deepseek.com/chat/completions")

    def test_fixture_tool_returns_owner_path_and_line(self) -> None:
        result = read_fixture_line(
            FIXTURE,
            {"path": "CommonModules/ПилотИндекса/Ext/Module.bsl", "line": 2},
        )
        source = (FIXTURE / "CommonModules" / "ПилотИндекса" / "Ext" / "Module.bsl").read_text(encoding="utf-8")
        self.assertEqual(result["owner"], "base")
        self.assertEqual(result["path"], "CommonModules/ПилотИндекса/Ext/Module.bsl")
        self.assertEqual(result["line"], 2)
        self.assertEqual(result["text"], source.splitlines()[1])

    def test_fixture_tool_refuses_parent_path(self) -> None:
        with self.assertRaises(ToolRefusedError):
            read_fixture_line(FIXTURE, {"path": "../Configuration.xml", "line": 1})

    def test_redact_removes_key_and_token(self) -> None:
        text = "Authorization: Basic secret-key Bearer secret-token"
        cleaned = redact(text, ["secret-key", "secret-token"])
        self.assertNotIn("secret-key", cleaned)
        self.assertNotIn("secret-token", cleaned)

    def test_mock_suite_passes_without_live_calls(self) -> None:
        report = run_suite(ROOT)
        providers = {item["provider"]: item for item in report["providers"]}
        self.assertEqual(set(providers), {"gigachat", "deepseek"})
        for name in ("gigachat", "deepseek"):
            self.assertEqual(providers[name]["mock"], "MOCK_PASS")
            self.assertEqual(providers[name]["live"], "LIVE_NOT_RUN")
            failed = [item for item in providers[name]["scenarios"] if item["status"] != "PASS"]
            self.assertEqual(failed, [])

    def test_command_writes_report_without_secrets(self) -> None:
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            json_report = Path(tmp) / "report.json"
            markdown_report = Path(tmp) / "report.md"
            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "31_run_provider_contract.py"),
                    "--json-report",
                    str(json_report),
                    "--markdown-report",
                    str(markdown_report),
                ],
                cwd=ROOT,
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            combined = result.stdout + json_report.read_text(encoding="utf-8") + markdown_report.read_text(encoding="utf-8")
            self.assertIn("MOCK_PASS", combined)
            self.assertIn("LIVE_NOT_RUN", combined)
            self.assertNotIn("synthetic-gigachat-authorization-key", combined)
            self.assertNotIn("synthetic-deepseek-api-key", combined)
            self.assertNotIn("synthetic-access-token-1", combined)
            self.assertNotIn("synthetic-access-token-2", combined)


if __name__ == "__main__":
    unittest.main()
