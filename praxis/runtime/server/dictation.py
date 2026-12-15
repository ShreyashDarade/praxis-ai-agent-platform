# ruff: noqa: E501
"""Voice dictation on this machine, offline, with the Windows speech recognizer.

The desktop window (WebView2) has no Web Speech recognition, so the core runs a small
PowerShell worker on System.Speech: it listens to the default microphone (or a WAV file,
for tests) with a dictation grammar and prints each phrase as one JSON line. Nothing
leaves the machine.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from typing import Any

SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$culture = [Globalization.CultureInfo]::new($env:PRAXIS_DICTATION_CULTURE)
$info = [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers() |
  Where-Object { $_.Culture.Name -eq $culture.Name } | Select-Object -First 1
if (-not $info) { $info = [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers() | Select-Object -First 1 }
if (-not $info) { [Console]::WriteLine('{"error":"no speech recognizer is installed"}'); exit 2 }
$engine = [System.Speech.Recognition.SpeechRecognitionEngine]::new($info)
$engine.LoadGrammar([System.Speech.Recognition.DictationGrammar]::new())
try {
  if ($env:PRAXIS_DICTATION_WAV) { $engine.SetInputToWaveFile($env:PRAXIS_DICTATION_WAV) }
  else { $engine.SetInputToDefaultAudioDevice() }
} catch { [Console]::WriteLine((@{ error = "no microphone: $($_.Exception.Message)" } | ConvertTo-Json -Compress)); exit 3 }
[Console]::WriteLine((@{ ready = $info.Culture.Name } | ConvertTo-Json -Compress))
while ($true) {
  $result = $engine.Recognize([TimeSpan]::FromSeconds(30))
  if ($result -and $result.Text) {
    [Console]::WriteLine((@{ text = $result.Text; confidence = [math]::Round($result.Confidence, 2) } | ConvertTo-Json -Compress))
  } elseif ($env:PRAXIS_DICTATION_WAV) { break }
}
"""


class Dictation:
    """One listener per process; the composer polls it for new phrases."""

    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.phrases: list[dict[str, Any]] = []
        self.error: str | None = None
        self.ready = False
        self.language: str | None = None
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, culture: str = "en-US", wav: str | None = None) -> None:
        if sys.platform != "win32":
            raise RuntimeError("native dictation needs Windows")
        if self.running:
            return
        self.phrases, self.error, self.ready = [], None, False
        env = {
            **os.environ,
            "PRAXIS_DICTATION_CULTURE": culture,
            **({"PRAXIS_DICTATION_WAV": wav} if wav else {}),
        }
        self.proc = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-Command", SCRIPT],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
            env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )  # fmt: skip
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()

    def _read(self, proc: subprocess.Popen) -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            try:
                msg = json.loads(raw.decode("utf-8", errors="replace").strip() or "{}")
            except ValueError:
                continue
            with self._lock:
                if "error" in msg:
                    self.error = str(msg["error"])
                elif "ready" in msg:
                    self.ready, self.language = True, str(msg["ready"])
                elif msg.get("text"):
                    self.phrases.append({**msg, "at": time.time()})

    def take(self, since: int = 0) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self.running,
                "ready": self.ready,
                "language": self.language,
                "error": self.error,
                "phrases": self.phrases[since:],
                "next": len(self.phrases),
            }

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()


DICTATION = Dictation()

