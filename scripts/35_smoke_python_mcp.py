#!/usr/bin/env python3
"""Repeatable stdio smoke for the shipped Python MCP servers.

Starts each server, runs initialize, tools/list, and one content call on a
public fixture. Help-index search is NOT_RUN when the checkout has no public
.hbk fixture; a missing path is checked separately as an honest refusal.
A second pass starts the same servers with a throwaway interpreter that has
no fastmcp and requires a clear refusal. Child processes are placed in a
Windows job that is closed when the check ends. API keys are not passed to
the children, and HTTP is pointed at a closed local port.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

RPC_TIMEOUT_DEFAULT = 30

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    JobObjectExtendedLimitInformation = 9

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]


def child_env(root: Path) -> dict[str, str]:
    keep = {
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "SYSTEMDRIVE",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PROGRAMW6432",
        "APPDATA",
        "LOCALAPPDATA",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "OS",
    }
    env = {key: value for key, value in os.environ.items() if key.upper() in keep}
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["WORKBENCH_ROOT"] = str(root)
    env["HTTP_PROXY"] = "http://127.0.0.1:9"
    env["HTTPS_PROXY"] = "http://127.0.0.1:9"
    env["ALL_PROXY"] = "http://127.0.0.1:9"
    env["NO_PROXY"] = ""
    return env


def create_job() -> int | None:
    if sys.platform != "win32":
        return None
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise OSError(f"CreateJobObjectW failed: {ctypes.get_last_error()}")
    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok = kernel32.SetInformationJobObject(
        job,
        JobObjectExtendedLimitInformation,
        ctypes.byref(info),
        ctypes.sizeof(info),
    )
    if not ok:
        kernel32.CloseHandle(job)
        raise OSError(f"SetInformationJobObject failed: {ctypes.get_last_error()}")
    return job


def assign_job(job: int | None, proc: subprocess.Popen) -> None:
    if job is None:
        return
    if not kernel32.AssignProcessToJobObject(job, int(proc._handle)):
        raise OSError(f"AssignProcessToJobObject failed: {ctypes.get_last_error()}")


def close_job(job: int | None) -> None:
    if job:
        kernel32.CloseHandle(job)


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        code = wintypes.DWORD()
        ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return bool(ok) and code.value == 259
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


class Row:
    def __init__(self, server: str, step: str, status: str, detail: str) -> None:
        self.server = server
        self.step = step
        self.status = status
        self.detail = detail

    def line(self) -> str:
        return f"SERVER {self.server} STEP {self.step} STATUS {self.status} {self.detail}".rstrip()


class Session:
    def __init__(self, name: str, python: Path, script: Path, root: Path, timeout: float) -> None:
        self.name = name
        self.python = python
        self.script = script
        self.root = root
        self.timeout = timeout
        self.proc: subprocess.Popen | None = None
        self.job: int | None = None
        self.q: queue.Queue = queue.Queue()
        self.stderr_path = Path(tempfile.mkdtemp(prefix="wb-mcp-err-")) / "stderr.txt"
        self.stderr_file = None
        self._next = 1

    def start(self) -> None:
        self.stderr_file = self.stderr_path.open("w", encoding="utf-8", errors="replace")
        self.job = create_job()
        self.proc = subprocess.Popen(
            [str(self.python), "-u", str(self.script)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.stderr_file,
            cwd=str(self.script.parent),
            env=child_env(self.root),
        )
        assign_job(self.job, self.proc)

        def read() -> None:
            assert self.proc is not None and self.proc.stdout is not None
            while True:
                line = self.proc.stdout.readline()
                if not line:
                    self.q.put(None)
                    return
                self.q.put(line)

        threading.Thread(target=read, daemon=True).start()

    def stderr_text(self) -> str:
        if self.stderr_file:
            self.stderr_file.flush()
        if self.stderr_path.exists():
            return self.stderr_path.read_text(encoding="utf-8", errors="replace")
        return ""

    def close(self) -> None:
        proc = self.proc
        if proc is not None and proc.stdin is not None:
            try:
                proc.stdin.close()
            except OSError:
                pass
        if proc is not None:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        close_job(self.job)
        self.job = None
        if proc is not None and proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        if self.stderr_file:
            self.stderr_file.close()
            self.stderr_file = None
        shutil.rmtree(self.stderr_path.parent, ignore_errors=True)

    def rpc(self, method: str, params: dict | None = None, note: bool = False) -> dict | None:
        assert self.proc is not None and self.proc.stdin is not None
        message: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        if not note:
            message["id"] = self._next
            self._next += 1
        payload = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
        self.proc.stdin.write(payload)
        self.proc.stdin.flush()
        if note:
            return None
        deadline = time.monotonic() + self.timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"{self.name} {method} timed out after {self.timeout}s")
            try:
                line = self.q.get(timeout=remaining)
            except queue.Empty as exc:
                raise TimeoutError(f"{self.name} {method} timed out after {self.timeout}s") from exc
            if line is None:
                raise RuntimeError(f"{self.name} stdout EOF. stderr:\n{self.stderr_text()[-2000:]}")
            text = line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            parsed = json.loads(text)
            if parsed.get("id") == message["id"]:
                return parsed


def tool_text(response: dict) -> str:
    result = response.get("result") or {}
    parts = []
    for item in result.get("content") or []:
        if isinstance(item, dict) and item.get("type") == "text":
            parts.append(item.get("text") or "")
    return "\n".join(parts)


def list_tools(session: Session) -> list[str]:
    names: list[str] = []
    cursor = None
    while True:
        params: dict = {}
        if cursor:
            params["cursor"] = cursor
        listed = session.rpc("tools/list", params)
        if listed is None or "error" in listed:
            raise RuntimeError(f"tools/list failed: {json.dumps(listed, ensure_ascii=False)[:800]}")
        result = listed.get("result") or {}
        for item in result.get("tools") or []:
            name = item.get("name")
            if name:
                names.append(name)
        cursor = result.get("nextCursor")
        if not cursor:
            return names


def initialize(session: Session) -> dict:
    init = session.rpc(
        "initialize",
        {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "python-mcp-smoke", "version": "1"},
        },
    )
    if init is None or "error" in init or "result" not in init:
        raise RuntimeError(f"initialize failed: {json.dumps(init, ensure_ascii=False)[:800]}")
    session.rpc("notifications/initialized", note=True)
    return init


def call_tool(session: Session, name: str, arguments: dict) -> str:
    called = session.rpc("tools/call", {"name": name, "arguments": arguments})
    if called is None:
        raise RuntimeError(f"{name} returned no response")
    text = tool_text(called)
    if "error" in called and not text:
        raise RuntimeError(f"{name} error: {json.dumps(called, ensure_ascii=False)[:800]}")
    return text


def public_hbk(root: Path) -> list[Path]:
    fixtures = root / "tests" / "fixtures"
    if not fixtures.is_dir():
        return []
    found = list(fixtures.rglob("*.hbk")) + list(fixtures.rglob("*.HBK"))
    return sorted({path.resolve() for path in found})


def check_server(
    server: str,
    python: Path,
    script: Path,
    root: Path,
    timeout: float,
    call_name: str | None,
    arguments: dict | None,
    expect: list[str],
    skip_call_reason: str | None,
) -> list[Row]:
    rows: list[Row] = []
    session = Session(server, python, script, root, timeout)
    pid = 0
    try:
        session.start()
        pid = session.proc.pid if session.proc else 0
        init = initialize(session)
        info = (init.get("result") or {}).get("serverInfo") or {}
        protocol = (init.get("result") or {}).get("protocolVersion")
        rows.append(
            Row(
                server,
                "initialize",
                "PASS",
                f"protocol={protocol} server={info.get('name')} version={info.get('version')} pid={pid}",
            )
        )
        names = list_tools(session)
        rows.append(Row(server, "tools/list", "PASS", "tools=" + ",".join(names)))
        if skip_call_reason:
            rows.append(Row(server, call_name or "content", "NOT_RUN", skip_call_reason))
            return rows
        if not call_name or call_name not in names:
            rows.append(
                Row(
                    server,
                    call_name or "content",
                    "FAIL",
                    f"tool {call_name} is not in the tools/list result",
                )
            )
            return rows
        text = call_tool(session, call_name, arguments or {})
        missing = [item for item in expect if item not in text]
        if missing:
            rows.append(Row(server, call_name, "FAIL", f"response missing {missing}: {text[:500]}"))
        else:
            compact = " ".join(text.split())
            rows.append(Row(server, call_name, "PASS", "matched=" + ",".join(expect) + " " + compact[:240]))
        return rows
    except Exception as exc:
        step = "initialize" if not rows else ("tools/list" if len(rows) == 1 else (call_name or "content"))
        rows.append(Row(server, step, "FAIL", f"{type(exc).__name__}: {exc}"))
        return rows
    finally:
        session.close()
        if pid and pid_alive(pid):
            rows.append(Row(server, "cleanup", "FAIL", f"pid {pid} still running after cleanup"))


def check_help_refusal(python: Path, script: Path, root: Path, timeout: float) -> Row:
    session = Session("help-index", python, script, root, timeout)
    missing = root / "tests" / "fixtures" / "missing-help-corpus"
    try:
        session.start()
        initialize(session)
        names = list_tools(session)
        if "reindex_help" not in names:
            return Row("help-index", "reindex_help", "FAIL", "reindex_help is not in the tools/list result")
        text = call_tool(session, "reindex_help", {"path": str(missing)})
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            return Row("help-index", "reindex_help", "FAIL", f"refusal was not JSON: {text[:400]}")
        error = str(payload.get("error", ""))
        if payload.get("ok") is False and "Path not found" in error:
            return Row("help-index", "reindex_help", "PASS", " ".join(text.split())[:400])
        return Row("help-index", "reindex_help", "FAIL", f"expected an honest missing-path refusal, got: {text[:400]}")
    except Exception as exc:
        return Row("help-index", "reindex_help", "FAIL", f"{type(exc).__name__}: {exc}")
    finally:
        session.close()


def refusal_message(text: str) -> str | None:
    lowered = text.lower()
    if "fastmcp" not in lowered:
        return None
    if "no module named" in lowered or "not installed" in lowered:
        preferred = []
        for line in text.splitlines():
            low = line.lower()
            if "fastmcp" not in low:
                continue
            if "no module named" in low or "not installed" in low:
                return line.strip()
            preferred.append(line.strip())
        if preferred:
            return preferred[-1]
    return None


def check_missing_dependency(python: Path, script: Path, server: str, root: Path, timeout: float) -> Row:
    job = create_job()
    stderr_dir = Path(tempfile.mkdtemp(prefix="wb-mcp-miss-"))
    stderr_path = stderr_dir / "stderr.txt"
    proc = None
    try:
        with stderr_path.open("w", encoding="utf-8", errors="replace") as stderr_file:
            proc = subprocess.Popen(
                [str(python), "-u", str(script)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=stderr_file,
                cwd=str(script.parent),
                env=child_env(root),
            )
            assign_job(job, proc)
            try:
                stdout, _ = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                close_job(job)
                job = None
                return Row(server, "missing-fastmcp", "FAIL", f"process did not refuse within {timeout}s")
        stderr = stderr_path.read_text(encoding="utf-8", errors="replace")
        combined = stdout.decode("utf-8", errors="replace") + "\n" + stderr
        message = refusal_message(combined)
        if proc.returncode == 0:
            return Row(server, "missing-fastmcp", "FAIL", "process exited 0 without fastmcp")
        if message is None:
            return Row(
                server,
                "missing-fastmcp",
                "FAIL",
                f"exit {proc.returncode} without a fastmcp refusal: {combined[-400:]}",
            )
        return Row(server, "missing-fastmcp", "PASS", f"exit {proc.returncode} {message}")
    finally:
        close_job(job)
        if proc is not None and proc.poll() is None:
            proc.kill()
        shutil.rmtree(stderr_dir, ignore_errors=True)


def make_empty_venv(host_python: Path) -> Path:
    directory = Path(tempfile.mkdtemp(prefix="wb-mcp-empty-"))
    created = subprocess.run(
        [str(host_python), "-m", "venv", str(directory)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=60,
    )
    if created.returncode != 0:
        shutil.rmtree(directory, ignore_errors=True)
        detail = created.stderr.decode("utf-8", errors="replace")[-400:]
        raise RuntimeError(f"empty venv failed: {detail}")
    python = directory / "Scripts" / "python.exe"
    if not python.is_file():
        python = directory / "bin" / "python"
    if not python.is_file():
        shutil.rmtree(directory, ignore_errors=True)
        raise RuntimeError(f"empty venv has no interpreter: {directory}")
    return directory


def main() -> int:
    parser = argparse.ArgumentParser(description="Stdio smoke for the Python MCP servers.")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--python", type=Path, default=None)
    parser.add_argument("--timeout", type=float, default=RPC_TIMEOUT_DEFAULT)
    args = parser.parse_args()
    root = args.root.resolve()
    python = (args.python or (root / ".venv" / "Scripts" / "python.exe")).resolve()
    if not python.is_file():
        print(f"FAIL .venv interpreter not found: {python}. Run scripts\\setup.ps1 first.")
        return 1

    fixture = root / "tests" / "fixtures" / "code-index-045"
    servers = {
        "skills": root / "tools" / "skills-bridge" / "server.py",
        "prompt-gallery": root / "tools" / "prompt-gallery" / "server.py",
        "help-index": root / "tools" / "help-index-mcp" / "server.py",
    }
    for name, script in servers.items():
        if not script.is_file():
            print(f"FAIL server script not found: {script}")
            return 1
    if not fixture.is_dir():
        print(f"FAIL public fixture not found: {fixture}")
        return 1

    print(f"SMOKE_ROOT={root}")
    print(f"SMOKE_PYTHON={python}")
    print("CHILD_API_KEYS=none")
    print("CHILD_PROXY=http://127.0.0.1:9")

    sentinel = subprocess.Popen(
        [str(python), "-c", "import time; time.sleep(120)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    rows: list[Row] = []
    empty_dir: Path | None = None
    try:
        rows.extend(
            check_server(
                "skills",
                python,
                servers["skills"],
                root,
                args.timeout,
                "find_object",
                {"name": "ПилотИндекса", "source_path": str(fixture), "limit": 5},
                ["\"ok\": true", "ПилотИндекса", "22222222-2222-2222-2222-222222222222"],
                None,
            )
        )
        rows.extend(
            check_server(
                "prompt-gallery",
                python,
                servers["prompt-gallery"],
                root,
                args.timeout,
                "prompt_gallery_get",
                {
                    "name": "explain-module",
                    "task": "public fixture",
                    "context": "CommonModules/ПилотИндекса/Ext/Module.bsl",
                },
                ["\"ok\": true", "explain-module", "ЗаказНаряд"],
                None,
            )
        )
        hbk = public_hbk(root)
        if hbk:
            rows.extend(
                check_server(
                    "help-index",
                    python,
                    servers["help-index"],
                    root,
                    args.timeout,
                    "search_help",
                    {"query": "справка", "limit": 5},
                    ["\"ok\": true"],
                    None,
                )
            )
        else:
            rows.extend(
                check_server(
                    "help-index",
                    python,
                    servers["help-index"],
                    root,
                    args.timeout,
                    "search_help",
                    None,
                    [],
                    "no public .hbk fixture under tests/fixtures",
                )
            )
        rows.append(check_help_refusal(python, servers["help-index"], root, args.timeout))

        if sentinel.poll() is not None:
            rows.append(Row("smoke", "sentinel", "FAIL", "unrelated python process exited during the smoke"))
        else:
            rows.append(Row("smoke", "sentinel", "PASS", f"pid {sentinel.pid} stayed alive"))

        empty_dir = make_empty_venv(python)
        empty_python = empty_dir / "Scripts" / "python.exe"
        if not empty_python.is_file():
            empty_python = empty_dir / "bin" / "python"
        for name, script in servers.items():
            rows.append(check_missing_dependency(empty_python, script, name, root, args.timeout))
    except Exception as exc:
        rows.append(Row("smoke", "run", "FAIL", f"{type(exc).__name__}: {exc}"))
    finally:
        if sentinel.poll() is None:
            sentinel.kill()
            sentinel.wait(timeout=5)
        if empty_dir is not None:
            shutil.rmtree(empty_dir, ignore_errors=True)

    for row in rows:
        print(row.line())
    counts = {"PASS": 0, "FAIL": 0, "NOT_RUN": 0}
    for row in rows:
        counts[row.status] = counts.get(row.status, 0) + 1
    print(f"SUMMARY PASS={counts['PASS']} FAIL={counts['FAIL']} NOT_RUN={counts['NOT_RUN']}")
    return 1 if counts["FAIL"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
