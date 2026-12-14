"""Skills: `<dir>/<name>/SKILL.md` with a small frontmatter header.

    ---
    name: release-notes
    description: Draft release notes from the git log. Use when asked for a changelog.
    version: 2
    requires: [git-history]
    ---
    Steps...  (may refer to scripts in the same folder, run through the bash tool)

Only names and descriptions sit in the system prompt (the most relevant
`max_listed`, ranked against the current request); a body is loaded when the
model calls the `skill` tool or the user types `/<name>`. Dependencies are
loaded with it, in order. Later directories override earlier ones: user,
project, extra, plugins. Disabled skills are invisible everywhere.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import frontmatter

NAME = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
_WORD = re.compile(r"[a-z0-9]+")
_STOP = {
    "the",
    "a",
    "an",
    "and",
    "or",
    "to",
    "of",
    "for",
    "in",
    "on",
    "with",
    "use",
    "when",
    "is",
    "it",
    "this",
    "that",
}


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """YAML frontmatter and body, parsed by python-frontmatter.

    Real YAML, so lists (`requires: [a, b]`), multi-line values and quoting
    work. A header that is not valid YAML (an unquoted `key: a: b` written
    by hand) falls back to plain `key: value` lines, so existing skills keep
    loading.
    """
    if not text.startswith("---"):
        return {}, text
    try:
        post = frontmatter.loads(text)
    except Exception:  # noqa: BLE001 - malformed YAML -> lenient parse below
        return _lenient_frontmatter(text)
    meta = post.metadata if isinstance(post.metadata, dict) else {}
    return dict(meta), post.content.lstrip("\n")


def render_frontmatter(meta: dict[str, Any], body: str) -> str:
    """A SKILL.md / command file with `meta` as properly quoted YAML."""
    return frontmatter.dumps(frontmatter.Post(body.strip() + "\n", **meta), sort_keys=False) + "\n"


def _lenient_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    lines = text.splitlines()
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        return {}, text
    meta: dict[str, str] = {}
    for line in lines[1:end]:
        if ":" in line and not line.lstrip().startswith("#"):
            key, _, value = line.partition(":")
            meta[key.strip()] = value.strip().strip("\"'")
    return meta, "\n".join(lines[end + 1 :]).lstrip("\n")


def parse_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    value = str(value or "").strip().strip("[]")
    return [v.strip().strip("\"'") for v in value.split(",") if v.strip()]


def words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP and len(w) > 2}


def similarity(a: str, b: str) -> float:
    wa, wb = words(a), words(b)
    return len(wa & wb) / len(wa | wb) if wa and wb else 0.0


@dataclass
class Skill:
    name: str
    description: str
    body: str
    directory: Path
    source: str = "user"
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def version(self) -> str:
        return str(self.meta.get("version", "1"))

    @property
    def requires(self) -> list[str]:
        return parse_list(self.meta.get("requires", ""))

    def render(self, args: str = "") -> str:
        head = (
            f"# Skill: {self.name} (v{self.version})\n"
            f"Skill folder (scripts and files live here): {self.directory}\n\n"
        )
        body = self.body.replace("$ARGUMENTS", args)
        return (
            head
            + body
            + (f"\n\nArguments: {args}" if args and "$ARGUMENTS" not in self.body else "")
        )


class SkillError(ValueError):
    pass


class SkillIndex:
    def __init__(self, disabled: set[str] | None = None, state_file: Path | None = None) -> None:
        self._skills: dict[str, Skill] = {}
        self._state_file = state_file
        self._disabled = set(disabled or ()) | self._load_state()

    # -- enable / disable (persisted per user) ------------------------------ #

    def _load_state(self) -> set[str]:
        if self._state_file and self._state_file.is_file():
            try:
                return set(
                    json.loads(self._state_file.read_text(encoding="utf-8")).get("disabled", [])
                )
            except (ValueError, OSError):
                return set()
        return set()

    def set_enabled(self, name: str, enabled: bool) -> None:
        if name not in self._skills:
            raise SkillError(f"unknown skill '{name}'")
        (self._disabled.discard if enabled else self._disabled.add)(name)
        if self._state_file:
            current = self._load_state()
            (current.discard if enabled else current.add)(name)
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            self._state_file.write_text(json.dumps({"disabled": sorted(current)}), encoding="utf-8")

    def is_enabled(self, name: str) -> bool:
        return name in self._skills and name not in self._disabled

    # -- loading -------------------------------------------------------------- #

    def load_dir(self, root: Path, source: str) -> int:
        count = 0
        if not root.is_dir():
            return 0
        for skill_file in sorted(root.glob("*/SKILL.md")):
            try:
                meta, body = parse_frontmatter(
                    skill_file.read_text(encoding="utf-8", errors="replace")
                )
            except OSError:
                continue
            name = str(meta.get("name") or skill_file.parent.name)
            self._skills[name] = Skill(
                name, str(meta.get("description", "")), body, skill_file.parent, source, meta
            )
            count += 1
        return count

    def get(self, name: str) -> Skill | None:
        return self._skills.get(name) if self.is_enabled(name) else None

    def names(self) -> list[str]:
        return sorted(n for n in self._skills if self.is_enabled(n))

    def all(self, *, include_disabled: bool = False) -> list[Skill]:
        names = sorted(self._skills) if include_disabled else self.names()
        return [self._skills[n] for n in names]

    def with_dependencies(self, name: str) -> list[Skill]:
        """The skill and everything it requires, dependencies first; errors on cycles/missing."""
        ordered: list[Skill] = []
        visiting: list[str] = []

        def visit(n: str) -> None:
            if any(s.name == n for s in ordered):
                return
            if n in visiting:
                raise SkillError("dependency cycle: " + " -> ".join([*visiting, n]))
            skill = self.get(n)
            if skill is None:
                raise SkillError(
                    f"skill '{visiting[-1] if visiting else n}' requires '{n}', "
                    "which is missing or disabled"
                )
            visiting.append(n)
            for dep in skill.requires:
                visit(dep)
            visiting.pop()
            ordered.append(skill)

        visit(name)
        return ordered

    def prompt_section(self, query: str = "", limit: int = 30) -> str:
        skills = self.all()
        if not skills:
            return ""
        if query and len(skills) > limit:
            skills = sorted(
                skills, key=lambda s: similarity(query, f"{s.name} {s.description}"), reverse=True
            )[:limit]
        lines = [f"- {s.name}: {s.description}" for s in skills]
        return (
            "Available skills (load one with the `skill` tool when the task matches):\n"
            + "\n".join(lines)
        )

    # -- creation ------------------------------------------------------------------ #

    def validate_new(
        self,
        name: str,
        description: str,
        body: str,
        requires: list[str],
        scripts: dict[str, str],
        *,
        threshold: float,
        updating: bool,
    ) -> None:
        if not NAME.match(name):
            raise SkillError("name must be 2-64 chars of lowercase letters, digits and '-'")
        if not 20 <= len(description.strip()) <= 500:
            raise SkillError("description must be 20-500 characters and say WHEN to use the skill")
        if not body.strip() or len(body) > 20_000:
            raise SkillError("instructions must be non-empty and under 20,000 characters")
        if name in self._skills and not updating:
            raise SkillError(
                f"a skill named '{name}' already exists (v{self._skills[name].version}); "
                "pass update=true to publish a new version"
            )
        if updating and name not in self._skills:
            raise SkillError(f"cannot update '{name}': no such skill")
        for other in self._skills.values():
            if other.name != name and similarity(description, other.description) >= threshold:
                raise SkillError(
                    f"this duplicates the existing skill '{other.name}' "
                    f"({other.description!r}); use or update that one instead"
                )
        for dep in requires:
            if dep == name or dep not in self._skills:
                raise SkillError(f"required skill '{dep}' does not exist")
        for filename, content in scripts.items():
            if (
                not re.match(r"^[A-Za-z0-9_.-]{1,64}$", filename)
                or filename in ("SKILL.md",)
                or filename.startswith(".")
            ):
                raise SkillError(f"invalid script file name {filename!r}")
            if len(content) > 100_000:
                raise SkillError(f"{filename} is too large")
            if filename.endswith(".py"):
                try:
                    compile(content, filename, "exec")
                except SyntaxError as exc:
                    raise SkillError(f"{filename} has a syntax error: {exc}") from exc
