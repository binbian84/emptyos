---
name: tool-blender-floor-plan
visibility: public
description: Build an editable Blender scene and walkthrough. Use when asked to "turn this floor plan into 3D", "walk through this sketch", or "render an assembly from this layout".
---

# Blender Floor Plan

Use this when a measured sketch, floor plan, or written room dimensions need a 3D blockout or walkthrough. Read the source into a metric plan and keep that JSON with the Blender file so later geometry edits can be reproduced.

Skip if you need a multi-storey model, a code compliance assessment, or construction drawings.

1. Trace the plan using its printed dimensions first or a scale bar on the same image. Check an independent dimension when available. Use one origin, with X right and Y up. Convert pixel distances to metres and flip image Y while tracing. Check doors and windows against the original one at a time. Record the source of the scale and any inferred heights, thicknesses, or obscured openings alongside the JSON. When scale is missing, get a known span or label the dimensions as estimates before building.
2. Save the layout as `plan.json` using the [two-room example](assets/two-rooms.json). `rooms` contains named, simple floor polygons. `walls` contains named centreline segments with thickness, using the same `wall_height` and floor elevation throughout. Optional openings are `[distance from start, width, sill height, head height]` in metres. Use a sill height of zero for a doorway. At wall junctions, extend one segment through the junction and end the other at its face. Measure opening offsets from the resulting segment start. Optional furniture uses a floor position in `center`, `[width, depth, height]` in `size`, and a counterclockwise `angle` in degrees. The starter creates one level with open window apertures and block furniture.
3. For a walkthrough, supply two or more `walkthrough` waypoints with `time` in seconds, starting at zero, and `position` and `look_at` as `[x, y, z]` in metres. Use eye heights around 1.6 m and put points on both sides of doorways when the route turns. Each pair is joined in a straight line. For stills or assembly alone, omit `walkthrough`.
4. Run from the EmptyOS checkout with Blender on PATH. Choose a new output path for each revision.

   ```text
   blender --background -noaudio --factory-startup --python-exit-code 1 --python skills/tool-blender-floor-plan/scripts/build_scene.py -- plan.json --out floor-plan-preview
   ```

   To try it with the included plan, pass `skills/tool-blender-floor-plan/assets/two-rooms.json` as the input. The output includes the traced `plan.json`, editable `floor-plan.blend`, a standalone `review.html`, and the full-size stills `plan.png`, `overview.png`, and `walk-*.png` at authored waypoints.

5. Compare `plan.png` side by side with the source, aligned to the same origin and dimensions. Check wall junctions, opening widths, and furniture clearance in the overview and waypoint stills. Correct the JSON and rerun as needed. For longer moves, scrub the saved camera in Blender between waypoints before committing to the render.
6. Run the builder with `--film` in a fresh output directory to render the 24 fps MP4. For an edited `.blend`, set its Blender output to FFmpeg Video with an MPEG-4 container and H.264 codec, then use **Render Animation**. `--size 1280 720 --samples 32` raises the render settings for a final pass. The default settings prioritize quick CPU previews.

## Rendering styles

The [Seaside Plaza template](assets/seaside-plaza.json) is an outdoor alternative. Its single rectangular extent has an origin at `[0, 0]` and an empty wall list. Edit the matching left-to-right `plaza.shore` and `plaza.paving_edge` sections, the `walk_width`, and the tree pits, gardens and benches in metres. The included four-second route follows the promenade. In Scene Builder, **Use Seaside Plaza template** creates an editable copy under the chosen living master's `scene-templates` folder. Using it again opens that copy.

Use `--style manly-coastal` to apply [Manly Coastal](references/manly-coastal.md). It adds pale oak, limewash, linen seating, warm daylight, and fitted details. The preset includes the first interior frame in the review when the plan has a camera route. `--style blockout` is the default.

Use `--style colored-linework` for Colored Linework. It keeps Manly Coastal's fitted scene and cameras and renders them with warm sand and slate washes, light ink, and soft contact shadows. The paper grain stays on the drawing during camera moves. The editable `.blend`, review stills, and optional film default to 1280 × 720. Use `--size` to choose another resolution.

## Hand off the outputs

- **Scene building.** Open `floor-plan.blend` or append its whole Scene to retain the materials, lights, camera cuts, and styled details. For geometry alone, append the `Floors`, `Walls`, and `Furniture` collections for a room plan or the `Seafront plaza` collection for Seaside Plaza. View frame 48 for the assembled geometry. For a 3D Studio still, send `{"file": "<absolute .blend path on the daemon host>", "frame": 48}` to `POST /3d-studio/api/render-file`. Use frame 49 for the first interior or waterfront view when a walkthrough exists. For shots that need consistent angles, continue with [Blender Scene Reference](../tool-blender-scene-reference/SKILL.md) from this set.
- **Artifact delivery.** Open or share `review.html` as a single file. It embeds the plan and overview and opens offline. A programmatic `CreateArtifact` caller can read this file as UTF-8 and pass its contents directly as the `html` argument with shape `schematic`. Deliver `plan.json`, the `.blend`, and the MP4 alongside the review when the recipient needs editable geometry or motion.
- **Video editing.** The rendered clip has 48 frames of assembly. When a route is authored, the walkthrough starts at Blender frame 49, which is frame 48 for editors that count from zero. Use the whole clip for a build reveal or use the interior segment or a matching `walk-*.png` for an establishing shot.


The metric plan and still review are adapted from the original Blueprint workflow. The EmptyOS builder uses an original demo and a reusable geometry script. [Measured apartment plan](https://github.com/Nyxera0x/blueprint/blob/main/houses/apartment/plan.json) · [Upstream Blender builder](https://github.com/Nyxera0x/blueprint/blob/main/houses/apartment/build.py) · [Upstream film script](https://github.com/Nyxera0x/blueprint/blob/main/houses/apartment/film.py)
