# UI register

Every app with a real interface keeps one `UI.md` beside its code. It lists the
surfaces the app shows, what each is for, what makes it appear, how it is tested,
and what is known to be wrong with it. This page is the index and the template.

**Why it exists:** on 2026-10-12 the owner asked why the Earthing projects show
different Design interfaces and whether any document tracked the UIs. None did.
Surfaces were described in pieces across:

- requirement tables (`INTENT.md` UX-* ids);
- product-face journeys (`PRODUCT.md`);
- traceability tables (`IMPLEMENTATION.md`);
- one-off walk reports (`data/ui-walk/`).

None of these listed every surface. Some still described pages that had been retired.

**What it is not:**

- not the style guide (`docs/FRONTEND-DESIGN-LANGUAGE.md`);
- not the requirement contract (`INTENT.md` / `PRODUCT.md`, `docs/PRODUCT-LOOP.md`);
- not an app catalogue (`docs/APPS.md`).

Those say how things should look, what must be true, and which apps exist. A
`UI.md` says which screens exist today and what state each one is in.

## Rules

1. **One `UI.md` per app**, in the app directory, versioned with the code.
2. **A commit that adds, removes or reshapes a surface updates § 1 and § 3 in the
   same commit.** Its § 5 change-log line, and any `fixed <sha>` status, go in the
   next commit, because a commit cannot name its own sha.
3. **Other docs point at it and do not restate it.** A doc that lists the tabs or
   surfaces is a second copy that drifts.
4. **Every claim cites code**: a selector or function name, plus `file:line`. Every
   issue says where it was found: a code read, a walk report or a user report.
   Copy walk findings into § 3, because walk reports live in the unversioned
   `data/`.
5. **Adopt when touched.** An app gains a `UI.md` the next time its interface
   changes or is reviewed; there is no bulk pass.

## Index

| App | Register | Started |
|---|---|---|
| earthing | `apps/extension/engineering/earthing/UI.md` | 2026-10-12 |

## Template

```markdown
# UI register — <app>

<One paragraph: what this file covers; which docs own requirements and
traceability, which point here.>

## 1. Surface inventory
| # | Surface | Purpose (the user's decision) | Appears when | Main controls | Reads / writes | Tests | Walk evidence |

## 2. <How surfaces are chosen>   (only when one tab or route can show more than one surface)

## 3. Known issues
| id | Issue | Found | Status |      (status: open · fixed <sha> · won't fix <reason>)

## 4. Decision log
| Date | Decision | By | Where |

## 5. Change log
- YYYY-MM-DD <sha>: <surface changed>

## 6. Target design   (only while a redesign is agreed but not built)
```

Walk evidence comes from `/eos-ui-walk`, which writes to
`data/ui-walk/usecases/<YYYY-MM-DD-HHMM>/` (`report.html` plus screenshots).
