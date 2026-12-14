# Real-run checks

These are not pytest. Each script exercises the runtime for real (actual files, subprocesses, git,
the clock, HTTP, a browser) and prints `PASS`/`FAIL` lines with evidence. Exit code is non-zero if
anything failed. Run from this folder with the repo on `PYTHONPATH`:

```bash
cd e2e && PYTHONPATH=.. python edge_tools.py      # tools, config, memory, scheduler
PYTHONPATH=.. python edge_loop.py                 # agent loop: cancel, retries, compaction, plan mode, hooks, resume
PYTHONPATH=.. python edge_server.py               # real HTTP server, stdio protocol and CLI processes
PYTHONPATH=.. python features.py                  # each feature end to end (takes ~80s: it waits for a real cron tick)
PYTHONPATH=.. python features.py --live           # ...plus scenarios against a REAL model
```

| Script | Needs | Model used |
|---|---|---|
| `edge_tools.py` | Python 3.11, repo deps | none |
| `edge_loop.py` | same | `ScriptedModel`: a deterministic stand-in so failures can be injected (429s, mid-stream drops, empty replies) |
| `edge_server.py` | same, plus a free localhost port | `provider = "scripted"` |
| `features.py` | `git` on PATH; for the browser check `pip install playwright && playwright install chromium` (skipped if absent) | none |
| `features.py --live` | `OPENAI_API_KEY` (or `--provider anthropic` with `ANTHROPIC_API_KEY` that has credit) | real; spend is capped by `--budget` (default 40,000 tokens via a shared ledger). A full tool-using turn costs about 1,400 tokens |

The scripted model is **not** a language model; anything it proves is about the runtime, not about
model behaviour. Model behaviour is what `--live` checks.
