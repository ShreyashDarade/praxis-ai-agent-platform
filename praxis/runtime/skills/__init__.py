"""Layer 2: skills (reusable procedures the model loads on demand)."""

from praxis.runtime.skills.index import (
    Skill,
    SkillError,
    SkillIndex,
    parse_frontmatter,
    render_frontmatter,
)

__all__ = ["Skill", "SkillError", "SkillIndex", "parse_frontmatter", "render_frontmatter"]
