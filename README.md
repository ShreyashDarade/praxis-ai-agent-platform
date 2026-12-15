# Praxis

Praxis is an AI assistant that does real work for you: it answers questions about your data,
changes code, uses your browser and your editor, and runs tasks across your systems. It
always asks before it changes anything.

It comes as **one Windows app**. Install it, add your AI key, and start. There are no servers
to set up and nothing is sent anywhere except to the AI model you choose.

![The Praxis desktop app](docs/screenshots/exe-overview.png)

---

## What it does, in plain words

- **You say what you want.** "Why did sales drop in the north last week?", "Fix the failing
  test", "Draft a reply to this invoice email".
- **Praxis works out the steps** and picks the right tools: your files, databases, terminal,
  browser, code editor, Google account.
- **You see every step** as it happens, with the evidence behind each answer.
- **Nothing changes without your OK.** Editing a file, running a command or writing to a
  system stops and waits for you. You can approve one change, keep part of an edit, or say no.
- **It runs on your computer.** Your keys are encrypted for your Windows account. Risky
  commands can run in a locked-down virtual machine instead of on your PC.

---

## Get it

1. Download **`Praxis_0.1.0_x64-setup.exe`** from the
   [Releases page](https://github.com/ShreyashDarade/praxis-ai-agent-platform/releases)
   (the repository is private: sign in to GitHub first).
2. Run it. It installs for your Windows account only, so no administrator rights are needed.
   Installing takes about 5 minutes.
3. Open **Praxis** from the Start menu. The very first start takes about 3 minutes while it
   sets up its database; after that it opens in about 20 seconds.

Needs Windows 10 or 11 (64-bit) and about 3 GB of free disk space.

### Your first five minutes

1. In the left menu choose **Code**, then the **Settings** tab.
2. Paste your **OpenAI** or **Anthropic** key under **Provider keys** and press **Save key**.
3. Under **Model**, pick the provider and type the model name (for example `gpt-6-luna`).
4. Under **Models for tasks and agents**, press **Use … for all** so everything uses the same
   model, then **Save models**.
5. Go to **Code → Sessions**, press **Start session**, and ask for something.

![Starting a session in the desktop app](docs/screenshots/exe-code.png)

Tip: press **Ctrl + Alt + Space** anywhere in Windows to open a new Praxis session.

---

## A tour

### Work on code together

Ask for a change and Praxis shows it as a diff. Keep the parts you like, reject the rest,
then apply. Only what you kept is written.

![Reviewing a proposed edit change by change](docs/screenshots/web-code-review.png)

When the work is done you get a clear record: what it was asked, what it changed, what it
found, and anything it built for you.

![A finished coding session](docs/screenshots/web-code-session.png)

### Build your own agents

An agent is a specialist with a job description, a short list of skills it may use and a
budget. Create one in a minute; plans can then hand it work. Agents only get skills that read
information, so anything that changes something still goes through your approval.

![Your agents next to the built-in ones](docs/screenshots/web-agents.png)

![Creating an agent](docs/screenshots/web-agent-editor.png)

### Choose your model and connect your tools

One page for everything Praxis needs from you: your AI keys and models (OpenAI, Anthropic,
Claude on AWS Bedrock or Google Vertex AI), your browser, your code editors, your Google
account, and the tools that reach outside the project folder.

![Settings](docs/screenshots/web-settings.png)

### Stay in control

Praxis can run commands inside a sandbox virtual machine with no access to your secrets and
only the websites you allow. Security sensors watch that sandbox and this computer, and you
can approve requests from your phone over Bluetooth.

![Security](docs/screenshots/web-security.png)

### The same thing in your browser

Teams can run Praxis on a server and open it in a browser instead. It is the same console,
with sign-in, roles and an audit trail.

![The Praxis launch page](docs/screenshots/web-launch.png)

---

## Everything it can do

| Area | What you get |
|---|---|
| **Ask and act** | Plain-language tasks that are planned, run step by step and checked; answers come with the evidence behind them. Exact numbers from your spreadsheets and databases using real SQL. |
| **Coding** | A coding agent with files, terminal, search, notebooks and git. Review edits change by change, comment on plans, rewind, run background sessions and schedule work. |
| **Your agents** | Create specialists from skills, with instructions and a budget. Built-in specialists handle SQL, schemas, charts, dashboards and metric checks. |
| **Your browser** | A Chrome / Edge extension: the agent reads pages, fills forms, clicks and takes screenshots, only inside its own green tab group. Stop it from the page at any time. Record a GIF of what it did, and teach it shortcuts. |
| **Your editor** | Extensions for VS Code, Cursor, Antigravity and Windsurf: chat, review each edit as a diff, "Fix with Praxis" on problems, merge-conflict help, and a debugger the agent can drive. |
| **Your computer** | Optional screen control (screenshots, mouse, keyboard), Word / Excel / PowerPoint reading and writing, SSH to your servers, and Android phones over adb. |
| **Your accounts** | Google Workspace: search and read Gmail, save drafts (never sends), Calendar, Drive, Docs and Sheets. |
| **Voice** | Dictate instead of typing. Works offline. |
| **Safety** | Approval before every change, permission rules, a sandbox VM with a website allowlist, security sensors (Falco in the sandbox, Sysmon on Windows), approvals from your phone, spending caps, and an audit trail. |
| **Teams (server mode)** | Sign-in with roles, tenants, schedules, dashboards, alerts, knowledge base, memory, a semantic layer and observability. |

---

## Where your things are kept

| What | Where |
|---|---|
| The program | `%LOCALAPPDATA%\Praxis` |
| Your data (database, settings, sessions) | `%LOCALAPPDATA%\ai.praxis.desktop` |
| Your AI keys and Google sign-in | Encrypted for your Windows account (DPAPI) inside your data folder |
| Projects the agent works on | A folder you choose; by default `%USERPROFILE%\Praxis` |

Uninstalling removes the program. Your data stays unless you tick **Delete app data**.

---

## For developers

The details live in [docs/TECHNICAL.md](docs/TECHNICAL.md) (running the server, the API,
connectors, security) and [praxis/runtime/README.md](praxis/runtime/README.md) (the coding
agent).

**Run the server and web console**

```bash
docker compose up -d                          # Postgres + pgvector
python -m venv .venv && .venv/Scripts/pip install -e ".[dev]"
cd frontend && npm ci && npm run build && cd ..
python -m praxis.cli init                     # database schema
uvicorn praxis.api.main:app --port 8077       # open http://127.0.0.1:8077
```

**Build the desktop app** (Windows, Python 3.11, Node 22, Rust)

```bash
cd frontend && npm run build && cd ../desktop
python build_runtime.py --venv ../.venv       # bundled Python runtime, packed as one zip
npx tauri build                               # exe and installer in src-tauri/target/release
```

**Build the editor extension**: `cd vscode && npx @vscode/vsce package`.

| Folder | What is in it |
|---|---|
| `desktop/` | The Windows app: a small Rust shell (Tauri) that starts the Praxis core and shows the console |
| `frontend/` | The console you see in the app and the browser (React) |
| `praxis/` | Everything else, in Python: agents, tools, connectors, database, security |
| `praxis/runtime/` | The coding agent, its tools, the sandbox and the browser bridge |
| `vscode/` | The editor extension |
| `docs/` | The technical guide and these screenshots |
