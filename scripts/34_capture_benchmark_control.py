# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Снять контроль одного синтетического вопроса без модели.

Эталон записывается из публичной фикстуры до любого tools/call. Бинарник
должен быть собран из проверяемого checkout. Replay этим скриптом не является.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FIXTURE = ROOT / "tests" / "fixtures" / "passport-demo-dump"
REQUESTED_INDEXER_SHA = "1149e50b43ceac653a499b72bd52bc6ad089c631"
BASE_REL = Path("Documents/ПеремещениеПроб/Ext/ObjectModule.bsl")
EXT_REL = Path("extensions/Расш_Пробы/Documents/ПеремещениеПроб/Ext/ObjectModule.bsl")
GOLD_LINE = 2
GOLD_QUOTE_PREFIX = "Движения.ОстаткиПроб.Записывать"


class CaptureError(RuntimeError):
    """Живой контроль не удалось снять."""


def record_etalon(fixture: Path) -> dict[str, Any]:
    """Зафиксировать эталон из фикстуры до вызова инструмента."""

    base = fixture / BASE_REL
    extension = fixture / EXT_REL
    if not base.is_file() or not extension.is_file():
        raise CaptureError("В фикстуре нет модулей базы и расширения для выбранного примера.")
    base_lines = base.read_text(encoding="utf-8").splitlines()
    ext_lines = extension.read_text(encoding="utf-8").splitlines()
    if len(base_lines) < GOLD_LINE or len(ext_lines) < GOLD_LINE:
        raise CaptureError("В модулях фикстуры нет строки эталона.")
    base_quote = base_lines[GOLD_LINE - 1]
    ext_quote = ext_lines[GOLD_LINE - 1]
    if GOLD_QUOTE_PREFIX not in base_quote or GOLD_QUOTE_PREFIX not in ext_quote:
        raise CaptureError("Похожий фрагмент двух владельцев не найден в фикстуре.")
    return {
        "question_id": "synth-posting-base-line2",
        "owner": "база",
        "path": BASE_REL.as_posix(),
        "line_start": GOLD_LINE,
        "line_end": GOLD_LINE,
        "quote": base_quote,
        "other_owner": {
            "owner": "расширение",
            "path": EXT_REL.as_posix(),
            "line_start": GOLD_LINE,
            "line_end": GOLD_LINE,
            "quote": ext_quote,
        },
        "needed_tool": "grep_code",
        "needed_arguments": {
            "repo": "onec",
            "regex": r"Движения\.ОстаткиПроб\.Записывать",
            "path_glob": BASE_REL.as_posix(),
        },
        "recorded_before_tool_call": True,
        "fixture": fixture.as_posix(),
    }


def control_arguments_for_schema(etalon: dict[str, Any], properties: object) -> dict[str, Any]:
    """Use the exact arguments sent by the captured control call."""

    if not isinstance(properties, dict):
        raise CaptureError("Схема grep_code не содержит объекта свойств.")
    arguments = dict(etalon["needed_arguments"])
    if "path_glob" not in properties:
        arguments.pop("path_glob", None)
        if "language" in properties:
            arguments["language"] = "bsl"
    return arguments


def capture_control(binary: Path, fixture: Path, output: Path, origin: str) -> dict[str, Any]:
    if output.exists():
        raise CaptureError(f"Каталог уже существует и не перезаписывается: {output}")
    etalon = record_etalon(fixture)
    # Evidence may contain source excerpts; on Windows use a private destination ACL.
    output.mkdir(parents=True, mode=0o700)

    binary = binary.resolve(strict=True)
    fixture = fixture.resolve(strict=True)
    version = subprocess.run(
        [str(binary), "--version"],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )
    digest = _sha256(binary)
    source_sha = _git_sha(ROOT)
    indexer_match = _indexer_sources_match(ROOT, REQUESTED_INDEXER_SHA)

    responses: dict[str, Any] = {}
    log: list[str] = []
    with tempfile.TemporaryDirectory(prefix="benchmark-control-") as temporary:
        home = Path(temporary)
        mirror = home / "mirror"
        shutil.copytree(fixture, mirror)
        env = dict(os.environ, CODE_INDEX_HOME=str(home), CODE_INDEX_DAEMON_DETACHED="1", NO_COLOR="1")
        config = home / "daemon.toml"
        config.write_text(
            '[daemon]\nhttp_host = "127.0.0.1"\nhttp_port = 0\n[[paths]]\npath = '
            + json.dumps(mirror.as_posix(), ensure_ascii=False)
            + '\nalias = "onec"\nlanguage = "bsl"\n',
            encoding="utf-8",
        )
        _write_new_text(
            output / "daemon.toml",
            '[daemon]\nhttp_host = "127.0.0.1"\nhttp_port = 0\n[[paths]]\n'
            'path = "<CODE_INDEX_HOME>/mirror"\nalias = "onec"\nlanguage = "bsl"\n',
        )
        error_path = home / "indexer.err"
        daemon: subprocess.Popen[Any] | None = None
        serve: subprocess.Popen[str] | None = None
        runtime: dict[str, Any] = {}
        ready = False
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with error_path.open("w+b") as error_output:
            try:
                daemon = subprocess.Popen(
                    [str(binary), "daemon", "run"],
                    stdin=subprocess.DEVNULL,
                    stdout=error_output,
                    stderr=error_output,
                    env=env,
                )
                deadline = time.monotonic() + 60
                while time.monotonic() < deadline and daemon.poll() is None:
                    try:
                        runtime = json.loads((home / "daemon.json").read_text(encoding="utf-8"))
                        if runtime["pid"] != daemon.pid or runtime["http_host"] != "127.0.0.1":
                            raise CaptureError("Изолированный демон сообщил чужой pid или адрес.")
                        with opener.open(f"http://127.0.0.1:{runtime['http_port']}/health", timeout=0.5) as health:
                            paths = json.load(health)["paths"]
                        ready = (
                            len(paths) == 1 and os.path.samefile(paths[0]["path"], mirror) and paths[0]["status"] == "ready"
                        )
                        if ready:
                            break
                    except (OSError, ValueError, KeyError):
                        # Daemon may still be starting; retry within the bounded health deadline.
                        pass
                    time.sleep(0.1)
                if not ready:
                    error_output.flush()
                    tail = error_path.read_text(encoding="utf-8", errors="replace")[-4000:]
                    raise CaptureError(f"демон не готов, код {daemon.poll()}; {tail}")
                log.append("isolated daemon ready")
                serve = subprocess.Popen(
                    [str(binary), "serve", "--config", str(config), "--transport", "stdio"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=error_output,
                    text=True,
                    encoding="utf-8",
                    env=env,
                )
                lines: queue.Queue[str | None] = queue.Queue()

                def reader() -> None:
                    assert serve is not None and serve.stdout is not None
                    for line in serve.stdout:
                        lines.put(line)
                    lines.put(None)

                threading.Thread(target=reader, daemon=True).start()

                def rpc(method: str, params: dict[str, Any] | None, request_id: int | None) -> dict[str, Any] | None:
                    message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
                    if params is not None:
                        message["params"] = params
                    if request_id is not None:
                        message["id"] = request_id
                    assert serve is not None and serve.stdin is not None
                    serve.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
                    serve.stdin.flush()
                    if request_id is None:
                        return None
                    wait_until = time.monotonic() + 20
                    while True:
                        try:
                            line = lines.get(timeout=max(0.1, wait_until - time.monotonic()))
                        except queue.Empty as exc:
                            raise CaptureError(f"stdio не ответил на {method} за 20 секунд.") from exc
                        if line is None:
                            raise CaptureError(f"stdio закрылся до ответа на {method}.")
                        payload = json.loads(line)
                        if payload.get("id") == request_id:
                            if not isinstance(payload, dict):
                                raise CaptureError(f"stdio вернул не JSON-объект на {method}.")
                            return payload

                initialized = rpc(
                    "initialize",
                    {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "benchmark-control", "version": "1"},
                    },
                    1,
                )
                if initialized is None or "result" not in initialized:
                    raise CaptureError(f"initialize не выполнен: {initialized}")
                responses["initialize.stdio.json"] = initialized
                rpc("notifications/initialized", None, None)
                listed = rpc("tools/list", {}, 2)
                if listed is None:
                    raise CaptureError("Первый tools/list не получен.")
                responses["tools-list.stdio.json"] = listed
                tool_rows = listed.get("result", {}).get("tools")
                if not isinstance(tool_rows, list):
                    raise CaptureError(f"tools/list не возвращён: {listed}")
                names = [item.get("name") for item in tool_rows if isinstance(item, dict)]
                log.append("first tools/list: " + ", ".join(str(name) for name in names))
                if "posting_map" in names:
                    log.append("posting_map присутствует в этом списке, но контроль его не вызывает")
                else:
                    log.append("posting_map отсутствует в первом tools/list")
                if "grep_code" not in names:
                    raise CaptureError("grep_code отсутствует в первом tools/list; контроль не выбран наугад.")
                grep_tool = next(item for item in tool_rows if isinstance(item, dict) and item.get("name") == "grep_code")
                properties = grep_tool.get("inputSchema", {}).get("properties", {})
                if not isinstance(properties, dict) or "regex" not in properties or "repo" not in properties:
                    raise CaptureError("Схема grep_code не содержит ожидаемых полей repo и regex.")
                control_args = control_arguments_for_schema(etalon, properties)
                etalon["needed_arguments"] = dict(control_args)
                _write_new(output / "etalon.json", etalon)
                if "path_glob" not in properties:
                    log.append("grep_code не поддерживает path_glob; контроль вызван по фактической схеме")
                if "get_object_profile" in names:
                    profile = rpc(
                        "tools/call",
                        {
                            "name": "get_object_profile",
                            "arguments": {"repo": "onec", "full_name": "Document.ПеремещениеПроб"},
                        },
                        3,
                    )
                    if profile is None:
                        raise CaptureError("get_object_profile не вернул ответ.")
                    responses["get_object_profile.stdio.json"] = profile
                both_args: dict[str, Any] = {
                    "repo": "onec",
                    "regex": etalon["needed_arguments"]["regex"],
                    "limit": 30,
                }
                if "language" in properties:
                    both_args["language"] = "bsl"
                both = rpc("tools/call", {"name": "grep_code", "arguments": both_args}, 4)
                if both is None:
                    raise CaptureError("grep_code по двум владельцам не вернул ответ.")
                responses["grep_code.both-owners.stdio.json"] = both
                control = rpc("tools/call", {"name": "grep_code", "arguments": control_args}, 5)
                if control is None:
                    raise CaptureError("Контрольный grep_code не вернул ответ.")
                responses["grep_code.control.stdio.json"] = control
                log.append("control arguments: " + json.dumps(control_args, ensure_ascii=False))
            finally:
                _close_process(serve)
                if daemon is not None and daemon.poll() is None and ready:
                    try:
                        opener.open(
                            urllib.request.Request(f"http://127.0.0.1:{runtime['http_port']}/stop", data=b"", method="POST"),
                            timeout=2,
                        ).close()
                        daemon.wait(8)
                    except (OSError, subprocess.TimeoutExpired):
                        # Fall back to explicit termination of the owned process below.
                        pass
                _close_process(daemon)
                log.append("owned daemon and stdio stopped")

    for name, payload in responses.items():
        _write_new(output / name, payload)
    module_map = _module_map_from_profile(responses.get("get_object_profile.stdio.json"))
    if module_map is not None:
        _write_new(output / "module-map.json", module_map)
    run = {
        "status": "PASS",
        "live": True,
        "replay": False,
        "capture_commit": source_sha,
        "indexer_source_sha": REQUESTED_INDEXER_SHA,
        "indexer_sources_match_requested_sha": indexer_match,
        "binary": binary.name,
        "binary_sha256": digest,
        "binary_origin": origin,
        "binary_version": (version.stdout or version.stderr).strip(),
        "code_index_home": "temporary isolated directory",
        "language": "bsl",
        "command": [
            binary.name,
            "serve",
            "--config",
            "<CODE_INDEX_HOME>/daemon.toml",
            "--transport",
            "stdio",
        ],
        "serve_invocation": f"{binary.name} serve --config <CODE_INDEX_HOME>/daemon.toml --transport stdio",
        "etalon_recorded_before_tool_call": True,
        "first_tools_list": "tools-list.stdio.json",
        "control_response": "grep_code.control.stdio.json",
        "log": log,
        "real_20_question_benchmark": "NOT_RUN",
    }
    _write_new(output / "run.json", run)
    return run


def _module_map_from_profile(envelope: object) -> dict[str, Any] | None:
    payload = _unwrap(envelope)
    if payload is None:
        return None
    modules = payload.get("modules")
    if not isinstance(modules, list):
        return None
    mapped = []
    for module in modules:
        if not isinstance(module, dict) or not isinstance(module.get("code_path"), str):
            continue
        extension = module.get("extension_name")
        owner = "база" if extension in {"", None} else "расширение"
        mapped.append(
            {
                "code_path": module["code_path"],
                "extension_name": extension if isinstance(extension, str) else "",
                "owner": owner,
                "module_type": module.get("module_type"),
            }
        )
    return {"modules": mapped, "owner_source": "get_object_profile"}


def _unwrap(envelope: object) -> dict[str, Any] | None:
    if not isinstance(envelope, dict):
        return None
    result = envelope.get("result")
    if not isinstance(result, dict):
        return None
    content = result.get("content")
    if isinstance(content, list) and content and isinstance(content[0], dict) and isinstance(content[0].get("text"), str):
        parsed = json.loads(content[0]["text"])
        if isinstance(parsed, dict):
            inner = parsed.get("result", parsed)
            return inner if isinstance(inner, dict) else None
    return None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git_sha(root: Path) -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return result.stdout.strip()


def _indexer_sources_match(root: Path, requested_sha: str) -> bool:
    result = subprocess.run(
        ["git", "diff", "--quiet", requested_sha, "--", "tools/code-index-mcp"],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return result.returncode == 0


def _write_new(path: Path, payload: object) -> None:
    _write_new_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _write_new_text(path: Path, text: str) -> None:
    data = text.encode("utf-8")
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    descriptor = os.open(os.fspath(path), flags, 0o600)
    try:
        os.write(descriptor, data)
    finally:
        os.close(descriptor)


def _close_process(process: subprocess.Popen[Any] | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Снять живой контроль одного синтетического вопроса без модели.")
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--binary-origin", default="built-from-checkout")
    args = parser.parse_args(argv)
    try:
        run = capture_control(args.binary, args.fixture, args.output, args.binary_origin)
    except (CaptureError, OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        print(f"Живой контроль не снят: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(run, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
