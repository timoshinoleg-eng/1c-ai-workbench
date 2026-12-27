from __future__ import annotations

import json
import logging
import ssl
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .fixture_tool import (
    SAMPLE_LINE,
    SAMPLE_PATH,
    TOOL_DESCRIPTION,
    TOOL_NAME,
    TOOL_PARAMETERS,
    ToolRefusedError,
    execute_allowed,
    parse_arguments,
)
from .redact import redact

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
SYSTEM_PROMPT = (
    "Ты проверяешь публичную фикстуру. Вызови только read_fixture_line. "
    "В итоговом ответе сохрани владельца, путь, номер строки и цитату из результата инструмента."
)
USER_PROMPT = (
    f"Прочитай строку {SAMPLE_LINE} из {SAMPLE_PATH} через read_fixture_line. "
    "Верни ровно четыре строки owner=..., path=..., line=..., text=... без Markdown и лишнего текста. "
    "Сохрани точную цитату, включая пробелы. Если доказательства нет, так и скажи."
)


class ContractError(Exception):
    """The provider response or the local contract check failed."""


class AuthorizationError(ContractError):
    """The provider rejected the credential or the access token."""


class RemoteBlockedError(ContractError):
    """A non-loopback host was requested. This command does not call providers."""


@dataclass(frozen=True)
class ProviderConfig:
    provider: str
    cloud_mode: bool
    wire: str
    chat_base_url: str
    model: str
    secret_env: str
    allowed_tools: tuple[str, ...]
    contracts: tuple[str, ...]
    oauth_url: str | None = None
    scope: str | None = None
    thinking: str | None = None

    def with_overrides(self, **changes: Any) -> ProviderConfig:
        return replace(self, **changes)


@dataclass
class ProbeOutcome:
    kind: str
    final_text: str = ""
    executed: list[dict[str, Any]] = field(default_factory=list)
    log_text: str = ""
    error: str = ""


class _ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


class _RedactingFilter(logging.Filter):
    def __init__(self, secrets: list[str]) -> None:
        super().__init__()
        self.secrets = secrets

    def filter(self, record: logging.LogRecord) -> bool:
        rendered = redact(record.getMessage(), self.secrets)
        record.msg = rendered
        record.args = ()
        record.message = rendered
        return True


def default_ssl_context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    if context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname:
        raise ContractError("TLS verification must stay enabled")
    return context


def chat_url(base: str) -> str:
    return base.rstrip("/") + "/chat/completions"


def load_config(path: Path) -> ProviderConfig:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise ContractError(f"unsupported provider config: {path.name}")
    cloud_mode = data.get("cloud_mode", False)
    if not isinstance(cloud_mode, bool):
        raise ContractError("cloud_mode must be a boolean")
    tools = data.get("allowed_tools")
    if not isinstance(tools, list) or not all(isinstance(item, str) for item in tools):
        raise ContractError("allowed_tools must be a list of names")
    contracts = data.get("contracts", [])
    if not isinstance(contracts, list) or not all(isinstance(item, str) for item in contracts):
        raise ContractError("contracts must be a list of URLs")
    return ProviderConfig(
        provider=str(data["provider"]),
        cloud_mode=cloud_mode,
        wire=str(data["wire"]),
        chat_base_url=str(data["chat_base_url"]),
        model=str(data["model"]),
        secret_env=str(data["secret_env"]),
        allowed_tools=tuple(tools),
        contracts=tuple(contracts),
        oauth_url=str(data["oauth_url"]) if data.get("oauth_url") else None,
        scope=str(data["scope"]) if data.get("scope") else None,
        thinking=str(data["thinking"]) if data.get("thinking") else None,
    )


def _require_loopback(url: str) -> None:
    host = urllib.parse.urlparse(url).hostname
    if host not in LOOPBACK:
        raise RemoteBlockedError(f"refusing non-loopback host {host}")


class _LoopbackRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(  # type: ignore[override]
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        _require_loopback(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def post(url: str, headers: dict[str, str], data: bytes, timeout: float = 5.0) -> tuple[int, str]:
    _require_loopback(url)
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _LoopbackRedirect())
    context = default_ssl_context() if urllib.parse.urlparse(url).scheme == "https" else None
    try:
        if context is None:
            response_cm = opener.open(request, timeout=timeout)
        else:
            response_cm = opener.open(request, timeout=timeout, context=context)
        with response_cm as response:
            return int(response.status), response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        return int(error.code), error.read().decode("utf-8", errors="replace")


def _basic_header(secret: str) -> str:
    key = secret.strip()
    if key.lower().startswith("basic "):
        key = key[6:].strip()
    return f"Basic {key}"


def _gigachat_body(config: ProviderConfig, messages: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "model": config.model,
        "messages": messages,
        "functions": [
            {
                "name": TOOL_NAME,
                "description": TOOL_DESCRIPTION,
                "parameters": TOOL_PARAMETERS,
            }
        ],
        "function_call": "auto",
    }


def _openai_body(config: ProviderConfig, messages: list[dict[str, Any]]) -> dict[str, Any]:
    """Same chat-completions shape as the cockpit client, plus config fields DeepSeek documents."""
    body: dict[str, Any] = {
        "model": config.model,
        "messages": messages,
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": TOOL_NAME,
                    "description": TOOL_DESCRIPTION,
                    "parameters": TOOL_PARAMETERS,
                },
            }
        ],
        "tool_choice": "auto",
        "temperature": 0.2,
    }
    if config.thinking == "disabled":
        body["thinking"] = {"type": "disabled"}
    return body


def _evidence_present(final_text: str, result: dict[str, Any]) -> bool:
    # Exact separate fields, not substrings: line=12 is not evidence for line=2.
    line = result["line"]
    if not isinstance(line, int) or isinstance(line, bool) or line < 1:
        return False
    fields: dict[str, str] = {}
    for row in final_text.splitlines():
        key, sep, value = row.partition("=")
        if not sep or key in fields or key not in {"owner", "path", "line", "text"}:
            return False
        fields[key] = value
    return fields == {key: str(result[key]) for key in ("owner", "path", "line", "text")}


def run_probe(config: ProviderConfig, fixture: Path, secret: str) -> ProbeOutcome:
    secrets = [secret]
    logger = logging.getLogger("provider_contract")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = _ListHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    handler.addFilter(_RedactingFilter(secrets))
    logger.addHandler(handler)
    try:
        outcome = _run(config, fixture, secret, secrets, logger)
    except RemoteBlockedError as exc:
        outcome = ProbeOutcome(kind="remote_blocked", error=redact(str(exc), secrets))
    except AuthorizationError as exc:
        outcome = ProbeOutcome(kind="authorization_error", error=redact(str(exc), secrets))
    except ContractError as exc:
        outcome = ProbeOutcome(kind="contract_error", error=redact(str(exc), secrets))
    finally:
        logger.removeHandler(handler)
    outcome.log_text = "\n".join(handler.lines)
    return outcome


def _run(
    config: ProviderConfig,
    fixture: Path,
    secret: str,
    secrets: list[str],
    logger: logging.Logger,
) -> ProbeOutcome:
    if not config.cloud_mode:
        logger.info("cloud mode is off; no provider request")
        return ProbeOutcome(kind="cloud_disabled")
    if not secret.strip():
        raise AuthorizationError("authorization_error: secret is empty")
    if config.wire not in {"gigachat_functions", "openai_chat_tools"}:
        raise ContractError(f"unsupported wire {config.wire}")
    if config.wire == "gigachat_functions" and (not config.oauth_url or not config.scope):
        raise ContractError("GigaChat config requires oauth_url and scope")

    token: str | None = None
    refreshes_left = 1 if config.wire == "gigachat_functions" else 0

    def oauth() -> str:
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "RqUID": str(uuid.uuid4()),
            "Authorization": _basic_header(secret),
        }
        body = urllib.parse.urlencode({"scope": config.scope}).encode("utf-8")
        status, raw = post(config.oauth_url or "", headers, body)
        logger.info("oauth status %s", status)
        if status == 401:
            logger.info("oauth body %s", redact(raw, secrets))
            raise AuthorizationError("authorization_error: oauth rejected the authorization key")
        if status != 200:
            raise ContractError(f"oauth failed with HTTP {status}")
        payload = json.loads(raw)
        access = payload.get("access_token")
        if not isinstance(access, str) or not access:
            raise ContractError("oauth response has no access_token")
        secrets.append(access)
        return access

    def chat(messages: list[dict[str, Any]]) -> dict[str, Any]:
        nonlocal token, refreshes_left
        if config.wire == "gigachat_functions":
            if token is None:
                token = oauth()
            request_body = _gigachat_body(config, messages)
            bearer = token
        else:
            # DeepSeek authenticates the API key itself. There is no token exchange to retry.
            request_body = _openai_body(config, messages)
            bearer = secret
        body = json.dumps(request_body, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {bearer}",
        }
        status, raw = post(chat_url(config.chat_base_url), headers, body)
        logger.info("chat status %s", status)
        if status == 401 and refreshes_left > 0:
            # Official error page: 401 means the access token is missing or older than 30 minutes.
            # The official SDK obtains a new token on 401 when the authorization key is present.
            # This probe refreshes once and retries the same request once.
            refreshes_left -= 1
            logger.info("chat token rejected; refreshing once")
            token = None
            token = oauth()
            headers["Authorization"] = f"Bearer {token}"
            status, raw = post(chat_url(config.chat_base_url), headers, body)
            logger.info("chat retry status %s", status)
        if status == 401:
            logger.info("chat body %s", redact(raw, secrets))
            raise AuthorizationError("authorization_error: credential rejected")
        if status != 200:
            raise ContractError(f"chat failed with HTTP {status}")
        payload = json.loads(raw)
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ContractError("chat response has no choice")
        message = choices[0].get("message")
        if not isinstance(message, dict):
            raise ContractError("chat response has no message")
        if choices[0].get("finish_reason") == "error":
            raise ContractError("provider returned finish_reason error")
        return message

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": USER_PROMPT},
    ]
    executed: list[dict[str, Any]] = []
    for _round in range(2):
        message = chat(messages)
        call = _tool_call_from_message(config.wire, message)
        if call is None:
            final_text = str(message.get("content") or "")
            if not executed:
                return ProbeOutcome(kind="final_missing_tool", final_text=final_text)
            if not _evidence_present(final_text, executed[0]["result"]):
                return ProbeOutcome(kind="final_missing_evidence", final_text=final_text, executed=executed)
            return ProbeOutcome(kind="final", final_text=final_text, executed=executed)
        name = call["name"]
        if name not in config.allowed_tools or name != TOOL_NAME:
            logger.info("refused unknown tool %s", name)
            return ProbeOutcome(kind="unknown_tool", executed=executed)
        if executed:
            raise ContractError("model requested more than one tool call")
        try:
            arguments = parse_arguments(call["arguments"])
            if arguments.get("path") != SAMPLE_PATH or arguments.get("line") != SAMPLE_LINE:
                raise ToolRefusedError("tool request does not match the public fixture target")
            result = execute_allowed(name, arguments, fixture, config.allowed_tools)
        except ToolRefusedError as exc:
            raise ContractError(str(exc)) from exc
        executed.append({"name": name, "call_id": call["call_id"], "state_id": call.get("state_id"), "result": result})
        messages.extend(_tool_result_messages(config.wire, message, call, result))
    raise ContractError("model did not return a final answer after one tool call")


def _tool_call_from_message(wire: str, message: dict[str, Any]) -> dict[str, Any] | None:
    if wire == "gigachat_functions":
        function_call = message.get("function_call")
        if not isinstance(function_call, dict):
            return None
        name = function_call.get("name")
        if not isinstance(name, str):
            raise ContractError("function_call has no name")
        state_id = message.get("functions_state_id")
        call_id = function_call.get("id")
        if not isinstance(state_id, str) or not state_id:
            raise ContractError("functions_state_id was not returned")
        # The documented GigaChat v1 response may omit a function-call id.
        # Its continuation is correlated by functions_state_id and function name.
        if "id" in function_call and (not isinstance(call_id, str) or not call_id):
            raise ContractError("function_call.id is invalid")
        return {
            "name": name,
            "arguments": function_call.get("arguments"),
            "call_id": call_id,
            "state_id": state_id,
            "function_call": function_call,
        }
    tool_calls = message.get("tool_calls")
    if not isinstance(tool_calls, list) or not tool_calls:
        return None
    if len(tool_calls) != 1 or not isinstance(tool_calls[0], dict):
        raise ContractError("expected one tool call")
    call = tool_calls[0]
    call_id = call.get("id")
    function = call.get("function")
    if not isinstance(call_id, str) or not call_id:
        raise ContractError("tool call id was not returned")
    if not isinstance(function, dict) or not isinstance(function.get("name"), str):
        raise ContractError("tool call has no function name")
    return {
        "name": function["name"],
        "arguments": function.get("arguments"),
        "call_id": call_id,
        "tool_calls": tool_calls,
    }


def _tool_result_messages(
    wire: str,
    message: dict[str, Any],
    call: dict[str, Any],
    result: dict[str, Any],
) -> list[dict[str, Any]]:
    content = json.dumps(result, ensure_ascii=False)
    if wire == "gigachat_functions":
        # Echo the provider's own function_call and functions_state_id. Do not mint a new id.
        return [
            {
                "role": "assistant",
                "content": message.get("content") or "",
                "functions_state_id": call["state_id"],
                "function_call": call["function_call"],
            },
            {"role": "function", "name": call["name"], "content": content},
        ]
    assistant: dict[str, Any] = {"role": "assistant", "tool_calls": call["tool_calls"]}
    if message.get("content") is not None:
        assistant["content"] = message["content"]
    return [
        assistant,
        {"role": "tool", "tool_call_id": call["call_id"], "content": content},
    ]
