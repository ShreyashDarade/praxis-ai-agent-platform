"""Edge cases for the HTTP server, the stdio protocol and the CLI, as real processes."""

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
from common import check, free_port, run, section, workspace

from praxis.runtime.sdk import RemoteClient, RemoteError

ROOT = Path(__file__).resolve().parent.parent
PY = f'"{sys.executable}"'
PROCS: list[subprocess.Popen] = []


def env_for(home: Path, **extra) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("PRAXIS_CODE")}
    env.update(PRAXIS_CODE_HOME=str(home), PYTHONPATH=str(ROOT), PYTHONUNBUFFERED="1", **extra)
    return env


async def start_server(
    project: Path, home: Path, script, *args: str, **env
) -> tuple[subprocess.Popen, str]:
    port = free_port()
    model = "echo"
    if script is not None:
        model = str(project / f"script-{port}.json")
        Path(model).write_text(json.dumps(script))
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "praxis.runtime",
            "serve",
            "--port",
            str(port),
            "--provider",
            "scripted",
            "--model",
            model,
            *args,
        ],
        cwd=project,
        env=env_for(home, **env),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    PROCS.append(proc)
    url = f"http://127.0.0.1:{port}"
    async with httpx.AsyncClient() as http:
        for _ in range(100):
            try:
                if (await http.get(url + "/healthz")).status_code == 200:
                    return proc, url
            except httpx.TransportError:
                await asyncio.sleep(0.1)
    raise RuntimeError(
        "server did not start: "
        + (proc.stdout.read(2000).decode() if proc.poll() is not None else "timeout")
    )


def cli(project, home, *args, input_text=None, timeout=60):
    return subprocess.run(
        [sys.executable, "-m", "praxis.runtime", *args],
        cwd=project,
        env=env_for(home),
        input=input_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


async def main() -> None:
    project, home = workspace()
    ask_write = [
        [
            {
                "type": "tool_use",
                "id": "w1",
                "name": "write_file",
                "input": {"path": "served.txt", "content": "hi"},
            }
        ],
        [{"type": "text", "text": "written"}],
    ]
    slow_bash = [
        [
            {
                "type": "tool_use",
                "id": "s1",
                "name": "bash",
                "input": {"command": f'{PY} "{project / "sleeper.py"}"'},
            }
        ],
        [{"type": "text", "text": "woke"}],
    ]
    pidfile = project / "pid.txt"
    (project / "sleeper.py").write_text(
        f"import os,time\nopen(r'{pidfile}','w').write(str(os.getpid()))\ntime.sleep(60)\n"
    )

    try:
        # ------------------------------------------------------------ HTTP: permission round trip
        section("HTTP: permission round-trip over the wire")
        proc, url = await start_server(project, home, ask_write)
        async with RemoteClient(url) as client:
            sid = await client.create_session(str(project))
            seen, answered = [], False
            async for event in client.send(sid, "write the file"):
                seen.append(event.kind)
                if event.kind == "permission_request" and not answered:
                    answered = True
                    await client.answer_permission(sid, event.data["id"], True)
            check(
                "permission_request" in seen
                and "tool_result" in seen
                and (project / "served.txt").read_text() == "hi",
                f"ask -> HTTP answer -> tool ran ({seen})",
            )
            sid2 = await client.create_session(str(project))
            (project / "served.txt").unlink()
            async for event in client.send(sid2, "write it again"):
                if event.kind == "permission_request":
                    await client.answer_permission(
                        sid2, event.data["id"], False, message="no thanks"
                    )
            check(not (project / "served.txt").exists(), "denial over HTTP -> file not written")
            msgs = await client.transcript(sid2)
            check(
                any("declined" in str(m) and "no thanks" in str(m) for m in msgs),
                "the denial reason reached the model's transcript",
            )

            section("HTTP: errors and edge cases")
            async with httpx.AsyncClient(base_url=url) as http:
                check(
                    (
                        await http.post(
                            "/v1/sessions",
                            content="{not json",
                            headers={"content-type": "application/json"},
                        )
                    ).status_code
                    == 422,
                    "malformed JSON body -> 422",
                )
                check(
                    (await http.get("/v1/sessions/nope")).status_code == 404,
                    "unknown session -> 404",
                )
                check(
                    (await http.post("/v1/sessions/nope/messages", json={"text": "x"})).status_code
                    == 404,
                    "message to unknown session -> 404",
                )
                r = await http.post("/v1/sessions", json={"cwd": str(project / "does-not-exist")})
                check(
                    r.status_code == 400 and "not a directory" in r.json()["detail"],
                    f"bad cwd -> 400 ({r.json()['detail'][:50]})",
                )
                r = await http.post(f"/v1/sessions/{sid}/messages", json={"text": ""})
                check(r.status_code == 422, "empty message text -> 422")
                r = await http.post(
                    f"/v1/sessions/{sid}/permissions/nonexistent", json={"allow": True}
                )
                check(r.status_code == 404, "answering a non-existent permission request -> 404")
                r = await http.post(
                    f"/v1/sessions/{sid}/messages",
                    content=b"x" * 1_500_000,
                    headers={"content-type": "application/json"},
                )
                check(r.status_code == 413, "1.5MB body -> 413")
                check(
                    (await http.get(f"/v1/sessions/{sid}/tasks")).json() == {"tasks": []},
                    "tasks endpoint",
                )
                check(
                    (await http.delete(f"/v1/sessions/{sid}")).status_code == 200
                    and (await http.delete(f"/v1/sessions/{sid}")).status_code == 404,
                    "DELETE closes once, then 404",
                )
                r = await http.post(
                    "/v1/sessions", json={"cwd": str(project), "resume": "../../etc"}
                )
                check(r.status_code == 400, "path-traversal resume id -> 400")
        proc.terminate()

        # ------------------------------------------------------------ HTTP: auth, limits, timeouts
        section("HTTP: auth, session limits, allowed roots, permission timeout")
        other = project.parent / "elsewhere"
        other.mkdir()
        proc, url = await start_server(
            project,
            home,
            ask_write,
            "--set",
            "server.auth_token_env=PRAXIS_TEST_TOKEN",
            "--set",
            "server.max_sessions=2",
            "--set",
            f'server.allowed_cwd_roots=["{project.as_posix()}"]',
            "--set",
            "server.permission_timeout_seconds=1",
            PRAXIS_TEST_TOKEN="s3cret",
        )
        async with httpx.AsyncClient(base_url=url) as http:
            check(
                (await http.get("/healthz")).status_code == 200,
                "/healthz is reachable without a token (for load balancers)",
            )
            check((await http.post("/v1/sessions", json={})).status_code == 401, "no token -> 401")
            check(
                (
                    await http.post(
                        "/v1/sessions", json={}, headers={"Authorization": "Bearer wrong"}
                    )
                ).status_code
                == 401,
                "wrong token -> 401",
            )
            h = {"Authorization": "Bearer s3cret"}
            r = await http.post("/v1/sessions", json={"cwd": str(other)}, headers=h)
            check(r.status_code == 403, "cwd outside allowed_cwd_roots -> 403")
            a = await http.post("/v1/sessions", json={"cwd": str(project)}, headers=h)
            b = await http.post("/v1/sessions", json={"cwd": str(project)}, headers=h)
            c = await http.post("/v1/sessions", json={"cwd": str(project)}, headers=h)
            check(
                (a.status_code, b.status_code, c.status_code) == (201, 201, 429),
                f"max_sessions=2: third create -> 429 ({a.status_code},{b.status_code},{c.status_code})",
            )
            (project / "served.txt").unlink(missing_ok=True)
            t0 = time.time()
            async with RemoteClient(url, token="s3cret") as client:
                outcome = [e async for e in client.send(a.json()["id"], "write it")]
            check(
                not (project / "served.txt").exists() and time.time() - t0 < 10,
                f"an unanswered permission ask is DENIED after the timeout, not hung ({time.time() - t0:.1f}s)",
            )
            try:
                async with RemoteClient(url, token="bad") as client:
                    await client.create_session()
                check(False, "SDK accepted a bad token")
            except RemoteError as exc:
                check(exc.status == 401, "SDK raises RemoteError(401) for a bad token")
        proc.terminate()

        # ------------------------------------------------------------ HTTP: busy, cancel, disconnect
        section("HTTP: busy session, cancel, client disconnect")
        proc, url = await start_server(project, home, slow_bash, "--allow", "bash")
        async with httpx.AsyncClient(base_url=url, timeout=30) as http:
            sid = (await http.post("/v1/sessions", json={"cwd": str(project)})).json()["id"]
            first = asyncio.create_task(
                http.post(f"/v1/sessions/{sid}/messages", json={"text": "sleep", "stream": False})
            )
            for _ in range(100):
                if pidfile.exists() and pidfile.read_text():
                    break
                await asyncio.sleep(0.1)
            pid = int(pidfile.read_text())
            r = await http.post(
                f"/v1/sessions/{sid}/messages", json={"text": "again", "stream": False}
            )
            check(r.status_code == 409, "a second message while a turn runs -> 409")
            check(
                (await http.get(f"/v1/sessions/{sid}")).json()["busy"] is True,
                "status reports busy",
            )
            await http.post(f"/v1/sessions/{sid}/cancel")
            body = (await asyncio.wait_for(first, 15)).json()
            check(
                any(e["kind"] == "cancelled" for e in body["events"]),
                "cancel endpoint ends the running turn",
            )
            await asyncio.sleep(0.5)
            check(not subprocess_alive(pid), "...and killed its subprocess")
            check(
                (await http.get(f"/v1/sessions/{sid}")).json()["busy"] is False,
                "session is idle again",
            )

            pidfile.unlink()
            sid = (await http.post("/v1/sessions", json={"cwd": str(project)})).json()["id"]
            async with http.stream(
                "POST", f"/v1/sessions/{sid}/messages", json={"text": "sleep", "stream": True}
            ) as resp:
                # Keep reading in the background: breaking out of aiter_lines() closes the
                # stream, and the server would cancel the turn before the subprocess starts.
                async def drain() -> None:
                    async for _line in resp.aiter_lines():
                        pass

                reader = asyncio.create_task(drain())
                for _ in range(200):
                    if pidfile.exists() and pidfile.read_text():
                        break
                    await asyncio.sleep(0.1)
                pid = int(pidfile.read_text())
                reader.cancel()
                with contextlib.suppress(asyncio.CancelledError, httpx.HTTPError):
                    await reader
            # leaving the `with` closes the connection mid-turn
            for _ in range(80):
                if not (await http.get(f"/v1/sessions/{sid}")).json()["busy"]:
                    break
                await asyncio.sleep(0.25)
            await asyncio.sleep(0.5)
            check(
                not (await http.get(f"/v1/sessions/{sid}")).json()["busy"]
                and not subprocess_alive(pid),
                "client disconnect cancels the turn and kills its subprocess (no orphaned work)",
            )
        proc.terminate()

        # ------------------------------------------------------------ stdio protocol
        section("stdio JSON-RPC")
        sp = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "praxis.runtime",
                "serve",
                "--stdio",
                "--provider",
                "scripted",
                "--model",
                str(next(project.glob("script-*.json"))) if False else "echo",
            ],
            cwd=project,
            env=env_for(home),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        PROCS.append(sp)

        def send(obj):
            sp.stdin.write((obj if isinstance(obj, str) else json.dumps(obj)) + "\n")
            sp.stdin.flush()

        def recv():
            return json.loads(sp.stdout.readline())

        send("this is not json")
        check(
            recv()["error"]["code"] == -32700,
            "malformed JSON -> parse error -32700 (server keeps running)",
        )
        send({"hello": 1})
        check(recv()["error"]["code"] == -32600, "missing 'method' -> invalid request -32600")
        send({"jsonrpc": "2.0", "id": 1, "method": "nope"})
        check(recv()["error"]["code"] == -32601, "unknown method -> -32601")
        send({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": []})
        check(recv()["error"]["code"] == -32602, "params that are not an object -> -32602")
        send({"jsonrpc": "2.0", "id": 3, "method": "initialize"})
        check(recv()["result"]["protocol"] == 1, "initialize")
        send(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "session/prompt",
                "params": {"session_id": "none", "text": "x"},
            }
        )
        check(
            "no session" in recv()["error"]["message"],
            "prompt to an unknown session -> error, not a crash",
        )
        send({"jsonrpc": "2.0", "id": 5, "method": "session/new", "params": {"cwd": str(project)}})
        sid = recv()["result"]["session_id"]
        send({"jsonrpc": "2.0", "id": 6, "method": "session/prompt", "params": {"session_id": sid}})
        check(recv()["error"]["code"] == -32602, "missing 'text' -> -32602")
        send(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "session/prompt",
                "params": {"session_id": sid, "text": "   "},
            }
        )
        check(recv()["error"]["code"] == -32602, "blank text -> -32602")
        send({"jsonrpc": "2.0", "method": "initialize"})  # notification: must produce NO reply
        send(
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "session/prompt",
                "params": {"session_id": sid, "text": "ping"},
            }
        )
        frames = []
        while True:
            frame = recv()
            frames.append(frame)
            if frame.get("id") == 8:
                break
        events = [
            f["params"]["event"]["kind"] for f in frames if f.get("method") == "session/event"
        ]
        check(
            "assistant_message" in events
            and frames[-1]["result"] == {"stop": "end"}
            and all("id" not in f or f["id"] == 8 for f in frames),
            f"prompt streams events then answers its id; the notification got no reply ({events})",
        )
        send({"jsonrpc": "2.0", "id": 9, "method": "shutdown"})
        check(recv()["result"]["ok"] is True, "shutdown acknowledged")
        try:
            code = sp.wait(timeout=10)
            check(code == 0, f"server exits cleanly after shutdown (code {code})")
        except subprocess.TimeoutExpired:
            check(False, "server did not exit after shutdown")
        sp2 = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "praxis.runtime",
                "serve",
                "--stdio",
                "--provider",
                "scripted",
                "--model",
                "echo",
            ],
            cwd=project,
            env=env_for(home),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        PROCS.append(sp2)
        sp2.stdin.close()  # EOF: the IDE went away
        try:
            check(sp2.wait(timeout=10) == 0, "stdin EOF -> clean exit (no orphaned server)")
        except subprocess.TimeoutExpired:
            check(False, "server kept running after stdin EOF")

        # ------------------------------------------------------------ CLI
        section("CLI exit codes and modes")
        r = cli(
            project,
            home,
            "-p",
            "hello",
            "--provider",
            "scripted",
            "--model",
            "echo",
            "--output-format",
            "stream-json",
        )
        lines = [json.loads(ln) for ln in r.stdout.splitlines() if ln.strip()]
        check(
            r.returncode == 0 and lines[-1]["kind"] == "turn_end",
            f"stream-json: every line is JSON, ends with turn_end ({len(lines)} events)",
        )
        r = cli(
            project,
            home,
            "-p",
            "hello",
            "--provider",
            "scripted",
            "--model",
            str(project / "missing.json"),
        )
        check(
            r.returncode != 0 and "Traceback" not in r.stderr,
            f"missing script file -> clean error, no traceback (exit {r.returncode}: {r.stderr.strip()[:80]})",
        )
        r = cli(
            project,
            home,
            "--resume",
            "nonexistent",
            "-p",
            "x",
            "--provider",
            "scripted",
            "--model",
            "echo",
        )
        check(
            r.returncode == 2 and "cannot resume" in r.stderr,
            "--resume of a missing session -> exit 2 + message",
        )
        r = cli(project, home, "--set", "permissions.mode=banana", "config")
        check(
            r.returncode == 2 and "invalid settings" in r.stderr,
            "invalid --set value -> exit 2, no traceback",
        )
        r = cli(
            project,
            home,
            "--mode",
            "bypass",
            "--provider",
            "scripted",
            "--model",
            "echo",
            "-p",
            "hi",
        )
        check(r.returncode == 0, "--mode bypass is an explicit opt-in on the command line")
        r = cli(project, home, "cmd", "/plugin list")
        check(r.returncode == 0 and "no plugins" in r.stdout, "cmd runs a slash command offline")
        r = cli(
            project,
            home,
            "--provider",
            "scripted",
            "--model",
            "echo",
            input_text="/status\n/mode plan\n/mode\n/exit\n",
        )
        check(
            r.returncode == 0 and "mode: plan" in r.stdout and "bye" in r.stdout,
            "REPL over piped stdin: commands run, /exit quits",
        )
        r = cli(project, home, "--provider", "scripted", "--model", "echo", input_text="hello\n")
        check(
            r.returncode == 0 and "echo: hello" in r.stdout,
            "REPL exits cleanly on EOF (Ctrl-D) after answering",
        )
    finally:
        for p in PROCS:
            if p.poll() is None:
                p.kill()


def subprocess_alive(pid: int) -> bool:
    if os.name == "nt":
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True
        ).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


if __name__ == "__main__":
    run(main)
