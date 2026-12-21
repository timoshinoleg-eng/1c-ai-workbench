# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Воспроизводимый прогон демо: синтетическое зеркало → MCP → импорт → Markdown.

Скрипт не ставит status confirmed и не выбирает владельца. Он копирует
синтетическую выгрузку во временное зеркало, поднимает локальный bsl-indexer,
сохраняет ответы get_object_profile и grep_code и печатает черновик паспорта.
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
DEFAULT_BINARY = ROOT / "tools" / "code-index-mcp" / "target" / "release" / "bsl-indexer"
OBJECT_NAME = "Document.ПеремещениеПроб"
GREP_REGEX = "ОстаткиПроб|Выполнить"


class DemoError(RuntimeError):
    """Прогон демо остановился до готового черновика."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def close(proc: subprocess.Popen[Any]) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def tool_json(envelope: dict[str, Any]) -> dict[str, Any]:
    """Полезный JSON инструмента: content[0].text, поля не переписываются."""

    call = envelope["result"]
    if call.get("isError"):
        raise DemoError(f"MCP вернул isError: {call}")
    saved = json.loads(call["content"][0]["text"])
    structured = call.get("structuredContent")
    if structured is not None and structured != saved:
        raise DemoError("structuredContent не совпал с content[0].text")
    if not isinstance(saved, dict):
        raise DemoError("Ответ инструмента не является JSON-объектом")
    return saved


def write_json(path: Path, payload: Any) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run_stdio(binary: Path, mirror: Path, home: Path, log: list[str]) -> dict[str, Any]:
    env = dict(os.environ, CODE_INDEX_HOME=str(home), CODE_INDEX_DAEMON_DETACHED="1", NO_COLOR="1")
    cfg = home / "daemon.toml"
    cfg.write_text(
        '[daemon]\nhttp_host = "127.0.0.1"\nhttp_port = 0\n[[paths]]\npath = '
        + json.dumps(mirror.as_posix(), ensure_ascii=False)
        + '\nalias = "onec"\nlanguage = "bsl"\n',
        encoding="utf-8",
    )
    err_path = home / "indexer.err"
    err = err_path.open("w+b")
    daemon = subprocess.Popen(
        [str(binary), "daemon", "run"],
        stdin=subprocess.DEVNULL,
        stdout=err,
        stderr=err,
        env=env,
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    runtime: dict[str, Any] = {}
    ready = False
    serve: subprocess.Popen[str] | None = None
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and daemon.poll() is None:
            try:
                runtime = json.loads((home / "daemon.json").read_text(encoding="utf-8"))
                if runtime["pid"] != daemon.pid or runtime["http_host"] != "127.0.0.1":
                    raise DemoError("Демон сообщил чужой pid или адрес")
                with opener.open(f"http://127.0.0.1:{runtime['http_port']}/health", timeout=0.5) as health:
                    paths = json.load(health)["paths"]
                ready = len(paths) == 1 and os.path.samefile(paths[0]["path"], mirror) and paths[0]["status"] == "ready"
                if ready:
                    break
            except (OSError, ValueError, KeyError):
                pass
            time.sleep(0.1)
        if not ready:
            err.flush()
            tail = err_path.read_text(encoding="utf-8", errors="replace")[-4000:]
            raise DemoError(f"Демон не готов, код {daemon.poll()}\n{tail}")
        log.append("isolated daemon ready")
        serve = subprocess.Popen(
            [str(binary), "serve", "--config", str(cfg), "--transport", "stdio"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=err,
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

        def rpc(method: str, params: dict[str, Any] | None = None, req_id: int | None = None) -> Any:
            message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
            if params is not None:
                message["params"] = params
            if req_id is not None:
                message["id"] = req_id
            assert serve is not None and serve.stdin is not None
            serve.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
            serve.stdin.flush()
            if req_id is None:
                return None
            wait_until = time.monotonic() + 15
            while True:
                line = lines.get(timeout=max(0.1, wait_until - time.monotonic()))
                if line is None:
                    raise DemoError("stdio закрылся до ответа")
                payload = json.loads(line)
                if payload.get("id") == req_id:
                    return payload

        initialized = rpc(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "passport-demo", "version": "1"},
            },
            1,
        )
        if "result" not in initialized:
            raise DemoError(f"initialize не удался: {initialized}")
        rpc("notifications/initialized")
        listed = rpc("tools/list", {}, 2)
        names = [item["name"] for item in listed["result"]["tools"]]
        log.append("tools/list: " + ", ".join(sorted(names)))
        if "get_object_profile" not in names or "grep_code" not in names:
            raise DemoError("В первом tools/list нет get_object_profile или grep_code")

        def call(name: str, arguments: dict[str, Any], req_id: int) -> dict[str, Any]:
            reply = rpc("tools/call", {"name": name, "arguments": arguments}, req_id)
            if "result" not in reply:
                raise DemoError(f"{name} не вернул result: {reply}")
            return reply

        profile = call("get_object_profile", {"repo": "onec", "full_name": OBJECT_NAME}, 3)
        grep_code = call("grep_code", {"repo": "onec", "regex": GREP_REGEX}, 4)
        version = subprocess.run(
            [str(binary), "--version"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        return {
            "initialize": initialized,
            "tools": names,
            "profile": profile,
            "grep_code": grep_code,
            "version_stdout": version.stdout.strip(),
            "version_stderr": version.stderr.strip(),
        }
    finally:
        if serve is not None:
            close(serve)
        if daemon.poll() is None and ready:
            try:
                opener.open(
                    urllib.request.Request(
                        f"http://127.0.0.1:{runtime['http_port']}/stop",
                        data=b"",
                        method="POST",
                    ),
                    timeout=2,
                ).close()
                daemon.wait(8)
            except (OSError, subprocess.TimeoutExpired):
                pass
        close(daemon)
        err.close()
        log.append("owned daemon stopped")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Снять свежие ответы локального MCP по синтетической выгрузке, "
            "импортировать черновик паспорта и напечатать Markdown без подтверждений."
        )
    )
    parser.add_argument("--binary", type=Path, default=DEFAULT_BINARY, help="Путь к bsl-indexer")
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE, help="Синтетическая выгрузка")
    parser.add_argument("--out", type=Path, required=True, help="Каталог для новых файлов прогона")
    parser.add_argument("--snapshot-id", default="synthetic-passport-demo")
    parser.add_argument("--snapshot-date", default="2026-12-21")
    parser.add_argument(
        "--binary-origin",
        default="unspecified",
        help="Откуда взят бинарник: local-build, release-archive или иной ярлык для журнала",
    )
    args = parser.parse_args(argv)
    binary = args.binary.resolve()
    fixture = args.fixture.resolve()
    if not binary.is_file():
        print(f"Нет бинарника: {binary}", file=sys.stderr)
        return 1
    if not fixture.is_dir():
        print(f"Нет синтетической выгрузки: {fixture}", file=sys.stderr)
        return 1
    if args.out.exists():
        print(f"Отказ: каталог уже существует: {args.out}", file=sys.stderr)
        return 1

    args.out.mkdir(parents=True)
    log: list[str] = []
    with tempfile.TemporaryDirectory(prefix="passport-demo-") as tmp:
        home = Path(tmp)
        mirror = home / "mirror"
        shutil.copytree(fixture, mirror)
        log.append(f"mirror copied from {fixture}")
        captured = run_stdio(binary, mirror, home, log)

    profile_tool = tool_json(captured["profile"])
    grep_tool = tool_json(captured["grep_code"])
    write_json(args.out / "get_object_profile.stdio.json", captured["profile"])
    write_json(args.out / "grep_code.stdio.json", captured["grep_code"])
    write_json(args.out / "get_object_profile.tool.json", profile_tool)
    write_json(args.out / "grep_code.tool.json", grep_tool)

    import_cmd = [
        sys.executable,
        str(ROOT / "scripts" / "30_import_passport_draft.py"),
        "--profile",
        str(args.out / "get_object_profile.tool.json"),
        "--grep-code",
        str(args.out / "grep_code.tool.json"),
        "--snapshot-id",
        args.snapshot_id,
        "--snapshot-date",
        args.snapshot_date,
        "--output",
        str(args.out / "draft.findings.json"),
    ]
    imported = subprocess.run(import_cmd, check=False, capture_output=True, text=True, encoding="utf-8")
    if imported.returncode != 0:
        print(imported.stderr, file=sys.stderr)
        return imported.returncode
    log.append("draft imported without confirmation")

    render_cmd = [
        sys.executable,
        str(ROOT / "scripts" / "29_render_document_passport.py"),
        str(args.out / "draft.findings.json"),
        "--output",
        str(args.out / "draft.passport.md"),
    ]
    rendered = subprocess.run(render_cmd, check=False, capture_output=True, text=True, encoding="utf-8")
    if rendered.returncode != 0:
        print(rendered.stderr, file=sys.stderr)
        return rendered.returncode
    log.append("draft markdown rendered")

    draft = json.loads((args.out / "draft.findings.json").read_text(encoding="utf-8"))
    statuses = sorted({item.get("status") for item in draft.get("findings", [])})
    provenance = {
        "workbench_root": str(ROOT),
        "fixture": str(fixture),
        "binary": str(binary),
        "binary_sha256": sha256_file(binary),
        "binary_origin": args.binary_origin,
        "binary_version": captured["version_stdout"] or captured["version_stderr"],
        "object": OBJECT_NAME,
        "grep_regex": GREP_REGEX,
        "snapshot_id": args.snapshot_id,
        "snapshot_date": args.snapshot_date,
        "draft_statuses": statuses,
        "scenario": "fresh-mcp",
        "log": log,
    }
    write_json(args.out / "provenance.json", provenance)
    (args.out / "run.log").write_text("\n".join(log) + "\n", encoding="utf-8")
    print(f"fresh MCP draft written to {args.out}")
    print(f"binary sha256 {provenance['binary_sha256']}")
    print(f"draft statuses {statuses}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
