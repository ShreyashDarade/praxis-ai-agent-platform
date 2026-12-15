"""Praxis Buddy: approve the agent's permission requests from your phone over Bluetooth LE.

This machine advertises a GATT service (Windows peripheral role, WinRT). A phone opens the
Buddy page (praxis/runtime/server/static/buddy.html, Chrome on Android, Web Bluetooth),
connects, reads what is waiting, and writes a decision:

    status    read / notify   {"pending": 2, "sessions": 3}
    pending   read / notify   [{"session": "...", "id": "ab12cd34", "tool": "bash", "what": "..."}]
    decision  write           "<PIN>:<request id>:allow" or ":deny"

A decision is accepted only with the 6-digit pairing PIN shown in the Praxis window; three
wrong PINs lock the service until it is restarted. Nothing else is exposed: no transcript,
no files, no way to send prompts.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
from typing import Any
from uuid import UUID

SERVICE_UUID = UUID("6f1a0001-5e2d-4a7b-9c3d-7072617869a1")
STATUS_UUID = UUID("6f1a0002-5e2d-4a7b-9c3d-7072617869a1")
PENDING_UUID = UUID("6f1a0003-5e2d-4a7b-9c3d-7072617869a1")
DECISION_UUID = UUID("6f1a0004-5e2d-4a7b-9c3d-7072617869a1")
MAX_PAYLOAD = 500  # a conservative single-read size for BLE
MAX_WRONG_PINS = 3
# Windows.Devices.Bluetooth.BluetoothError, in words a person can act on.
BLUETOOTH_ERRORS = {
    1: "Bluetooth is turned off. Turn it on in Settings, then start Buddy again.",
    2: "the Bluetooth adapter is busy with another app",
    5: "Bluetooth is disabled by policy on this machine",
    6: "this Bluetooth adapter cannot act as a peripheral",
    7: "Bluetooth is disabled for apps in Windows privacy settings",
    8: "Windows needs consent to use Bluetooth",
}


class BuddyCore:
    """Everything except the radio: what to show, and how to apply a decision (testable)."""

    def __init__(self, manager) -> None:
        self.manager = manager
        self.pin = f"{secrets.randbelow(10**6):06d}"
        self.wrong = 0
        self.decisions: list[dict[str, Any]] = []

    def pending(self) -> list[dict[str, Any]]:
        out = []
        for sid in self.manager.list():
            prompter = self.manager.get(sid).prompter
            for rid, info in getattr(prompter, "info", {}).items():
                future = prompter.pending.get(rid)
                if future is not None and not future.done():
                    out.append(
                        {
                            "session": sid[-6:],
                            "id": rid,
                            "tool": info.get("tool", ""),
                            "what": str(info.get("target") or info.get("description", ""))[:120],
                        }
                    )
        return out

    def status_bytes(self) -> bytes:
        return json.dumps(
            {
                "pending": len(self.pending()),
                "sessions": len(self.manager.list()),
                "locked": self.locked,
            }
        ).encode()

    def pending_bytes(self) -> bytes:
        items = self.pending()
        data = json.dumps(items).encode()
        while len(data) > MAX_PAYLOAD and items:
            items = items[:-1]
            for item in items:
                item["what"] = item["what"][:60]
            data = json.dumps(items).encode()
        return data

    @property
    def locked(self) -> bool:
        return self.wrong >= MAX_WRONG_PINS

    def decide(self, raw: bytes) -> str:
        from praxis.runtime.permissions import Answer

        if self.locked:
            return "locked"
        try:
            pin, rid, verdict = raw.decode("utf-8").strip().split(":")
        except ValueError:
            return "malformed"
        if not secrets.compare_digest(pin, self.pin):
            self.wrong += 1
            return "wrong pin"
        if verdict not in ("allow", "deny"):
            return "malformed"
        for sid in self.manager.list():
            prompter = self.manager.get(sid).prompter
            if rid in prompter.pending:
                ok = prompter.respond(
                    rid, Answer(verdict == "allow", message="answered from Praxis Buddy")
                )
                if ok:
                    self.decisions.append({"id": rid, "verdict": verdict})
                    return "ok"
        return "unknown request"


class BuddyRadio:
    """The GATT peripheral, on the Windows Bluetooth stack (WinRT via bleak-winrt)."""

    def __init__(self, core: BuddyCore) -> None:
        self.core = core
        self.provider = None
        self.chars: dict[str, Any] = {}
        self.loop: asyncio.AbstractEventLoop | None = None

    async def start(self) -> str:
        from bleak_winrt.windows.devices.bluetooth.genericattributeprofile import (
            GattCharacteristicProperties as P,
        )
        from bleak_winrt.windows.devices.bluetooth.genericattributeprofile import (
            GattLocalCharacteristicParameters,
            GattProtectionLevel,
            GattServiceProvider,
            GattServiceProviderAdvertisingParameters,
        )

        self.loop = asyncio.get_running_loop()
        made = await GattServiceProvider.create_async(SERVICE_UUID)
        self.provider = made.service_provider
        if self.provider is None:
            code = int(made.error)
            raise RuntimeError(
                BLUETOOTH_ERRORS.get(code, f"could not create the GATT service (error {code})")
            )
        for key, uuid, props in (
            ("status", STATUS_UUID, P.READ | P.NOTIFY),
            ("pending", PENDING_UUID, P.READ | P.NOTIFY),
            ("decision", DECISION_UUID, P.WRITE),
        ):
            params = GattLocalCharacteristicParameters()
            params.characteristic_properties = props
            params.read_protection_level = GattProtectionLevel.PLAIN
            params.write_protection_level = GattProtectionLevel.PLAIN
            result = await self.provider.service.create_characteristic_async(uuid, params)
            char = result.characteristic
            if char is None:
                raise RuntimeError(f"could not create the {key} characteristic ({result.error})")
            if key == "decision":
                char.add_write_requested(self._on_write)
            else:
                char.add_read_requested(self._reader(key))
            self.chars[key] = char
        adv = GattServiceProviderAdvertisingParameters()
        adv.is_connectable = True
        adv.is_discoverable = True
        # pywinrt folds the parameters overload into start_advertising(params).
        start = getattr(self.provider, "start_advertising_with_parameters", None)
        start(adv) if start else self.provider.start_advertising(adv)
        await asyncio.sleep(0.5)
        return self.status()

    def status(self) -> str:
        """GattServiceProviderAdvertisementStatus, in words."""
        names = {0: "created", 1: "stopped", 2: "started", 3: "aborted", 4: "started (partial)"}
        if self.provider is None:
            return "off"
        raw = self.provider.advertisement_status
        return names.get(int(raw), str(raw))

    def _reader(self, key: str):
        def handler(sender, args):
            deferral = args.get_deferral()
            payload = self.core.status_bytes() if key == "status" else self.core.pending_bytes()
            asyncio.run_coroutine_threadsafe(self._respond_read(args, payload, deferral), self.loop)

        return handler

    @staticmethod
    async def _respond_read(args, payload: bytes, deferral) -> None:
        from bleak_winrt.windows.storage.streams import DataWriter

        try:
            request = await args.get_request_async()
            writer = DataWriter()
            writer.write_bytes(list(payload))
            request.respond_with_value(writer.detach_buffer())
        finally:
            deferral.complete()

    def _on_write(self, sender, args) -> None:
        deferral = args.get_deferral()
        asyncio.run_coroutine_threadsafe(self._handle_write(args, deferral), self.loop)

    async def _handle_write(self, args, deferral) -> None:
        from bleak_winrt.windows.storage.streams import DataReader

        try:
            request = await args.get_request_async()
            reader = DataReader.from_buffer(request.value)
            data = bytes(reader.read_bytes(reader.unconsumed_buffer_length))
            self.core.decide(data)
            request.respond()
        finally:
            deferral.complete()

    def stop(self) -> None:
        provider, self.provider = self.provider, None
        if provider is not None:
            with contextlib.suppress(OSError):  # it may never have started advertising
                provider.stop_advertising()
