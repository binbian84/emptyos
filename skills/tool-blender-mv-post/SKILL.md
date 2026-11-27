---
name: tool-blender-mv-post
disable-model-invocation: true
visibility: public
description: Use Blender as a post layer over finished Flow/Veo footage or stills in a music video — re-render a plate unchanged (pass-through), add a light or haze layer to light already in the shot, push the camera a few percent from a per-frame depth mesh (2.5D), render screen/prop textures and real text for corner-pinned composites, and build the edit, captions and lyric layer in Blender's video sequencer (VSE). Use when creative-mv-director's edit, grade, text or sound stages (8–11) need a local, 0-credit fix or finish, or the user says "Blender light layer", "add haze to this shot", "2.5D push", "put real text on the note/screen", "fill the blank screen", "build the edit in Blender", "優先用blender解決". NOT for set blockouts that steer Flow stills (use tool-blender-scene-reference), NOT for Blender × ComfyUI hybrid shot authoring (use tool-blender-comfyui-video), NOT for engineering models (use tool-blender-cable-routing), NOT for running the MV's stages (use creative-mv-director, the MV entry point).
---

# Blender MV Post

The plate is the authority: the shot was already approved in Flow/Veo, so its
pixels stay its pixels. Blender only does one of three things over it: **adds
light**, **photographs it again** (pass-through or a small push), or **renders a
texture/text layer** that something else pins onto it. The rule came from
the user on 〈在你說完以前〉: Blender adds light and haze only — no models,
objects or people, and no moving light across a face (`05/CURRENT.md:88`,
`05/tools/blender_light/pilot_page.py:48`).

This skill serves an MV's edit, grade, text and sound. Shared settings (headless flags, colour, filtering,
frame rate, parity, Blender 5.0 traps) are in
[references/render-contract.md](references/render-contract.md) — read it first.

Paths (vault-relative, as in the mv-studio tool audit): `05/` = `70_Media/Music/new-rock-album-2026-09/05-在你說完以前/mv-flow-20260926/`,
`04/` = `…/04-光。可見/mv-flow-20260916/`, `HB/` = `10_Projects/YouTube-Music-Channel/songs/2026-01-14__换班/mv-flow-20260914/`,
`v80/` = repo `data/mv-proof-inspect/recut-v80/` (算了吧).

## When it pays

- An approved shot is flat and the fix is light, not content — rescue inside
  existing footage first, often at 0 credits.
- A held shot needs a camera breath: real moves go to Blender/VACE or 2.5D post,
  not local I2V.
- A surface needs real text, or a generated screen/prop came back blank.
- The edit, captions and lyric layer should stay one editable project (`v80/build-edit.py`).

Not when the shot itself is wrong (identity, action, continuity) — that is a
regeneration or recut, decided by the director.

## Choose the technique

| Problem | Technique | Mechanism | Worked example |
|---|---|---|---|
| Need a clean base for other layers, or proof the chain is lossless | **Pass-through** | plate as emission texture, camera does not move | `05/tools/blender_light/push.py` at `--push 0` (`push.py:9`) |
| A light already in the shot should live (breathe, glow) | **Light/haze layer on a depth mesh** | per-frame depth mesh + a point/spot light; render light only, composite outside Blender | `05/tools/blender_light/scene.py` + `composite.py` (S032 ghost light) |
| A figure should stand in a lit beam | **Haze-only beam** | spot above the head; volume pass only, occluded by the figure | S021, `05/tools/blender_light/register.py:23` |
| A flat plate needs a light sweep, no depth needed | **Lit plane** | footage as the texture of a plane under an ortho camera, narrow area light + thin volume | `04/tools/web_light_blender.py` (web shot: lighting set in v10, `04/CURRENT.md:263`; v11 changed only the ending and was delivered, `:264-270`) |
| A held shot needs a slow push | **2.5D push from depth** | frame re-photographed off its own depth mesh, camera dollies in | `05/tools/blender_light/push.py` (S041 2.5 %, S042 6 %) |
| Blank monitor, phone or record sleeve | **Glyph-free texture + corner-pin** | Blender renders the artwork; OpenCV warps it onto a tracked quad | `HB/post/blender/build_screen_textures.py` → `HB/post/composite_note_text.py` |
| Handwriting on a note or badge | **Text texture + corner-pin** | per-glyph text objects with seeded jitter, white emission on transparent film | `HB/post/blender/build_note_text.py` + `note-text-layouts.json` |
| Lyrics on a generated page | **Homography text composite** | see `tool-blender-comfyui-video/references/lyric-surface-composite.md` | 不可說 |
| Edit, captions, lyric layer, delivery render | **VSE project** | movie strips from a source manifest, text/scene strips, PCM audio | `v80/build-edit.py`, `v80/lyrics-design.py` |

The corner-pin itself is OpenCV, not Blender: `getPerspectiveTransform` +
`warpPerspective` over a per-frame quad (`HB/post/composite_note_text.py:139-147`).
Blender's job there is the texture. The compositor's modes (ink / screen /
replace), occlusion masks, blur matching and tracking are recorded in
`tool-blender-comfyui-video/references/local-fix-toolkit.md` — read it rather
than re-deriving them. That page also records the 換班 window/exterior repairs
and OpenCV 2.5D plates (`plate_motion.py`); neither used Blender.

## Light-layer rules

Each rule below is a first pass that failed before the fix
(`feedback_blender_light_layer_on_flow_plates`).

1. **Haze only where it is justified.** 05 skipped shots whose plate already had
   a strong beam (small gain) and shots where the light is going out, because a
   constant haze would fight it (`05/CURRENT.md:97`).
2. **On a figure, haze only — never a surface relight.** A light on a
   DepthAnything relief shaded the face like a plastic mask; the haze beam
   occluded by her silhouette gave the volume without touching the face
   (same memory; `05/tools/blender_light/pilot_page.py:12`).
3. **Multiply only the variation of a light that is already there.** Render at
   constant power (light is linear in power), then apply the breathing
   analytically: `lin * (1 + (s(t) - 1) * irradiance)` on linearised pixels.
   Adding the whole light doubles the pool already in the plate
   (`composite.py:5-8, 79-82`).
4. **Normalise once per shot, never per frame** — per-frame normalisation
   flickers (`composite.py:7-8`). Normalise a relight by the lit region, not a
   whole-frame percentile: p95 over a mostly black frame let her brighten 75 %
   (memory; `05/CURRENT.md:91`). See *Contradictions* below: `composite.py`
   still uses a whole-frame p95 for the breathing scale.
5. **Keep the light smooth.** Blur each light pass (σ 2 px) and average 3 frames
   — light is smooth, and it hides path-tracing noise (`composite.py:50-54`).
   Depth is per-frame min-max normalised by DepthAnything, so map it to metres
   with one fixed near/far and smooth it over 5 frames, or the light flickers
   (`prep.py:5-7, 59-67`).
6. **Haze in front of a face whitens it.** Screen the haze on in display space
   and cut it over the near figure (`--figure-haze`, 40 % kept on S033;
   `composite.py:27, 84-89`, `register.py:29`).
7. **Breathe on film time.** Drive `s(t)` from the clip's in-point in the film
   (`--t0`), so a breathing lamp does not jump across a cut (`composite.py:71-73`,
   `05/CURRENT.md:97`).
8. **"Safe" can mean invisible.** v16 layers added ~1.5–2.5 grey levels and
   the user said "I did not see any difference" (`05/CURRENT.md:98`). Check the
   change is perceptible (frame-mean change, or the composite at phone size)
   and offer a strength ladder: ×3 gave a visible halo, ×5 started to grey the
   blacks (`ab_page.py:63`). ×3 was the one approved (`05/CURRENT.md`, v17 entry).
9. **A/B in place, never side by side.** One frame per shot, buttons switch
   synced versions at the same moment (`05/tools/blender_light/ab_page.py`).

### Push rules

- Dolly **in** only: it covers background with foreground and opens no holes
  (`push.py:7-9`). Distance = push × subject distance (median of the nearest
  10 % of the grid), cosine-eased (`push.py:81, 92-94`). 3 % read as a breath,
  not a zoom (memory).
- Mesh density follows the push: 160×90 for a room, 320×180 for a figure
  (`prep.py:34`); at 6 % the 320×180 mesh stair-stepped her hair edge and 2×
  supersampling did not help — the 640×360 grid did (`05/CURRENT.md`, v17
  entry; `prep.py:30`).

## A pass, step by step (the 05 chain)

1. `depth.py <clip> --first N --count K --out motion/blender/<slot>` — extract
   frames, DepthAnything V2 vitl per frame via ComfyUI, asserting the frame
   count (`depth.py:22-25`).
2. `prep.py <dir> [--lamp-search u0,v0,u1,v1 | --anchor-head] [--fine | --grid WxH]`
   — depth grid in metres + tracked lamp (brightest blob, nearest depth, pulled
   0.2 m toward camera so the light sits in front of the mesh, `prep.py:8-10`).
3. `blender -b --factory-startup -noaudio --python-exit-code 1 -P scene.py -- <dir>` (light) or `push.py`
   (re-photograph). **Render `--push 0` or the no-effect pass first and run the
   parity check** (render contract) before any effect frame.
4. `composite.py <dir> --name <slot>-light [--t0 <film s>]` — linear-light
   composite, one PNG per source frame, then H.264 at 24 fps.
5. QA gates below, then review pages `pilot_page.py` (art gate) and
   `ab_page.py` (strength) — both self-contained, video as data URIs.
6. `register.py` — library rows inheriting the source's profile, own sha256,
   `origin.platform: blender`, `derived_from` the source asset (`register.py:57-61`).
7. Swap the slot in the EDL and rebuild the living master; the user judges the
   layer **in the master**, with the grade (`05/CURRENT.md:93-95`).

## QA gates

| Gate | Pass | Source |
|---|---|---|
| Parity | measured and recorded before any effect: PSNR and Laplacian sharpness of the no-effect render vs the source. No pass bar has been set; 05 accepted PSNR 46.8 and sharpness 89 vs 109 (an 18 % softening) — a clearly worse pair than that needs a reason | `push.py:9, 43` |
| Identity | ArcFace median Δ < 0.03 vs the source clip; also read the min (6 % push: min 0.428 → 0.412) | memory; `pilot_page.py:12`; `register.py:43-44` |
| Small faces | under ~90 px ArcFace is unreliable — check outlines by eye | `pilot_page.py:22` |
| Flicker | measure the light's frame-to-frame jitter and look at it moving; S032 was accepted at 0.045 grey levels (one shot, not a threshold) | `05/CURRENT.md:91`, `pilot_page.py:14` |
| Frame count | output frames = source frames, same fps; a replacement clip keeps every source frame so cut in-points still apply | `composite.py:1`; `HB/post/composite_note_text.py:3-5` |
| Perceptible | the change is visible at phone size; otherwise offer ×3/×5 | `05/CURRENT.md:98` |
| In context | judged in the rebuilt living master, not as an isolated clip | `05/CURRENT.md:93-95` |

ArcFace and jitter numbers are one film's measurements, not calibrated
thresholds.

## The VSE edit (算了吧)

`v80/build-edit.py` builds the edit as a `.blend` from `source-manifest.json`:
factory-empty scene, `use_sequencer` on and compositing off, Standard view,
sRGB sequencer and strip colour space; one movie strip and one timeline marker
per slot; text strips for captions; the lyric layer is a second scene (paper
labels, EEVEE, transparent film, ortho camera) added as a scene strip with
`blend_type='ALPHA_OVER'` (`build-edit.py:9-25`, `lyrics-design.py:3-9, 143-144`).
It saves the `.blend` (sequencer views, a README text block) before rendering
(`build-edit.py:44-57`).

- **Audio**: decode the MP3 master once to PCM and give Blender the WAV;
  reading the MP3 directly measured a 23 ms early offset
  (`v80/source-manifest.json`, `audio_note`).
- **Long renders crash; chunk them.** A full render died at frame 1314 with an
  access violation in `nvoglv64.dll` (`v80/render.log`). It was finished by
  salvaging the packets already written (`recover_video.py`) and rendering the
  rest in 350-frame chunks (`chunk_build.py`, `render_remaining.py`, `-t 4`),
  then splicing in ffmpeg (`assemble_branded.py`). The tool audit reads it as a
  crash workaround, not a timeout (vault `10_Projects/mv-studio/docs/tool-audit.md:192`). The
  crash's root cause was not recorded.
- **Don't splice a delivered MP4 back in.** v80 rendered only frames 428–2634 in
  Blender; the rest is v79's delivered file re-encoded — three lossy
  generations (`tool-audit.md:192, 203`). Render every range from the original
  sources.

## Don't

- **Put a blockout render in the cut or the reference pack.** Blockouts steer
  geometry only (`01-說得太急/…/CURRENT.md:84`; `tool-audit.md:422`).
- **Replace footage with a native-Blender character or cloth track.** Spark's
  native "B paper animation" track (73 scripts) was rejected on 2026-09-13 as
  "too static for the song's energy and rhythm" (`tool-audit.md:120, 532`).
  The Blender work that did ship there was two authored opening shots
  (shadow, curtain; `tool-audit.md:536`).
- **Rebuild stills one by one with Blender simulation.** Per-still Blender
  smoke took hours per round, and seed-to-seed noise exceeded most setting
  differences; the math moved to the joins between shots.
- **Relight a face from a depth relief**, normalise per frame, show a small
  change side by side, or use Cubic plate interpolation (rules above; render
  contract).
- **Keep generated text.** Clear it; real text is composited along the
  surface's perspective, and surface text does not replace subtitles.

## Contradictions in the sources

- **Light normalisation.** `composite.py`'s docstring says frame 0's 99.5th
  percentile; the code uses the 95th, because p99.5 caught the lamp cage
  (`composite.py:7-8` vs `:58`). The memory says never a whole-frame
  percentile for a relight. Shipped S032 used the whole-frame p95 for
  breathing only; for any relight, normalise over the lit region.
- **Plate interpolation.** 04's lit plane uses `Closest` (`web_light_blender.py:61`);
  the memory says Closest shimmers under motion. 04's camera is static and
  orthographic, 05's push moves (an inferred reason, not measured). Use Linear
  + filter 0.35 whenever the camera moves.
- **Pass-through.** 04's plane darkens the plate on purpose (emission 0.72
  under a lit Principled, `web_light_blender.py:62-64`) and records no parity
  frame; 05 composites outside Blender and checks parity first. Prefer 05's.

## Where the scripts live

Per song, today: `05/tools/blender_light/`, `04/tools/web_light_blender.py`,
`HB/post/blender/`, `v80/`. Each hard-codes its song's paths, shot ids and
values — copy the mechanism, not the constants.

## See also

- `tool-blender-comfyui-video` — hybrid shots, the 換班 local-fix toolkit,
  lyric-surface composites, Spark's illustrated-performance compositing.
- `tool-blender-scene-reference` — blockouts that steer Flow stills.
- Image → 3D world assembly is set-building, not post: `project_local_image_to_world_pipeline`.
