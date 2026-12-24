from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .fixture_tool import SAMPLE_LINE, SAMPLE_PATH, TOOL_NAME, read_fixture_line
from .mock_server import CALL_ID, STATE_ID, TOKEN_A, TOKEN_B, MockServer, RecordedRequest
from .probe import (
    SYSTEM_PROMPT,
    USER_PROMPT,
    ProviderConfig,
    chat_url,
    default_ssl_context,
    load_config,
    run_probe,
)
from .redact import redact

SYNTHETIC_SECRET = {
    "gigachat": "synthetic-gigachat-authorization-key",
    "deepseek": "synthetic-deepseek-api-key",
}


@dataclass
class ScenarioResult:
    name: str
    status: str
    detail: str
    checks: dict[str, Any] = field(default_factory=dict)


def _expect(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _local(config: ProviderConfig, server: MockServer, *, cloud_mode: bool) -> ProviderConfig:
    if config.wire == "gigachat_functions":
        return config.with_overrides(
            cloud_mode=cloud_mode,
            chat_base_url=server.origin + "/v1",
            oauth_url=server.origin + "/api/v2/oauth",
        )
    if config.wire == "openai_chat_tools":
        return config.with_overrides(cloud_mode=cloud_mode, chat_base_url=server.origin)
    raise AssertionError(f"no loopback mapping for wire {config.wire}")


def _secrets(config: ProviderConfig) -> list[str]:
    secret = SYNTHETIC_SECRET.get(config.provider)
    if not secret:
        raise AssertionError(f"no synthetic secret for {config.provider}")
    return [secret, TOKEN_A, TOKEN_B]


def _assert_no_secrets(text: str, secrets: list[str], where: str) -> None:
    for secret in secrets:
        if secret and secret in text:
            raise AssertionError(f"secret appeared in {where}")


def _chat_records(server: MockServer) -> list[RecordedRequest]:
    return [item for item in server.script.records if item.path.rstrip("/").endswith("/chat/completions")]


def _oauth_records(server: MockServer) -> list[RecordedRequest]:
    return [item for item in server.script.records if item.path.rstrip("/").endswith("/oauth")]


def _expected_line(fixture: Path) -> dict[str, Any]:
    return read_fixture_line(fixture, {"path": SAMPLE_PATH, "line": SAMPLE_LINE})


def _check_gigachat_roundtrip(server: MockServer, fixture: Path, outcome_text: str) -> dict[str, Any]:
    expected = _expected_line(fixture)
    oauth = _oauth_records(server)
    chats = _chat_records(server)
    _expect(len(oauth) == 1, "roundtrip must exchange the authorization key once")
    _expect(len(chats) == 2, "roundtrip must be one tool call and one final answer")
    auth = oauth[0].header("Authorization")
    _expect(auth.startswith("Basic "), "GigaChat oauth must use Authorization: Basic")
    _expect(not auth.startswith("Bearer "), "GigaChat oauth must not send the authorization key as Bearer")
    form = oauth[0].form_body()
    _expect(form.get("scope") == ["GIGACHAT_API_PERS"], "oauth scope must match the example config")
    rquid = oauth[0].header("RqUID")
    uuid.UUID(rquid)
    _expect(chats[0].header("Authorization") == f"Bearer {TOKEN_A}", "chat must use the access token, not the key")
    first = chats[0].json_body()
    _expect("tools" not in first and "tool_choice" not in first, "GigaChat request must not use the tools field")
    _expect(first.get("function_call") == "auto", "GigaChat request must set function_call auto")
    functions = first.get("functions")
    _expect(
        isinstance(functions, list) and functions and functions[0].get("name") == TOOL_NAME,
        "functions must name the one tool",
    )
    _expect(first.get("model") == "GigaChat", "model must come from the provider config")
    follow = chats[1].json_body()
    messages = follow.get("messages")
    _expect(isinstance(messages, list) and len(messages) >= 4, "follow-up must include the function result")
    assistant = messages[-2]
    function_message = messages[-1]
    _expect(isinstance(assistant, dict) and isinstance(function_message, dict), "follow-up messages must be objects")
    _expect(assistant.get("functions_state_id") == STATE_ID, "functions_state_id was lost")
    function_call = assistant.get("function_call")
    _expect(isinstance(function_call, dict) and function_call.get("id") == CALL_ID, "function_call.id was lost")
    _expect(function_call.get("name") == TOOL_NAME, "function name was lost")
    _expect(function_message.get("role") == "function", "GigaChat result must use role function")
    _expect(function_message.get("name") == TOOL_NAME, "function result name was lost")
    parsed = json.loads(str(function_message.get("content", "")))
    _expect(parsed == expected, "owner, path, or line was lost in the function result")
    _expect(expected["owner"] in outcome_text, "owner was lost in the final answer")
    _expect(expected["path"] in outcome_text, "path was lost in the final answer")
    _expect(str(expected["line"]) in outcome_text, "line number was lost in the final answer")
    _expect(expected["text"] in outcome_text, "line text was lost in the final answer")
    _expect(SAMPLE_PATH not in SYSTEM_PROMPT and expected["text"] not in USER_PROMPT, "prompt must not contain the answer")
    return {
        "call_id": CALL_ID,
        "functions_state_id": STATE_ID,
        "owner": expected["owner"],
        "path": expected["path"],
        "line": expected["line"],
        "text": expected["text"],
        "oauth_scheme": "Basic",
        "chat_scheme": "Bearer",
    }


def _check_openai_roundtrip(server: MockServer, fixture: Path, outcome_text: str, secret: str) -> dict[str, Any]:
    expected = _expected_line(fixture)
    _expect(server.script.oauth_count == 0, "DeepSeek must not exchange a token")
    chats = _chat_records(server)
    _expect(len(chats) == 2, "roundtrip must be one tool call and one final answer")
    _expect(chats[0].header("Authorization") == f"Bearer {secret}", "DeepSeek chat must send the API key as Bearer")
    first = chats[0].json_body()
    _expect("functions" not in first and "function_call" not in first, "DeepSeek request must not use GigaChat functions")
    _expect(first.get("tool_choice") == "auto", "DeepSeek request must set tool_choice auto")
    _expect(first.get("temperature") == 0.2, "DeepSeek request must keep the stock client temperature")
    _expect(first.get("thinking") == {"type": "disabled"}, "DeepSeek tool sample disables thinking")
    _expect(first.get("model") == "deepseek-flash", "model must come from the provider config")
    tools = first.get("tools")
    _expect(isinstance(tools, list) and tools and tools[0].get("type") == "function", "tools must use the function type")
    function = tools[0].get("function") if isinstance(tools[0], dict) else None
    _expect(isinstance(function, dict) and function.get("name") == TOOL_NAME, "tools must name the one tool")
    follow = chats[1].json_body()
    messages = follow.get("messages")
    _expect(isinstance(messages, list) and len(messages) >= 4, "follow-up must include the tool result")
    assistant = messages[-2]
    tool_message = messages[-1]
    _expect(isinstance(assistant, dict) and isinstance(tool_message, dict), "follow-up messages must be objects")
    tool_calls = assistant.get("tool_calls")
    _expect(isinstance(tool_calls, list) and tool_calls and isinstance(tool_calls[0], dict), "tool_calls were lost")
    _expect(tool_calls[0].get("id") == CALL_ID, "tool call id was lost")
    _expect(tool_message.get("role") == "tool", "DeepSeek result must use role tool")
    _expect(tool_message.get("tool_call_id") == CALL_ID, "tool_call_id was lost")
    parsed = json.loads(str(tool_message.get("content", "")))
    _expect(parsed == expected, "owner, path, or line was lost in the tool result")
    _expect(expected["owner"] in outcome_text, "owner was lost in the final answer")
    _expect(expected["path"] in outcome_text, "path was lost in the final answer")
    _expect(str(expected["line"]) in outcome_text, "line number was lost in the final answer")
    _expect(expected["text"] in outcome_text, "line text was lost in the final answer")
    return {
        "call_id": CALL_ID,
        "owner": expected["owner"],
        "path": expected["path"],
        "line": expected["line"],
        "text": expected["text"],
        "chat_scheme": "Bearer",
        "token_refresh": "not in the DeepSeek contract",
    }


def _scenario_roundtrip(config: ProviderConfig, fixture: Path) -> tuple[str, dict[str, Any]]:
    secrets = _secrets(config)
    server = MockServer("roundtrip", config.wire)
    try:
        outcome = run_probe(_local(config, server, cloud_mode=True), fixture, secrets[0])
        _expect(outcome.kind == "final", f"roundtrip ended as {outcome.kind}: {outcome.error}")
        if config.wire == "openai_chat_tools":
            checks = _check_openai_roundtrip(server, fixture, outcome.final_text, secrets[0])
        else:
            checks = _check_gigachat_roundtrip(server, fixture, outcome.final_text)
        _assert_no_secrets(outcome.log_text, secrets, "log")
        _expect(len(outcome.executed) == 1, "exactly one tool must execute")
        return "one read-only tool, call id, owner, path, and line preserved", checks
    finally:
        server.close()


def _scenario_openai_auth_error(config: ProviderConfig, fixture: Path) -> tuple[str, dict[str, Any]]:
    secrets = _secrets(config)
    server = MockServer("auth_error", config.wire)
    try:
        outcome = run_probe(_local(config, server, cloud_mode=True), fixture, secrets[0])
        _expect(outcome.kind == "authorization_error", f"auth error ended as {outcome.kind}")
        _expect(server.script.oauth_count == 0, "DeepSeek auth error must not start a token exchange")
        _expect(server.script.chat_count == 1, "DeepSeek 401 must not be retried")
        _assert_no_secrets(outcome.log_text, secrets, "log")
        _assert_no_secrets(outcome.error, secrets, "error")
        return "chat 401 stops without a token refresh", {"chat_calls": 1, "oauth_calls": 0}
    finally:
        server.close()


def _scenario_auth_error(config: ProviderConfig, fixture: Path) -> tuple[str, dict[str, Any]]:
    secrets = _secrets(config)
    server = MockServer("auth_error", config.wire)
    try:
        outcome = run_probe(_local(config, server, cloud_mode=True), fixture, secrets[0])
        _expect(outcome.kind == "authorization_error", f"auth error ended as {outcome.kind}")
        _expect(server.script.oauth_count == 1, "auth error must not retry oauth")
        _expect(server.script.chat_count == 0, "auth error must not call chat")
        _assert_no_secrets(outcome.log_text, secrets, "log")
        _assert_no_secrets(outcome.error, secrets, "error")
        return "oauth 401 stops before chat", {"oauth_calls": 1, "chat_calls": 0}
    finally:
        server.close()


def _scenario_expired_retry(config: ProviderConfig, fixture: Path) -> tuple[str, dict[str, Any]]:
    secrets = _secrets(config)
    server = MockServer("expired_then_ok", config.wire)
    try:
        outcome = run_probe(_local(config, server, cloud_mode=True), fixture, secrets[0])
        _expect(outcome.kind == "final", f"expired token ended as {outcome.kind}: {outcome.error}")
        oauth = _oauth_records(server)
        chats = _chat_records(server)
        _expect(len(oauth) == 2, "expired token must refresh once")
        _expect(len(chats) == 3, "expired token must retry the same chat once, then finish the tool round")
        _expect(chats[0].body == chats[1].body, "retry must resend the same chat body")
        _expect(chats[0].header("Authorization") == f"Bearer {TOKEN_A}", "first chat used the expired token")
        _expect(chats[1].header("Authorization") == f"Bearer {TOKEN_B}", "retry must use the refreshed token")
        _expect(oauth[0].header("RqUID") != oauth[1].header("RqUID"), "each oauth call needs its own RqUID")
        # The follow-up after the retry is the third chat. Check the ids on that request.
        follow = chats[2].json_body()
        messages = follow.get("messages")
        _expect(isinstance(messages, list), "retry follow-up has no messages")
        assistant = messages[-2]
        _expect(
            isinstance(assistant, dict) and assistant.get("functions_state_id") == STATE_ID, "retry lost functions_state_id"
        )
        function_call = assistant.get("function_call")
        _expect(isinstance(function_call, dict) and function_call.get("id") == CALL_ID, "retry lost function_call.id")
        parsed = json.loads(str(messages[-1].get("content", "")))
        _expect(parsed == _expected_line(fixture), "retry lost owner, path, or line")
        _assert_no_secrets(outcome.log_text, secrets, "log")
        return "chat 401 refreshed the token once and completed the tool round", {"oauth_calls": 2, "chat_retries": 1}
    finally:
        server.close()


def _scenario_expired_stop(config: ProviderConfig, fixture: Path) -> tuple[str, dict[str, Any]]:
    secrets = _secrets(config)
    server = MockServer("expired_twice", config.wire)
    try:
        outcome = run_probe(_local(config, server, cloud_mode=True), fixture, secrets[0])
        _expect(outcome.kind == "authorization_error", f"second 401 ended as {outcome.kind}")
        _expect(server.script.oauth_count == 2, "second 401 must not refresh again")
        _expect(server.script.chat_count == 2, "second 401 must not retry again")
        _expect(not outcome.executed, "a rejected token must not execute the tool")
        _assert_no_secrets(outcome.log_text, secrets, "log")
        _assert_no_secrets(outcome.error, secrets, "error")
        return "second chat 401 stops after one refresh", {"oauth_calls": 2, "chat_calls": 2}
    finally:
        server.close()


def _scenario_refresh_rejected(config: ProviderConfig, fixture: Path) -> tuple[str, dict[str, Any]]:
    secrets = _secrets(config)
    server = MockServer("refresh_rejected", config.wire)
    try:
        outcome = run_probe(_local(config, server, cloud_mode=True), fixture, secrets[0])
        _expect(outcome.kind == "authorization_error", f"rejected refresh ended as {outcome.kind}")
        _expect(server.script.oauth_count == 2, "rejected refresh must not request a third token")
        _expect(server.script.chat_count == 1, "chat must not be retried without a new token")
        _assert_no_secrets(outcome.log_text, secrets, "log")
        return "refresh oauth 401 stops without a second chat", {"oauth_calls": 2, "chat_calls": 1}
    finally:
        server.close()


def _scenario_unknown_tool(config: ProviderConfig, fixture: Path) -> tuple[str, dict[str, Any]]:
    secrets = _secrets(config)
    server = MockServer("unknown_tool", config.wire)
    try:
        outcome = run_probe(_local(config, server, cloud_mode=True), fixture, secrets[0])
        _expect(outcome.kind == "unknown_tool", f"unknown tool ended as {outcome.kind}")
        _expect(server.script.chat_count == 1, "unknown tool must not be sent back as a success")
        _expect(not outcome.executed, "unknown tool must not execute")
        _assert_no_secrets(outcome.log_text, secrets, "log")
        return "unknown tool refused and not executed", {"chat_calls": 1, "executed": 0}
    finally:
        server.close()


def _scenario_cloud_off(config: ProviderConfig, fixture: Path) -> tuple[str, dict[str, Any]]:
    secrets = _secrets(config)
    _expect(config.cloud_mode is False, "checked-in provider config must leave cloud mode off")
    server = MockServer("roundtrip", config.wire)
    try:
        outcome = run_probe(_local(config, server, cloud_mode=config.cloud_mode), fixture, secrets[0])
        _expect(outcome.kind == "cloud_disabled", f"cloud off ended as {outcome.kind}")
        _expect(server.script.records == [], "cloud off must not open a connection")
        _assert_no_secrets(outcome.log_text, secrets, "log")
        return "cloud mode off makes no request", {"requests": 0}
    finally:
        server.close()


SCENARIOS: dict[str, list[tuple[str, Callable[[ProviderConfig, Path], tuple[str, dict[str, Any]]]]]] = {
    "gigachat_functions": [
        ("tool_roundtrip", _scenario_roundtrip),
        ("authorization_error", _scenario_auth_error),
        ("expired_token_one_retry", _scenario_expired_retry),
        ("expired_token_no_second_retry", _scenario_expired_stop),
        ("refresh_rejected", _scenario_refresh_rejected),
        ("unknown_tool", _scenario_unknown_tool),
        ("cloud_disabled", _scenario_cloud_off),
    ],
    "openai_chat_tools": [
        ("tool_roundtrip", _scenario_roundtrip),
        ("authorization_error", _scenario_openai_auth_error),
        ("unknown_tool", _scenario_unknown_tool),
        ("cloud_disabled", _scenario_cloud_off),
    ],
}


def _run_scenario(
    name: str,
    fn: Callable[[ProviderConfig, Path], tuple[str, dict[str, Any]]],
    config: ProviderConfig,
    fixture: Path,
) -> ScenarioResult:
    secrets = _secrets(config)
    try:
        detail, checks = fn(config, fixture)
        return ScenarioResult(name=name, status="PASS", detail=detail, checks=checks)
    except Exception as exc:
        return ScenarioResult(name=name, status="FAIL", detail=redact(str(exc), secrets))


def run_provider(config_path: Path, fixture: Path) -> dict[str, Any]:
    config = load_config(config_path)
    scenarios = SCENARIOS.get(config.wire)
    if not scenarios:
        raise AssertionError(f"no mock scenarios for wire {config.wire}")
    results = [_run_scenario(name, fn, config, fixture) for name, fn in scenarios]
    mock_status = "MOCK_PASS" if all(item.status == "PASS" for item in results) else "MOCK_FAIL"
    return {
        "provider": config.provider,
        "mock": mock_status,
        "live": "LIVE_NOT_RUN",
        "config": config_path.name,
        "cloud_mode": config.cloud_mode,
        "contracts": list(config.contracts),
        "scenarios": [
            {"name": item.name, "status": item.status, "detail": item.detail, "checks": item.checks} for item in results
        ],
    }


def run_suite(root: Path) -> dict[str, Any]:
    # Touch the TLS helper so a weakened default context fails the suite.
    default_ssl_context()
    _expect(chat_url("https://api.giga.chat/v1") == "https://api.giga.chat/v1/chat/completions", "chat URL join is wrong")
    config_dir = root / "configs" / "providers"
    fixture = root / "tests" / "fixtures" / "code-index-045"
    paths = sorted(
        config_dir.glob("*.example.json"), key=lambda path: (0 if path.name.startswith("gigachat") else 1, path.name)
    )
    _expect(bool(paths), "no provider example config")
    providers = [run_provider(path, fixture) for path in paths]
    return {
        "network": "loopback-only",
        "live": "LIVE_NOT_RUN",
        "providers": providers,
    }
