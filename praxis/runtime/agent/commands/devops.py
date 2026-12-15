# ruff: noqa: E501  (the embedded GitHub workflow keeps its natural line lengths)
"""GitHub, Slack and plugin-author commands, done the Praxis way (local, your own keys).

/install-github-app  write a GitHub Actions workflow that runs Praxis on @praxis comments
/autofix-pr [n]      gather a PR's failing checks and review comments, then fix them
/pr-status [n]       checks and review state of a PR (gh CLI)
/install-slack-app   a Slack app manifest for the Praxis platform's Slack connector
/plugin-validate     check a plugin folder; /plugin-details shows its parts and token cost
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from praxis.runtime.agent.commands.router import CommandResult, command
from praxis.runtime.kernel.shell import run_command
from praxis.runtime.kernel.types import estimate_tokens

WORKFLOW = """name: praxis
on:
  issue_comment:
    types: [created]
  pull_request_review_comment:
    types: [created]
permissions:
  contents: write
  pull-requests: write
  issues: write
jobs:
  praxis:
    if: contains(github.event.comment.body, '@praxis')
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: actions/setup-python@v5
        with:
          python-version: "3.11"
      - run: pip install praxis-platform
      - name: Run Praxis on the comment
        env:
          OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
          COMMENT: ${{ github.event.comment.body }}
        run: |
          praxis code -p "$COMMENT" --mode accept_edits --output-format json > praxis.json
          python -c "import json;print(json.load(open('praxis.json'))['result'])" > reply.md
      - name: Push changes to a branch and reply
        env:
          GH_TOKEN: ${{ github.token }}
        run: |
          if [ -n "$(git status --porcelain)" ]; then
            branch="praxis/${{ github.run_id }}"
            git config user.name "praxis-bot"; git config user.email "praxis-bot@users.noreply.github.com"
            git checkout -b "$branch"; git add -A; git commit -m "Praxis: ${{ github.event.comment.id }}"
            git push origin "$branch"
            echo "" >> reply.md; echo "Changes pushed to \\`$branch\\`." >> reply.md
          fi
          gh issue comment ${{ github.event.issue.number || github.event.pull_request.number }} --body-file reply.md
"""


def _gh() -> str | None:
    return shutil.which("gh")


@command("install-github-app", "add a GitHub Actions workflow that answers @praxis comments")
async def install_github_app(agent, args):
    s = agent.session
    path = s.cwd / ".github" / "workflows" / "praxis.yml"
    if path.exists() and "--force" not in args:
        return CommandResult(f"{path} already exists (use --force to overwrite)")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(WORKFLOW, encoding="utf-8")
    return CommandResult(
        f"wrote {path}\nNext: add the repository secret OPENAI_API_KEY (Settings > Secrets > "
        "Actions), commit the workflow, then comment '@praxis <request>' on an issue or PR."
    )


@command("pr-status", "a pull request's checks and review state: /pr-status [number]")
async def pr_status(agent, args):
    if _gh() is None:
        return CommandResult("needs the GitHub CLI (gh) logged in")
    s = agent.session
    num = args.strip()
    view = await run_command(
        f"gh pr view {num} --json number,title,state,reviewDecision,mergeable,url",
        cwd=s.cwd,
        timeout=60,
    )
    if view.exit_code != 0:
        return CommandResult(view.output.strip() or "no pull request for this branch")
    checks = await run_command(f"gh pr checks {num}", cwd=s.cwd, timeout=60)
    info = json.loads(view.output)
    return CommandResult(
        f"#{info['number']} {info['title']} [{info['state']}] review: "
        f"{info.get('reviewDecision') or 'none'}, mergeable: {info.get('mergeable')}\n"
        f"{info['url']}\n\n{checks.output.strip()}"
    )


@command("autofix-pr", "fix a PR's failing checks and review comments: /autofix-pr [number]")
async def autofix_pr(agent, args):
    if _gh() is None:
        return CommandResult("needs the GitHub CLI (gh) logged in")
    s = agent.session
    num = args.strip()
    checks = await run_command(f"gh pr checks {num}", cwd=s.cwd, timeout=60)
    comments = await run_command(
        f"gh pr view {num} --json reviews,comments --jq "
        "'[.reviews[].body, .comments[].body] | map(select(length>0)) | .[]'",
        cwd=s.cwd,
        timeout=60,
    )
    failed_log = await run_command(
        "gh run list --limit 1 --json databaseId --jq '.[0].databaseId' | "
        "xargs -I{} gh run view {} --log-failed",
        cwd=s.cwd,
        timeout=120,
        max_chars=15_000,
    )
    prompt = (
        f"Fix pull request {num or '(this branch)'}.\n\nCheck status:\n{checks.output[:4000]}\n\n"
        f"Failing job log (tail):\n{failed_log.output[-8000:]}\n\n"
        f"Review comments:\n{comments.output[:6000]}\n\n"
        "Reproduce each failure locally, fix the cause (not the test), run the checks again, and "
        "address every review comment. Summarise what you changed."
    )
    return CommandResult(prompt=prompt)


@command("install-slack-app", "a Slack app manifest for the Praxis Slack connector")
async def install_slack_app(agent, args):
    manifest = {
        "display_information": {"name": "Praxis", "description": "Praxis agent platform"},
        "features": {"bot_user": {"display_name": "praxis", "always_online": True}},
        "oauth_config": {
            "scopes": {
                "bot": [
                    "chat:write",
                    "channels:history",
                    "groups:history",
                    "im:history",
                    "app_mentions:read",
                    "files:read",
                    "users:read",
                ]
            }
        },
        "settings": {
            "event_subscriptions": {"bot_events": ["app_mention", "message.im"]},
            "socket_mode_enabled": True,
        },
    }
    return CommandResult(
        "Create the app at https://api.slack.com/apps > Create New App > From a manifest, "
        "paste this, install it, then set PRAXIS_SLACK_BOT_TOKEN on the Praxis platform:\n\n"
        + json.dumps(manifest, indent=2)
    )


def _plugin_parts(folder: Path) -> dict[str, object]:
    from praxis.runtime.plugins.manager import read_manifest

    manifest = read_manifest(folder / "plugin.toml")
    parts: dict[str, object] = {"name": manifest.name, "version": manifest.version}
    tokens = estimate_tokens(manifest.description)
    for kind, sub in (("commands", manifest.commands), ("skills", manifest.skills)):
        files = sorted((folder / sub).rglob("*.md")) if sub and (folder / sub).is_dir() else []
        parts[kind] = [f.stem for f in files]
        # Commands and skills put their name and description in the context, not the body.
        tokens += sum(estimate_tokens(f.read_text(encoding="utf-8")[:300]) for f in files)
    parts["tools"] = [t.get("name") for t in manifest.tools]
    tokens += sum(estimate_tokens(json.dumps(t)) for t in manifest.tools)
    parts["hooks"] = {e: len(v) for e, v in manifest.hooks.items()}
    parts["permissions"] = [str(p) for p in manifest.permissions]
    parts["projected_context_tokens"] = tokens
    return parts


@command("plugin-validate", "check a plugin folder: /plugin-validate <path>")
async def plugin_validate(agent, args):
    folder = Path(args.strip() or ".").expanduser()
    folder = folder if folder.is_absolute() else agent.session.cwd / folder
    if not (folder / "plugin.toml").is_file():
        return CommandResult(f"no plugin.toml in {folder}")
    try:
        parts = _plugin_parts(folder)
    except Exception as exc:  # noqa: BLE001 - PluginError or a schema error
        return CommandResult(f"invalid: {exc}")
    problems = []
    if not parts["name"]:
        problems.append("manifest has no name")
    for kind in ("commands", "skills"):
        for name in parts[kind]:  # type: ignore[union-attr]
            if not name.replace("-", "").replace("_", "").isalnum():
                problems.append(f"{kind[:-1]} '{name}' has an unusual name")
    return CommandResult("valid" if not problems else "problems:\n- " + "\n- ".join(problems))


@command(
    "plugin-details", "a plugin's parts and projected context cost: /plugin-details <name|path>"
)
async def plugin_details(agent, args):
    key = args.strip()
    folder = None
    for plugin in agent.session.plugins.installed():
        if plugin.name == key:
            folder = plugin.path
    if folder is None:
        candidate = Path(key).expanduser()
        folder = candidate if candidate.is_absolute() else agent.session.cwd / candidate
    if not (folder / "plugin.toml").is_file():
        return CommandResult(f"no plugin '{key}'")
    try:
        return CommandResult(json.dumps(_plugin_parts(folder), indent=2))
    except Exception as exc:  # noqa: BLE001
        return CommandResult(f"invalid: {exc}")


@command("plugin-eval", "run a plugin's eval cases (evals/*.json): /plugin-eval <path>")
async def plugin_eval(agent, args):
    """Each case: {"prompt": "...", "expect": ["text that must appear"], "forbid": [...]}."""
    folder = Path(args.strip() or ".").expanduser()
    folder = folder if folder.is_absolute() else agent.session.cwd / folder
    cases = sorted((folder / "evals").glob("*.json"))
    if not cases:
        return CommandResult(f"no evals/*.json in {folder}")
    rows, passed = [], 0
    for path in cases:
        case = json.loads(path.read_text(encoding="utf-8"))
        result = await agent._spawn_subagent(
            f"eval {path.stem}",
            case["prompt"],  # noqa: SLF001
            read_only=True,
        )
        report = (result.get("report") or "").lower()
        missing = [e for e in case.get("expect", []) if e.lower() not in report]
        bad = [f for f in case.get("forbid", []) if f.lower() in report]
        ok = not missing and not bad
        passed += ok
        rows.append(
            f"{'PASS' if ok else 'FAIL'} {path.stem}"
            + (f" missing={missing}" if missing else "")
            + (f" forbidden={bad}" if bad else "")
        )
    return CommandResult("\n".join(rows) + f"\n{passed}/{len(cases)} passed")
