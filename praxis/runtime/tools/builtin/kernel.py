"""Persistent notebook kernels: real Jupyter kernels via jupyter_client + ipykernel.

One kernel per notebook. Cell outputs are built from the kernel's IOPub
messages with nbformat's own `output_from_msg`, so streams, results, rich
display data (images, HTML) and errors are saved exactly as Jupyter would
save them. A cell that runs past its timeout is *interrupted* (the
kernel and its variables survive, as in Jupyter's stop button); only a
kernel that ignores the interrupt is restarted.

`notebook.python` picks the interpreter (e.g. the project's venv). That
interpreter needs `ipykernel` installed.
"""

from __future__ import annotations

import asyncio
import contextlib
import subprocess
import sys
import time
from dataclasses import dataclass, field
from queue import Empty
from typing import Any

import nbformat
from jupyter_client.kernelspec import KernelSpec, KernelSpecManager
from jupyter_client.manager import AsyncKernelManager

_KERNEL_NAME = "praxis-python"
_INTERRUPT_GRACE_SECONDS = 5.0


class _InterpreterSpecs(KernelSpecManager):
    """Serves one kernel spec: ipykernel on the configured interpreter."""

    def __init__(self, python: str, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._python = python

    def get_kernel_spec(self, kernel_name: str) -> KernelSpec:
        return KernelSpec(
            argv=[self._python, "-m", "ipykernel_launcher", "-f", "{connection_file}"],
            display_name=f"Python ({self._python})",
            language="python",
        )


@dataclass
class CellResult:
    outputs: list[Any] = field(default_factory=list)  # nbformat output nodes
    execution_count: int | None = None
    error: str | None = None  # "Ename: evalue" when the cell failed

    def summary(self, limit: int = 300) -> str:
        parts: list[str] = []
        for out in self.outputs:
            if out.output_type == "stream":
                parts.append(out.text)
            elif out.output_type in ("execute_result", "display_data"):
                parts.append(out.data.get("text/plain", f"[{', '.join(out.data)}]"))
        if self.error:
            parts.append(self.error)
        return "".join(parts).strip()[:limit]


class Kernel:
    def __init__(self, python: str | None = None) -> None:
        self._python = python or sys.executable
        self._manager: AsyncKernelManager | None = None
        self._client: Any = None

    async def start(self) -> None:
        manager = AsyncKernelManager(
            kernel_name=_KERNEL_NAME, kernel_spec_manager=_InterpreterSpecs(self._python)
        )
        # Outputs travel over the kernel's ZMQ channels; its own stdio is just noise.
        await manager.start_kernel(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        client = manager.client()
        client.start_channels()
        try:
            await client.wait_for_ready(timeout=60)
        except RuntimeError:
            client.stop_channels()
            await manager.shutdown_kernel(now=True)
            raise
        self._manager, self._client = manager, client

    async def run(self, code: str, timeout: float, max_output_chars: int = 20_000) -> CellResult:
        if self._manager is None or not await self._manager.is_alive():
            await self.shutdown()
            try:
                await self.start()
            except Exception as exc:  # noqa: BLE001 - reported to the model, not raised
                return CellResult(
                    error=f"KernelStartError: could not start a Jupyter kernel on "
                    f"{self._python} ({exc}); it needs ipykernel installed"
                )
        msg_id = self._client.execute(code, store_history=True, allow_stdin=False)
        result = CellResult()
        deadline = time.monotonic() + timeout
        interrupted = False
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 and not interrupted:
                await self._manager.interrupt_kernel()
                interrupted = True
                deadline = time.monotonic() + _INTERRUPT_GRACE_SECONDS
                continue
            if remaining <= 0:
                await self.shutdown()
                result.error = (
                    f"TimeoutError: cell exceeded {timeout:.0f}s and ignored the interrupt; "
                    "the kernel was restarted (state was lost)"
                )
                return result
            try:
                msg = await self._client.get_iopub_msg(timeout=min(remaining, 1.0))
            except (Empty, TimeoutError):
                if not await self._manager.is_alive():
                    await self.shutdown()
                    result.error = "KernelDied: the kernel process died (state was reset)"
                    return result
                continue
            if msg.get("parent_header", {}).get("msg_id") != msg_id:
                continue
            kind = msg["header"]["msg_type"]
            if kind == "status" and msg["content"].get("execution_state") == "idle":
                break
            if kind == "execute_input":
                result.execution_count = msg["content"].get("execution_count")
            elif kind == "clear_output":
                result.outputs.clear()
            elif kind in ("stream", "execute_result", "display_data", "error"):
                output = nbformat.v4.output_from_msg(msg)
                _truncate(output, max_output_chars)
                result.outputs.append(output)
                if kind == "error":
                    result.error = f"{output.ename}: {output.evalue}"
        if interrupted:
            result.error = (
                f"TimeoutError: cell exceeded {timeout:.0f}s and was interrupted "
                "(the kernel and its variables were kept)"
            )
        return result

    async def shutdown(self) -> None:
        if self._client is not None:
            with contextlib.suppress(Exception):
                self._client.stop_channels()
        if self._manager is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._manager.shutdown_kernel(now=True), timeout=10)
        self._manager, self._client = None, None


def _truncate(output: Any, limit: int) -> None:
    if output.output_type == "stream" and len(output.text) > limit:
        output.text = output.text[:limit] + f"\n... [{len(output.text) - limit} chars cut]"
    data = output.get("data")
    if isinstance(data, dict):
        for mime, value in list(data.items()):
            if isinstance(value, str) and len(value) > limit * (
                10 if mime.startswith("image/") else 1
            ):
                if mime.startswith("text/"):
                    data[mime] = value[:limit] + f"\n... [{len(value) - limit} chars cut]"
                else:
                    del data[mime]
                    data.setdefault("text/plain", f"[{mime} output dropped: too large]")


async def shutdown_kernels(services: dict) -> None:
    for kernel in list(services.pop("kernels", {}).values()):
        await kernel.shutdown()
