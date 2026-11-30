---
paths:
  - "apps/**/pages/**"
  - "emptyos/web/static/**"
  - "tests/js/**"
---

# Frontend Gotchas — browser-side surprises

Split out of `dev-gotchas.md` (2026-11-11) to keep the always-loaded rule set
under its 150k budget. Server-side web gotchas (path normalising, hot reload,
the `text/html` middleware rewrite) stay there.

- **Never hardcode `?v=` on your own `pages/` asset — it DISABLES cache-busting.** The server appends `?v=<mtime>` to every `src`/`href` pointing at `<prefix>/pages/*.{js,mjs,css}` (`_inject_asset_versions`, `emptyos/web/server.py`), but its regex is `[^"?]+` — it deliberately skips URLs that already carry a query, so a hand-written `?v=1.3.1` opts the page out and freezes it at whatever the browser cached. The failure is silent and reads as "my edit isn't taking": the file on disk is correct, the served HTML is correct, and the browser keeps running the old JS. Cost ~20 min on studio 2026-08-31, where the token had been added *in order to* fix stale caching and did the opposite. Delete the manual token; the mtime stamp is automatic and busts on every edit. (A standalone/offline bundle that must work with no server is the one legitimate exception — cymcap-modifier pins deliberately.)
- **`encodeURIComponent` encodes `/`** — use a custom encoder for Obsidian URIs
- **TTS audio** — must be copied to a servable dir + served via `/api/audio/{filename}`
- **A shared component that sets `display` silently defeats the `hidden` attribute.** The UA sheet's `[hidden]{display:none}` loses to any author `display` rule, so `.eos-badge { display:inline-block }` meant `el.hidden = true` on a badge painted a blank grey chip — the exact state the toggle existed to remove, with no error and a green test that only checked the attribute. Three CAD bundles had each added a local `.x[hidden]{display:none}`; since 2026-09-12 the shared sheet carries `.eos-badge[hidden]`. When a component's base rule sets `display`, ship the `[hidden]` override beside it, and pin visibility with `getComputedStyle(el).display`, never with the attribute.
- **A transform transition set from JS needs a style flush between its start and end values.** Setting `scaleX(1)` and then `scaleX(0)` in the next `requestAnimationFrame` can land in one style pass, so the element never moves: no error, and the end state looks right. Read `getComputedStyle(el).transform` after the start value to commit it. The width version of the same code animated without the read, so this bites exactly when converting a width bar to a transform for FRONTEND-DESIGN-LANGUAGE §5. Measured 2026-10-04 on soundcheck's answer countdown (`scaleX(0)` at 700 ms of 1 500 before the flush, `0.533` after).
- **Scrolling content under a still pointer fires `pointerover` on whatever lands beneath it.** The pointer did not move, but the browser hit-tests again after the scroll and reports the new element as hovered. So a hover-driven highlight is stolen by any scroll the page does itself, such as `scrollIntoView` when a click opens an input elsewhere. The highlight jumps to an unrelated part, with no error. Remember the coordinates of the last `pointermove`, listened for on `document` (not the hovered container, or moves outside it go unseen), and ignore a `pointerover` whose `clientX`/`clientY` equal them. Found 2026-11-07 on cable-drum's linked dimensions: clicking a dimension opened its input and lit a stat tile instead. Pinned in `tests/personal/test_cable_drum.py::test_clicking_a_dimension_opens_its_input`, and red under mutation.
