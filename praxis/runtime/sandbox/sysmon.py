# ruff: noqa: E501
"""Host sensor: Sysmon on this Windows machine, read through the event log.

The sandbox VM has its own sensors (praxis.runtime.sandbox.edr). This covers the host:
what processes start, which shells reach the network, and what tries to persist
(autorun keys, startup items). Sysmon is installed once with administrator rights; the
install grants the signed-in user read access to its log, so Praxis reads it without
elevation.
"""

from __future__ import annotations

import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from typing import Any

CHANNEL = "Microsoft-Windows-Sysmon/Operational"
NS = {"e": "http://schemas.microsoft.com/win/2004/08/events/event"}
EVENT_NAMES = {
    1: "Process created",
    3: "Network connection",
    5: "Process ended",
    6: "Driver loaded",
    7: "Image loaded",
    8: "Remote thread created",
    10: "Process accessed",
    11: "File created",
    12: "Registry key created or deleted",
    13: "Registry value set",
    15: "File stream created",
    22: "DNS query",
    23: "File deleted",
    25: "Process tampering",
}
SUSPICIOUS = [
    (
        1,
        "CommandLine",
        re.compile(r"-(e|enc|encodedcommand)\s+[A-Za-z0-9+/=]{20,}", re.I),
        "Encoded PowerShell command",
    ),
    (
        1,
        "CommandLine",
        re.compile(r"\b(iex|invoke-expression)\b.*(downloadstring|iwr|invoke-webrequest)", re.I),
        "Download and run in PowerShell",
    ),
    (
        13,
        "TargetObject",
        re.compile(r"\\CurrentVersion\\Run", re.I),
        "Program set to run at sign-in",
    ),
    (
        11,
        "TargetFilename",
        re.compile(r"\\Start Menu\\Programs\\Startup\\", re.I),
        "File added to Startup",
    ),
    (8, "TargetImage", re.compile(r".", re.I), "Code injected into another process"),
    (25, "Image", re.compile(r".", re.I), "Process image tampered with"),
]


def status() -> dict[str, Any]:
    if sys.platform != "win32":
        return {"available": False, "installed": False, "running": False, "detail": "Windows only"}
    try:
        out = subprocess.run(
            ["sc.exe", "query", "Sysmon64"], capture_output=True, text=True, timeout=10
        )
    except OSError as exc:
        return {"available": True, "installed": False, "running": False, "detail": str(exc)}
    installed = out.returncode == 0
    running = "RUNNING" in out.stdout
    return {"available": True, "installed": installed, "running": running,
            "detail": None if installed else "Sysmon is not installed on this computer"}  # fmt: skip


def _parse(xml: str) -> dict[str, Any]:
    root = ET.fromstring(xml)
    system = root.find("e:System", NS)
    eid = int(system.findtext("e:EventID", default="0", namespaces=NS))
    created = system.find("e:TimeCreated", NS)
    record = int(system.findtext("e:EventRecordID", default="0", namespaces=NS))
    data = {
        d.get("Name"): (d.text or "")
        for d in root.findall("e:EventData/e:Data", NS)
        if d.get("Name")
    }
    flags = [
        label for event, field, pattern, label in SUSPICIOUS
        if event == eid and pattern.search(data.get(field, ""))
    ]  # fmt: skip
    summary = {
        1: lambda: data.get("CommandLine") or data.get("Image", ""),
        3: lambda: f"{data.get('Image', '')} -> {data.get('DestinationIp', '')}:{data.get('DestinationPort', '')}",
        11: lambda: data.get("TargetFilename", ""),
        12: lambda: data.get("TargetObject", ""),
        13: lambda: f"{data.get('TargetObject', '')} = {data.get('Details', '')}",
        22: lambda: f"{data.get('Image', '')} asked for {data.get('QueryName', '')}",
    }.get(eid, lambda: data.get("Image", ""))()
    return {
        "record": record,
        "at": created.get("SystemTime") if created is not None else None,
        "event_id": eid,
        "rule": flags[0] if flags else EVENT_NAMES.get(eid, f"Event {eid}"),
        "suspicious": bool(flags),
        "output": summary[:500],
        "image": data.get("Image", ""),
        "user": data.get("User", ""),
    }


def events(limit: int = 100, suspicious_only: bool = False, since: int = 0) -> list[dict[str, Any]]:
    """Newest first. `since` skips records already seen (EventRecordID)."""
    import win32evtlog

    query = "*" if not since else f"*[System[EventRecordID>{int(since)}]]"
    handle = win32evtlog.EvtQuery(CHANNEL, win32evtlog.EvtQueryReverseDirection, query)
    out: list[dict[str, Any]] = []
    scanned = 0
    while len(out) < limit and scanned < 5000:
        batch = win32evtlog.EvtNext(handle, 100)
        if not batch:
            break
        for item in batch:
            scanned += 1
            event = _parse(win32evtlog.EvtRender(item, win32evtlog.EvtRenderEventXml))
            if suspicious_only and not event["suspicious"]:
                continue
            out.append(event)
            if len(out) >= limit:
                break
    return out
