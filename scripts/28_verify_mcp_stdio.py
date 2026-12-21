import argparse
import json
import os
import pathlib
import queue
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request

wb = pathlib.Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description="Configured stdio MCP cold-start contract for a synthetic 1C fixture.")
parser.add_argument("--binary", type=pathlib.Path, default=wb / "tools/code-index-mcp/target/release/bsl-indexer.exe")
parser.add_argument("--fixture", type=pathlib.Path, default=wb / "tests/fixtures/code-index-045")
args = parser.parse_args()
exe = args.binary.resolve(strict=True)
fixture = args.fixture.resolve(strict=True)


def close(p):
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


with tempfile.TemporaryDirectory(prefix="wb-cold-") as t, tempfile.TemporaryFile() as err:
    home = pathlib.Path(t)
    root = home / "mirror"
    shutil.copytree(fixture, root)
    env = dict(os.environ, CODE_INDEX_HOME=str(home), CODE_INDEX_DAEMON_DETACHED="1")
    cfg = home / "daemon.toml"
    cfg.write_text(
        '[daemon]\nhttp_host = "127.0.0.1"\nhttp_port = 0\n[[paths]]\npath = '
        + json.dumps(root.as_posix(), ensure_ascii=False)
        + '\nalias = "onec"\nlanguage = "bsl"\n',
        encoding="utf-8",
    )
    daemon = subprocess.Popen(
        [str(exe), "daemon", "run"],
        stdin=subprocess.DEVNULL,
        stdout=err,
        stderr=err,
        env=dict(env, NO_COLOR="1", RUST_BACKTRACE="1"),
    )
    try:
        deadline = time.monotonic() + 60
        ready = False
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        while time.monotonic() < deadline and daemon.poll() is None:
            try:
                rt = json.loads((home / "daemon.json").read_text(encoding="utf8"))
                if rt["pid"] != daemon.pid or rt["http_host"] != "127.0.0.1":
                    raise RuntimeError("isolated daemon reported unexpected owner or bind address")
                with opener.open(f"http://127.0.0.1:{rt['http_port']}/health", timeout=0.5) as h:
                    paths = json.load(h)["paths"]
                ready = len(paths) == 1 and os.path.samefile(paths[0]["path"], root) and paths[0]["status"] == "ready"
                if ready:
                    break
            except (OSError, ValueError, KeyError):
                # Health and daemon.json are absent until the isolated daemon is ready.
                pass
            time.sleep(0.1)
        if not ready:
            err.seek(0)
            print(err.read().decode("utf-8", errors="replace")[-8000:])
            raise RuntimeError(f'daemon not ready; exit {daemon.poll()}, last health {locals().get("paths")}')
        print("ISOLATED_DAEMON_READY", flush=True)
        p = subprocess.Popen(
            [str(exe), "serve", "--config", str(cfg), "--transport", "stdio"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=err,
            text=True,
            encoding="utf-8",
            env=env,
        )
        try:
            q = queue.Queue()

            def read():
                for line in p.stdout:
                    q.put(line)
                q.put(None)

            threading.Thread(target=read, daemon=True).start()

            def rpc(method, params=None, i=None):
                m = {"jsonrpc": "2.0", "method": method}
                if params is not None:
                    m["params"] = params
                if i is not None:
                    m["id"] = i
                p.stdin.write(json.dumps(m) + "\n")
                p.stdin.flush()
                if i is None:
                    return None
                deadline = time.monotonic() + 8
                while True:
                    line = q.get(timeout=max(0, deadline - time.monotonic()))
                    if line is None:
                        raise RuntimeError("stdio EOF")
                    j = json.loads(line)
                    if j.get("id") == i:
                        return j

            assert "result" in rpc(
                "initialize",
                {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "cold-probe", "version": "1"}},
                1,
            )
            rpc("notifications/initialized")

            def tool_names(i):
                return {x["name"] for x in rpc("tools/list", {}, i)["result"]["tools"]}

            first = tool_names(2)
            print("FIRST_LIST_PROFILE", "get_object_profile" in first, flush=True)

            def call(name, args, i):
                reply = rpc("tools/call", {"name": name, "arguments": dict(repo="onec", **args)}, i)["result"]
                assert not reply.get("isError"), reply
                b = reply.get("structuredContent") or json.loads(reply["content"][0]["text"])
                return b.get("result", b)

            path = next(root.rglob("*.bsl"))
            expected = path.read_text(encoding="utf-8-sig").splitlines()[0]
            r = call("read_file", {"path": path.relative_to(root).as_posix(), "line_start": 1, "line_end": 1}, 3)
            assert expected and expected in r.get("content", ""), sorted(r)
            print("READ_SOURCE_LINE_PASS", flush=True)
            assert "get_object_profile" in first, "first tools/list omitted get_object_profile"
            name = "CommonModule." + path.parents[1].name
            r = call("get_object_profile", {"full_name": name}, 5)
            assert r.get("found") is True and r.get("full_name") == name, sorted(r)
            print("PROFILE_CONTENT_PASS", flush=True)
        finally:
            close(p)
    finally:
        if daemon.poll() is None and locals().get("ready"):
            try:
                url = f"http://127.0.0.1:{rt['http_port']}/stop"
                opener.open(urllib.request.Request(url, data=b"", method="POST"), timeout=2).close()
                daemon.wait(8)
            except (OSError, subprocess.TimeoutExpired):
                # Stop is best-effort; the owned daemon is still closed below.
                pass
        close(daemon)
    assert daemon.poll() is not None
    print("OWNED_DAEMON_STOPPED", flush=True)
