---
name: eos-article-diagrams
visibility: public
description: Author conceptual diagrams for Published-site articles to the house standard — SVG in the GitHub-dark style (hand-written, or generated via viz against the house-style pattern and then corrected), rasterized to a shipped 2x PNG, referenced with takeaway-bearing alt text. Use when the user says "add diagrams/graphs to this article", "diagram this post", "make a figure for X", or when drafting a post whose argument walks a structure (stack, loop, classification, before/after). NOT for data charts from real datasets (use the dataviz skill directly), app-UI screenshots (eos-screenshot), or generated cover art (publish app generate-cover).
---

# EmptyOS Article Diagrams

Diagram *authoring* is judgment work — what to diagram, what to say, how to lay
it out — so it lives here in conversation mode, not in an app `think()` call
(intricate SVG needs a strong model; see `.claude/rules/model-ability.md`).
The *mechanical* half is deterministic and lives in the tooling: SVG → 2× PNG
via `emptyos/sdk/svg_raster.py`, exposed as `scripts/rasterize_svg.py`, the
publish endpoints (`GET /publish/api/diagrams`,
`POST /publish/api/diagrams/rasterize`), and a self-healing hook that
re-rasterizes stale pairs on every site build.

Canonical standard: **vault `CLAUDE.md` § "Article diagram standard"**.
Reference implementations: `{vault}/30_Resources/Published/images/harness-*.svg`
and `ai-access-*.svg`.
Few-shot pattern for the generate route: KB note `viz-article-diagram-house-style`.

## Procedure

### 1. Choose what earns a diagram

A structure the prose *walks through* earns one: a stack, a loop, a
classification, a convergence, a before/after. A list of examples does not.
2–4 per article, not one per section. Each diagram must make a single
argument the reader could quote — if you can't write that argument as one
sentence, it's not a diagram yet.

### 2. Author the SVG (the source of truth)

Land it at `{vault}/30_Resources/Published/images/` as
`<post-shortname>-<concept>.svg` (kebab-case; one shared prefix per article so
its diagrams sort together). Two ways there — the judgment in step 1 is the
same either way, and step 4 (eyeball it) is mandatory in both.

**a. Generate a first draft, then correct it.** Requires
`[apps.viz] feature.figure-export.enabled`. Generate against the house-style
pattern, which carries the palette, the type scale, and the construction rule
as few-shot:

```bash
# shape: svg-diagram (a structure) or schematic (an elevation / one-line)
POST /viz/api/generate  {"prompt": "<the one-sentence argument + the elements>",
                         "shape": "svg-diagram",
                         "examples": ["viz-article-diagram-house-style"]}
POST /viz/api/figure    {"id": "<artifact id>", "target": "publish:<post>/<concept>"}
```

`/api/figure` writes the `.svg` into `images/` under the house name and hands
back the ready body line; it refuses any shape that isn't SVG-at-rest. Then
**correct the result by hand** — the model gets the palette and the geometry
right and is unreliable about label collisions, arrow routing, and whether the
diagram makes the argument. Treat its output as a first draft, not a deliverable.

**b. Write it by hand.** Always available, and still the right call for a
diagram whose layout is the whole idea.

Whichever route, the construction rule is not optional: **style with
presentation attributes (`fill="#e6edf3"`), never a CSS class plus a `<style>`
block, and paint the canvas with a full-bleed `<rect>` as the first child.** An
SVG that depends on a stylesheet is a diagram *plus its page*: standalone, every
shape falls back to black — paths lose `fill:none` and flood solid — and nothing
errors, so it looks like a rendering bug rather than a missing stylesheet. The
reference set is already built this way.

House tokens (GitHub-dark):

| Element | Value |
|---|---|
| Canvas | `#0d1117`, `viewBox` width 860, height to fit |
| Cards | `#161b22` (alt `#1b2030`), `rx="10-12"`, stroke-width 1.7–2 |
| Hairlines/dividers | `#30363d` |
| Text | `#e6edf3` primary, `#8b949e` muted |
| Font | `Inter, Segoe UI, system-ui, sans-serif`; monospace for code strings |
| Type scale | title 22/700 · subtitle 13 muted · box titles 14.5–16/700 · sublabels 11.5 muted · footer caption 12 muted |

Color by job, fixed categorical order (strokes + heading text, never fills):
blue `#58a6ff` → teal `#39d3bb` → purple `#b39dff` → orange `#f0883e`.
Status: teal = good/auto, orange = warning/gated, red `#f85149` = danger/never
(reserved — never a fourth series color). Identity is never color-alone:
every colored element carries a text label. This palette already passes CVD
separation and ≥3:1 contrast on `#0d1117`; if you add a NEW hue, validate it
first with the dataviz skill's own `<dataviz-skill>/scripts/validate_palette.js --mode dark`
(load the dataviz skill for the procedure).

Layout habits from the reference set: title + one-line muted subtitle at top
center; a muted footer caption carrying the takeaway; arrows via `<marker>`
defs; `&` escaped as `&amp;`.

**Complexity budget** (taken from `cathrynlavery/diagram-design`, 2026-10-12).
The best edit is usually a deletion: a diagram is done when nothing more can
be removed, not when everything has been added.

| Limit | Budget |
|---|---|
| Nodes: every labelled shape that stands for a distinct idea (boxes, outcome markers) | ≤ 9. Above that it is probably two diagrams. |
| Arrows | ≤ 12 |
| Connectors between off-axis nodes | Right-angle elbows only. No diagonal slants. |

- Two nodes that always travel together are one node.
- A line whose relationship the layout already shows carries no information.
  Remove it.

This is a budget for structure diagrams, not a gate. A matrix or a
provider-mix grid is a table drawn in SVG, and node counts don't apply to it.
Measured on the published set on 2026-10-12, two diagrams are over it:
`capability-seam.svg` (11 boxes: two columns of 5 plus a spine) and
`harness-trace.svg` (8 boxes plus 3 pass/fail markers). Read them as
candidates for a split, not as precedent.

### 3. Rasterize to the shipped 2× PNG

```bash
python scripts/rasterize_svg.py "{vault}/30_Resources/Published/images/<name>.svg"
# or sweep everything stale under the images dir:
python scripts/rasterize_svg.py --stale "{vault}/30_Resources/Published/images"
```

(Equivalent when the daemon is up: `POST /publish/api/diagrams/rasterize`
`{"site_id": "default"}`. Builds also self-heal stale pairs automatically, so
a hand-edited SVG can't ship with an outdated PNG.)

### 4. Render and eyeball

Read the PNG back (the Read tool renders it) and check for label collisions,
dead space, overflow, and anything over the complexity budget. Ask whether
any node, line or label can go. Trim the SVG and re-rasterize; don't ship the
first render unseen.

### 5. Reference the PNG in the post

```markdown
![<the diagram's full takeaway, written as prose>|637](<name>.png)
```

- Reference the **PNG** by bare filename (the builder resolves it
  recursively); `|637` is the display width.
- The alt text is the text fallback for RSS and screen readers — write what
  the diagram *says*, not what it looks like. It replaces any parallel ASCII
  version in the body: delete the ASCII block the diagram supersedes.

### 6. Verify

`GET /publish/api/diagrams?site_id=default` → the new pair listed, not stale.
If the post is `publish: true`, rebuild (`POST /publish/api/build`) and check
the built page; drafts need no build.

## Rules

- **SVG never ships as the reference** — share surfaces (LinkedIn, email)
  don't embed it. The SVG stays beside the PNG as the editable source; edit
  the SVG, never the PNG.
- **Never `sed` on vault `.md`** — use the Edit tool or Python (vault
  CLAUDE.md; encoding-corruption history).
- Real-data charts (benchmarks, time series) are the dataviz skill's domain —
  follow its full procedure and validator, then ship through the same
  SVG→PNG pairing here.

## Cross-references

- `eos-communication-define-your-reader` — run it first when the article has
  a dual/mixed audience. Step 1's "single argument the reader could quote"
  is only findable once the reader is defined; without that, a diagram tends
  to make the argument the *writer* already understands, not the one the
  actual reader needs.
