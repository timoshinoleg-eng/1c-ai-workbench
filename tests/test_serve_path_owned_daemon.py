# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Штатный `serve --path` из каталога с пробелами. Не прямой вызов `--config`."""

from __future__ import annotations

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

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "code-index-045"
MODULE = "CommonModules/ПилотИндекса/Ext/Module.bsl"


def _indexer() -> Path:
    candidates = []
    if os.environ.get("BSL_INDEXER"):
        candidates.append(Path(os.environ["BSL_INDEXER"]))
    candidates.extend(
        [
            ROOT / "tools" / "code-index-mcp" / "target" / "release" / "bsl-indexer",
            ROOT / "tools" / "code-index-mcp" / "target" / "release" / "bsl-indexer.exe",
        ]
    )
    for path in candidates:
        if path.is_file():
            return path
    pytest.skip("bsl-indexer is not built")


def _close(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    if proc.stdin not in (None, subprocess.DEVNULL) and not proc.stdin.closed:
        proc.stdin.close()
    if proc.poll() is None:
        try:
            proc.wait(8)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    if proc.stdout not in (None, subprocess.DEVNULL) and proc.stdout is not proc.stderr and not proc.stdout.closed:
        proc.stdout.close()


def _health(runtime: dict) -> dict:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{runtime['http_port']}/health", timeout=2) as response:
        return json.load(response)


def _start_foreign(exe: Path, home: Path, root: Path, err) -> tuple[subprocess.Popen, dict]:
    (home / "daemon.toml").write_text(
        '[daemon]\nhttp_host = "127.0.0.1"\nhttp_port = 0\n[[paths]]\npath = '
        + json.dumps(root.as_posix())
        + '\nalias = "onec"\nlanguage = "bsl"\n',
        encoding="utf-8",
    )
    env = dict(os.environ, CODE_INDEX_HOME=str(home), CODE_INDEX_DAEMON_DETACHED="1", NO_COLOR="1")
    proc = subprocess.Popen(
        [str(exe), "daemon", "run"],
        stdin=subprocess.DEVNULL,
        stdout=err,
        stderr=err,
        env=env,
    )
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and proc.poll() is None:
        try:
            runtime = json.loads((home / "daemon.json").read_text(encoding="utf-8"))
            health = _health(runtime)
            if runtime.get("pid") == proc.pid and health.get("pid") == proc.pid:
                return proc, runtime
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(0.05)
    _close(proc)
    raise AssertionError("foreign daemon did not become ready")


def _serve_path(exe: Path, home: Path, root: Path, err) -> tuple[subprocess.Popen, queue.Queue]:
    env = dict(os.environ, CODE_INDEX_HOME=str(home), NO_COLOR="1")
    server = subprocess.Popen(
        [str(exe), "serve", "--path", f"onec={root}", "--transport", "stdio"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=err,
        text=True,
        encoding="utf-8",
        env=env,
    )
    inbox: queue.Queue = queue.Queue()

    def read() -> None:
        assert server.stdout is not None
        for line in server.stdout:
            inbox.put(line)
        inbox.put(None)

    threading.Thread(target=read, daemon=True).start()
    return server, inbox


def _rpc(server: subprocess.Popen, inbox: queue.Queue, method: str, params: dict | None, ident: int | None):
    message = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        message["params"] = params
    if ident is not None:
        message["id"] = ident
    assert server.stdin is not None
    server.stdin.write(json.dumps(message) + "\n")
    server.stdin.flush()
    if ident is None:
        return None
    deadline = time.monotonic() + 30
    while True:
        line = inbox.get(timeout=max(0.1, deadline - time.monotonic()))
        if line is None:
            raise AssertionError("stdio EOF")
        payload = json.loads(line)
        if payload.get("id") == ident:
            return payload


def _tool_body(reply: dict) -> dict:
    result = reply["result"]
    assert not result.get("isError")
    return result.get("structuredContent") or json.loads(result["content"][0]["text"])


def _session(exe: Path, home: Path, root: Path, err) -> int:
    server, inbox = _serve_path(exe, home, root, err)
    try:
        init = _rpc(
            server,
            inbox,
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "serve-path", "version": "0"},
            },
            1,
        )
        assert "result" in init
        _rpc(server, inbox, "notifications/initialized", None, None)
        listed = _rpc(server, inbox, "tools/list", {}, 2)
        names = {item["name"] for item in listed["result"]["tools"]}
        assert "get_object_profile" in names
        assert "read_file" in names
        expected = (root / MODULE).read_text(encoding="utf-8-sig").splitlines()[0]
        read = _tool_body(
            _rpc(
                server,
                inbox,
                "tools/call",
                {
                    "name": "read_file",
                    "arguments": {"repo": "onec", "path": MODULE, "line_start": 1, "line_end": 1},
                },
                3,
            )
        )
        content = read.get("result", read).get("content", "")
        assert expected in content
        profile = _tool_body(
            _rpc(
                server,
                inbox,
                "tools/call",
                {
                    "name": "get_object_profile",
                    "arguments": {"repo": "onec", "full_name": "CommonModule.ПилотИндекса"},
                },
                4,
            )
        )
        body = profile.get("result", profile)
        assert body.get("found") is True
        assert body.get("full_name") == "CommonModule.ПилотИндекса"
        assert body.get("name") == "ПилотИндекса"
        modules = body.get("modules") or []
        assert any(MODULE in str(item.get("code_path", "")).replace("\\", "/") for item in modules)
        runtime = json.loads((home / "daemon.json").read_text(encoding="utf-8"))
        return int(runtime["pid"])
    finally:
        _close(server)


def _wait_dead(pid: int) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return
        time.sleep(0.05)
    raise AssertionError(f"owned daemon pid {pid} is still running")


def test_serve_path_owns_daemon_and_leaves_foreign_daemon() -> None:
    exe = _indexer()
    with (
        tempfile.TemporaryDirectory(prefix="wb path ") as own_tmp,
        tempfile.TemporaryDirectory(prefix="wb foreign ") as foreign_tmp,
        tempfile.TemporaryFile() as err,
    ):
        own_home = Path(own_tmp)
        foreign_home = Path(foreign_tmp)
        own_root = own_home / "source mirror"
        foreign_root = foreign_home / "source mirror"
        shutil.copytree(FIXTURE, own_root)
        shutil.copytree(FIXTURE, foreign_root)
        foreign_proc = None
        try:
            foreign_proc, foreign_runtime = _start_foreign(exe, foreign_home, foreign_root, err)
            owned_pid = _session(exe, own_home, own_root, err)
            _wait_dead(owned_pid)
            assert _health(foreign_runtime)["pid"] == foreign_proc.pid
            owned_again = _session(exe, own_home, own_root, err)
            _wait_dead(owned_again)
            assert foreign_proc.poll() is None
            assert _health(foreign_runtime)["pid"] == foreign_proc.pid
        finally:
            if foreign_proc is not None and foreign_proc.poll() is None:
                try:
                    runtime = json.loads((foreign_home / "daemon.json").read_text(encoding="utf-8"))
                    health = _health(runtime)
                    if runtime.get("pid") == foreign_proc.pid and health.get("pid") == foreign_proc.pid:
                        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                        opener.open(
                            urllib.request.Request(
                                f"http://127.0.0.1:{runtime['http_port']}/stop",
                                data=b"",
                                method="POST",
                            ),
                            timeout=2,
                        ).close()
                        foreign_proc.wait(8)
                except (OSError, ValueError, KeyError):
                    _close(foreign_proc)


def _pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        probe = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            check=False,
        )
        return str(pid) in probe.stdout
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True
