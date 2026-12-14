from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from praxis.runtime.kernel.errors import RuntimeFault
from praxis.runtime.kernel.types import Event


class RemoteError(RuntimeFault):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"HTTP {status}: {detail}")
        self.status = status


class RemoteClient:
    def __init__(self, base_url: str, token: str | None = None, timeout: float = 600.0) -> None:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), headers=headers, timeout=timeout
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> RemoteClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    @staticmethod
    def _raise(response: httpx.Response) -> None:
        if response.is_success:
            return
        try:
            detail = response.json().get("detail", response.text)
        except ValueError:
            detail = response.text
        raise RemoteError(response.status_code, str(detail))

    async def _json(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        response = await self._http.request(method, url, **kwargs)
        self._raise(response)
        return response.json()

    async def create_session(
        self, cwd: str | None = None, mode: str | None = None, resume: str | None = None
    ) -> str:
        data = await self._json(
            "POST", "/v1/sessions", json={"cwd": cwd, "mode": mode, "resume": resume}
        )
        return data["id"]

    async def send(self, session_id: str, text: str) -> AsyncIterator[Event]:
        async with self._http.stream(
            "POST", f"/v1/sessions/{session_id}/messages", json={"text": text, "stream": True}
        ) as response:
            if not response.is_success:
                await response.aread()
                self._raise(response)
            async for line in response.aiter_lines():
                if line.startswith("data: "):
                    row = json.loads(line[6:])
                    yield Event(row["kind"], row["data"])

    async def answer_permission(
        self,
        session_id: str,
        request_id: str,
        allow: bool,
        remember: bool = False,
        message: str = "",
    ) -> None:
        await self._json(
            "POST",
            f"/v1/sessions/{session_id}/permissions/{request_id}",
            json={"allow": allow, "remember": remember, "message": message},
        )

    async def cancel(self, session_id: str) -> None:
        await self._json("POST", f"/v1/sessions/{session_id}/cancel")

    async def transcript(self, session_id: str) -> list[dict[str, Any]]:
        return (await self._json("GET", f"/v1/sessions/{session_id}/transcript"))["messages"]

    async def close_session(self, session_id: str) -> None:
        await self._json("DELETE", f"/v1/sessions/{session_id}")
