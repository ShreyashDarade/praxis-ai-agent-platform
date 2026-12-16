"""Native messaging host: Chrome or Edge starts this when the Praxis extension connects.

It relays between the browser (stdin/stdout, 4-byte length + JSON, the native messaging
framing) and the Praxis bridge (named pipe, HMAC-authenticated). When Praxis is not
running it tells the extension so and keeps retrying, so the extension can show
"waiting for Praxis".

Messages from this host to the browser may be at most 1 MB, so larger ones are split
into {"type": "chunk"} pieces the extension puts back together.
"""

from __future__ import annotations

import json
import os
import struct
import sys
import threading
import time
from multiprocessing.connection import Client
from pathlib import Path

from praxis.runtime.browser.bridge import bridge_key, pipe_address

CHUNK = 700_000  # characters of JSON per piece, well under the 1 MB limit
_out_lock = threading.Lock()


def _read_message(stream) -> dict | None:
    header = stream.read(4)
    if len(header) < 4:
        return None
    (size,) = struct.unpack("<I", header)
    return json.loads(stream.read(size).decode("utf-8"))


def _write_raw(stream, data: bytes) -> None:
    with _out_lock:
        stream.write(struct.pack("<I", len(data)) + data)
        stream.flush()


def send_to_browser(stream, message: dict) -> None:
    text = json.dumps(message)
    if len(text) <= CHUNK:
        _write_raw(stream, text.encode("utf-8"))
        return
    cid = f"c{time.time_ns()}"
    pieces = [text[i : i + CHUNK] for i in range(0, len(text), CHUNK)]
    for n, piece in enumerate(pieces):
        _write_raw(
            stream,
            json.dumps(
                {"type": "chunk", "cid": cid, "seq": n, "last": n == len(pieces) - 1, "data": piece}
            ).encode("utf-8"),
        )


def home_dir() -> Path:
    from praxis.runtime.config import runtime_home

    return runtime_home(dict(os.environ))


def main() -> None:
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    home = home_dir()
    address = pipe_address(home)
    state: dict = {"conn": None, "hello": None}
    stop = threading.Event()

    def pipe_reader(conn) -> None:
        try:
            while True:
                send_to_browser(stdout, conn.recv())
        except (EOFError, OSError):
            pass
        finally:
            state["conn"] = None
            send_to_browser(stdout, {"type": "status", "connected": False})

    def connector() -> None:
        notified = False
        while not stop.is_set():
            if state["conn"] is None and state["hello"] is not None:
                try:
                    conn = Client(address, family="AF_PIPE", authkey=bridge_key(home, create=False))
                    conn.send(state["hello"])
                    state["conn"] = conn
                    notified = False
                    send_to_browser(stdout, {"type": "status", "connected": True})
                    threading.Thread(target=pipe_reader, args=(conn,), daemon=True).start()
                except (OSError, ValueError, EOFError) as exc:
                    if not notified:
                        send_to_browser(
                            stdout, {"type": "status", "connected": False, "detail": str(exc)[:200]}
                        )
                        notified = True
                except Exception as exc:  # noqa: BLE001 - AuthenticationError: wrong install
                    send_to_browser(
                        stdout, {"type": "status", "connected": False, "detail": f"refused: {exc}"}
                    )
                    notified = True
            stop.wait(2.0)

    threading.Thread(target=connector, daemon=True).start()
    while True:
        try:
            message = _read_message(stdin)
        except (OSError, ValueError):
            break
        if message is None:
            break  # the browser closed the port
        if message.get("type") == "hello":
            state["hello"] = message
            continue
        conn = state["conn"]
        if conn is None:
            if message.get("type") == "result":
                continue  # Praxis went away mid-call; nothing to deliver to
            continue
        try:
            conn.send(message)
        except OSError:
            state["conn"] = None
    stop.set()


if __name__ == "__main__":
    main()

