"""Skill tool — Claude-Code-compatible skill invocation.

Skills are markdown playbooks the agent can pull in on demand. The system
prompt lists every available skill (name + description — progressive
disclosure); this tool fetches the full SKILL.md when the model decides a
task matches a skill.

Two ops:
    - list  → catalog (name + description, usually redundant with the prompt)
    - load  → full SKILL.md body for a given skill name

Read-only, auto-permission.
"""

from __future__ import annotations

import importlib

from emptyos.sdk.agent_tools.base import Tool, ToolResult

SKILL_PLAYBOOK_MARKER = "--- BEGIN SKILL ---"


def format_skill_playbook(name: str, body: str) -> str:
    """Frame a preloaded skill consistently across the agent and its benchmark."""
    return (
        f"AUTO-SKILL — the user's request matches the `{name}` skill. Follow this "
        "playbook for the task (it overrides your general approach). If, after reading it, "
        "the skill clearly doesn't fit the actual request, say so briefly and proceed normally.\n"
        f"{SKILL_PLAYBOOK_MARKER}\n" + body + "\n--- END SKILL ---"
    )


class SkillTool(Tool):
    name = "Skill"
    description = (
        "Load a Claude Code skill's full instructions. Skills are markdown "
        "playbooks (SKILL.md files) for recurring tasks. The system prompt "
        "lists every available skill with a short description; when a user "
        "request matches one, call this tool with op='load' and the skill "
        "name to read the full playbook, then follow it. "
        "Use op='list' only when the skill list isn't already in context."
    )
    permission = "auto"
    readonly = True  # plan-mode safe — just reads SKILL.md files
    input_schema = {
        "type": "object",
        "properties": {
            "op": {
                "type": "string",
                "enum": ["list", "load"],
                "description": "'list' returns the catalog; 'load' fetches a specific SKILL.md.",
            },
            "name": {
                "type": "string",
                "description": "Skill name (required for op='load').",
            },
        },
        "required": ["op"],
    }

    def __init__(self, *, catalog: dict | None = None):
        self.catalog = catalog

    def _discover(self, app):
        # Resolve the agent app's skills module by its real package. The app
        # loader registers apps under `eos_apps.<id>`, not `apps.<id>`, so a
        # static `from apps.agent.skills import …` breaks at import time
        # (it took the whole agent app down with it). Derive from the live
        # app instance so this stays correct regardless of the loader's
        # namespace convention.
        pkg = type(app).__module__.rsplit(".", 1)[0]
        discover_skills = importlib.import_module(f"{pkg}.skills").discover_skills
        return discover_skills(app.repo_root)

    async def run(self, app, **kwargs) -> ToolResult:
        op = (kwargs.get("op") or "").strip().lower()
        if op not in ("list", "load"):
            return ToolResult(ok=False, content="error: op must be 'list' or 'load'")

        try:
            catalog = self._discover(app) if self.catalog is None else self.catalog
        except Exception as e:
            return ToolResult(ok=False, content=f"error: skills module unavailable — {e}")

        if op == "list":
            if not catalog:
                return ToolResult(ok=True, content="(no skills installed)", display={"count": 0})
            lines = [
                f"- {s.name}  [{s.source}]  — {s.description}"
                for s in sorted(catalog.values(), key=lambda s: s.name)
            ]
            return ToolResult(
                ok=True,
                content=f"{len(catalog)} skill(s):\n" + "\n".join(lines),
                display={"count": len(catalog)},
            )

        # op == "load"
        name = (kwargs.get("name") or "").strip()
        if not name:
            return ToolResult(ok=False, content="error: `name` is required for op='load'")
        skill = catalog.get(name)
        if not skill:
            available = ", ".join(sorted(catalog.keys())[:30])
            return ToolResult(
                ok=False,
                content=f"error: skill {name!r} not found. Available: {available}",
            )
        try:
            text = skill.path.read_text(encoding="utf-8")
        except Exception as e:
            return ToolResult(ok=False, content=f"error reading skill: {e}")
        return ToolResult(
            ok=True,
            content=text,
            display={"name": skill.name, "source": skill.source, "path": str(skill.path)},
        )
