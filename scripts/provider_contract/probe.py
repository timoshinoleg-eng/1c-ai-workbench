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

from .fixture_tool import TOOL_DESCRIPTION, TOOL_NAME, TOOL_PARAMETERS, ToolRefusedError, execute_allowed
from .redact import redact

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
SYSTEM_PROMPT = (
    "Ты проверяешь публичную фикстуру. Вызови только read_fixture_line. "
    "В итоговом ответе сохрани владельца, путь, номер строки и цитату из результата инструмента."
)
USER_PROMPT = (
    "Найди строку модуля общего модуля через read_fixture_line. "
    "Укажи владельца, относительный путь, номер строки и точную цитату. "
    "Если доказательства нет, так и скажи."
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


def _evidence_present(final_text: str, result: dict[str, Any]) -> bool:
    return (
        str(result["owner"]) in final_text
        and str(result["path"]) in final_text
        and str(result["line"]) in final_text
        and str(result["text"]) in final_text
    )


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
    if config.wire != "gigachat_functions":
        raise ContractError(f"unsupported wire {config.wire}")
    if not config.oauth_url or not config.scope:
        raise ContractError("GigaChat config requires oauth_url and scope")

    token: str | None = None
    refreshes_left = 1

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
        if token is None:
            token = oauth()
        body = json.dumps(_gigachat_body(config, messages), ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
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
            raise AuthorizationError("authorization_error: access token rejected")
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
        function_call = message.get("function_call")
        if not isinstance(function_call, dict):
            final_text = str(message.get("content") or "")
            if executed and not _evidence_present(final_text, executed[-1]["result"]):
                return ProbeOutcome(kind="final_missing_evidence", final_text=final_text, executed=executed)
            return ProbeOutcome(kind="final", final_text=final_text, executed=executed)
        name = function_call.get("name")
        if not isinstance(name, str):
            raise ContractError("function_call has no name")
        if name not in config.allowed_tools or name != TOOL_NAME:
            logger.info("refused unknown tool %s", name)
            return ProbeOutcome(kind="unknown_tool", executed=executed)
        state_id = message.get("functions_state_id")
        call_id = function_call.get("id")
        if not isinstance(state_id, str) or not state_id:
            raise ContractError("functions_state_id was not returned")
        if not isinstance(call_id, str) or not call_id:
            raise ContractError("function_call.id was not returned")
        try:
            result = execute_allowed(name, function_call.get("arguments"), fixture, config.allowed_tools)
        except ToolRefusedError as exc:
            raise ContractError(str(exc)) from exc
        executed.append({"name": name, "call_id": call_id, "state_id": state_id, "result": result})
        # Echo the provider's own function_call and functions_state_id. Do not mint a new id.
        messages.append(
            {
                "role": "assistant",
                "content": message.get("content") or "",
                "functions_state_id": state_id,
                "function_call": function_call,
            }
        )
        messages.append(
            {
                "role": "function",
                "name": name,
                "content": json.dumps(result, ensure_ascii=False),
            }
        )
    raise ContractError("model did not return a final answer after one tool call")
