from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from provider_contract.fixture_tool import ToolRefusedError, read_fixture_line  # noqa: E402
from provider_contract.probe import _evidence_present, chat_url, default_ssl_context, load_config, run_probe  # noqa: E402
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

    def test_final_evidence_requires_exact_fields(self) -> None:
        result = {"owner": "base", "path": "synthetic.bsl", "line": 2, "text": "TEST = 1;"}
        self.assertTrue(_evidence_present("owner=base\npath=synthetic.bsl\nline=2\ntext=TEST = 1;", result))
        for incorrect in (
            "owner=database\npath=synthetic.bsl\nline=2\ntext=TEST = 1;",
            "owner=base\npath=synthetic.bsl\nline=12\ntext=TEST = 1;",
            "owner=base\npath=synthetic.bsl.bak\nline=2\ntext=TEST = 1;",
            "owner=base\npath=synthetic.bsl\nline=2\ntext=TEST = 1; # extra",
            "owner=base\npath=synthetic.bsl\nline=0\ntext=TEST = 1;",
            "owner=base\npath=synthetic.bsl\nline=2\nline=12\ntext=TEST = 1;",
            "owner=base\npath=synthetic.bsl\nline=2.0\ntext=TEST = 1;",
        ):
            self.assertFalse(_evidence_present(incorrect, result), incorrect)
        for invalid_line in (True, 0, -1, "2"):
            self.assertFalse(
                _evidence_present("owner=base\npath=synthetic.bsl\nline=2\ntext=TEST = 1;", {**result, "line": invalid_line})
            )

    def test_final_without_execution_is_not_success(self) -> None:
        config = load_config(ROOT / "configs" / "providers" / "deepseek.example.json").with_overrides(
            cloud_mode=True, chat_base_url="http://127.0.0.1:1"
        )
        expected = read_fixture_line(FIXTURE, {"path": "CommonModules/ПилотИндекса/Ext/Module.bsl", "line": 2})
        answer = "\n".join(f"{key}={value}" for key, value in expected.items())
        response = {"choices": [{"message": {"role": "assistant", "content": answer}, "finish_reason": "stop"}]}
        with patch("provider_contract.probe.post", return_value=(200, json.dumps(response))):
            outcome = run_probe(config, FIXTURE, "synthetic-key")
        self.assertEqual(outcome.kind, "final_missing_tool")
        self.assertEqual(outcome.executed, [])

    def test_tool_calling_another_line_cannot_count_as_success(self) -> None:
        config = load_config(ROOT / "configs" / "providers" / "deepseek.example.json").with_overrides(
            cloud_mode=True, chat_base_url="http://127.0.0.1:1"
        )
        path = "CommonModules/ПилотИндекса/Ext/Module.bsl"
        another_line = read_fixture_line(FIXTURE, {"path": path, "line": 1})
        answer = "\n".join(f"{key}={value}" for key, value in another_line.items())
        call = {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "synthetic-id",
                    "type": "function",
                    "function": {"name": "read_fixture_line", "arguments": json.dumps({"path": path, "line": 1})},
                }
            ],
        }
        responses = [
            (200, json.dumps({"choices": [{"message": call, "finish_reason": "tool_calls"}]})),
            (
                200,
                json.dumps({"choices": [{"message": {"role": "assistant", "content": answer}, "finish_reason": "stop"}]}),
            ),
        ]
        with patch("provider_contract.probe.post", side_effect=responses) as post:
            outcome = run_probe(config, FIXTURE, "synthetic-key")
        self.assertEqual(outcome.kind, "contract_error")
        self.assertEqual(outcome.executed, [])
        self.assertEqual(post.call_count, 1)

    def test_documented_gigachat_function_call_without_id_roundtrips(self) -> None:
        config = load_config(ROOT / "configs" / "providers" / "gigachat.example.json").with_overrides(
            cloud_mode=True,
            chat_base_url="http://127.0.0.1:1/v1",
            oauth_url="http://127.0.0.1:1/api/v2/oauth",
        )
        path = "CommonModules/ПилотИндекса/Ext/Module.bsl"
        expected = read_fixture_line(FIXTURE, {"path": path, "line": 2})
        function_call = {"name": "read_fixture_line", "arguments": {"path": path, "line": 2}}
        state_id = "synthetic-state"
        answer = "\n".join(f"{key}={value}" for key, value in expected.items())

        def response(message: dict, finish_reason: str) -> tuple[int, str]:
            return 200, json.dumps({"choices": [{"message": message, "finish_reason": finish_reason}]})

        responses = [
            (200, json.dumps({"access_token": "synthetic-token"})),
            response(
                {
                    "role": "assistant",
                    "content": "",
                    "function_call": function_call,
                    "functions_state_id": state_id,
                },
                "function_call",
            ),
            response({"role": "assistant", "content": answer}, "stop"),
        ]
        with patch("provider_contract.probe.post", side_effect=responses) as post:
            outcome = run_probe(config, FIXTURE, "synthetic-key")

        self.assertEqual(outcome.kind, "final", outcome.error)
        self.assertEqual(len(outcome.executed), 1)
        self.assertIsNone(outcome.executed[0]["call_id"])
        self.assertEqual(outcome.executed[0]["state_id"], state_id)
        self.assertEqual(post.call_count, 3)
        followup = json.loads(post.call_args_list[-1].args[2])
        assistant, result = followup["messages"][-2:]
        self.assertEqual(assistant["function_call"], function_call)
        self.assertNotIn("id", assistant["function_call"])
        self.assertEqual(assistant["functions_state_id"], state_id)
        self.assertEqual(result["role"], "function")
        self.assertEqual(json.loads(result["content"]), expected)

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
