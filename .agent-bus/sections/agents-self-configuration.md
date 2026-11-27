

Adapt the canonical sources to your own tool's format:

- **Cursor** — `.cursorrules` at root (condensed) or `.cursor/rules/*.md` (full). Copy the architecture + development rules from `CLAUDE.md`
- **Windsurf** — `.windsurfrules` at root. Similar to Cursor
- **GitHub Copilot** — `.github/copilot-instructions.md`. Auto-loaded
- **Aider** — `CONVENTIONS.md` at root, or pass `CLAUDE.md` via `--read`
- **Other** — consult your tool's docs for project-context conventions

Generated tool-specific files are yours to manage. Add them to `.gitignore` unless the team has agreed to commit them. The canonical sources are the ones listed above.

### Claude compatibility boundary

Claude-owned files are authoritative source material, not a write target for
ChatGPT Desktop or Codex. During compatibility or parity work:

- Treat `CLAUDE.md`, `.claude/**`, and `~/.claude/**` as read-only.
- Put project-skill adaptations in `.agents/skills/` and user-global adaptations
  in `~/.codex/skills/`.
- Read the relevant `.claude/rules/*.md` directly rather than creating a second
  rules tree that can drift.
- When a Claude procedure names a Claude-only tool, preserve its outcome and
  safety boundary using the closest available Codex tool; never rewrite the
  Claude source to make it portable.
- Verify project-skill parity with `python scripts/check_skill_script_sync.py`.
  A difference is a prompt to update the ChatGPT/Codex side deliberately, not
  permission to overwrite the Claude side.
