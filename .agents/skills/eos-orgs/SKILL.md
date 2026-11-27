---
name: eos-orgs
visibility: public
description: Create, list, staff and run scenarios against Real Orgs in the company app (apps/public/standard/company/). Use when the user says "create an org", "new org", "add a company", "make a team for X", "which orgs do I have", "list my companies", "show all teams", "add <person> to <org>", "<name> joined <org>", "<name> is now <role> at <org>", "run a critique with <org>", "what would <team> think about X", "workshop this with <org>", "interview my <team>", "get a team digest on X", "ask my panel" or "run a scenario on <org>". Each action wraps the orgs API, so the vault note and the events match what the web UI produces. NOT for the vault person record itself (use life-people-manager) and NOT for dogfood use-case scenarios (use eos-new-usecase).
---

# EmptyOS Orgs

Four actions on the Real Orgs the company app holds. Open the reference for the one the user asked for and follow it. Typed as `/eos-orgs <action> [org id]` with action `create`, `list`, `add-member` or `run-scenario`; with no action word, ask which.

| The user wants | Read |
|---|---|
| create an org | [references/create.md](references/create.md) |
| list orgs, or look up an org id | [references/list.md](references/list.md) |
| add a member (human or persona) | [references/member-add.md](references/member-add.md) |
| run a critique, workshop or interview scenario | [references/run-scenario.md](references/run-scenario.md) |

Merged 2026-11-28 from `eos-orgs-create`, `eos-orgs-list`, `eos-orgs-member-add`, `eos-orgs-run-scenario` (skill upkeep cycle 1). Each reference is that skill's body; only the names of the merged skills are rewritten.
