# Render contract — Blender over MV footage

Settings every post pass shares. Paths as in `../SKILL.md`; *verified 5.0.1*
= checked on Blender 5.0.1 when this was written; the rest cites its source.

## Headless invocation

```text
blender --background -noaudio --factory-startup --python-exit-code 1 \
        --python <script.py> -- <args>
```

| Flag | Why | Source |
|---|---|---|
| `--background` | no UI | all scripts |
| `-noaudio` | a headless render has no audio device; Blender otherwise probes for one | `plugins/blender/plugin.py:252-253` |
| `--python-exit-code 1` | without it a script that fails to parse or raises still exits 0 | `plugin.py:193-195`; *verified 5.0.1* |
| `--factory-startup` | user prefs and add-ons ignored → the same defaults on every machine. (Before 2026-10-10 it was also what kept the EmptyOS bridge add-on from opening :8400 in a headless run; the add-on now skips its server whenever `bpy.app.background`.) | `plugin.py:255-259`; `plugins/blender/addon/eos_bridge.py` `register()`; vault `10_Projects/mv-studio/docs/tool-audit.md:233` |
| args after `--` | read with `sys.argv[sys.argv.index("--") + 1:]` | `05/tools/blender_light/push.py:16` |

From EmptyOS code: `run_script_file(path, args, factory_startup=True)`
(`plugin.py:229-263`) returns `(rc, stdout, stderr)` and kills Blender on
timeout. Without the flag the bridge loads (`v80/chunk-*.log`: `[EmptyOS Bridge] Stopped`).

## GPU device under `--factory-startup`

Factory startup also resets the saved Cycles device, so a script that only sets
`scene.cycles.device = "GPU"` renders on the CPU (`plugin.py:257-259`;
*verified 5.0.1*). Select the device in the script:

```python
prefs = bpy.context.preferences.addons["cycles"].preferences
for dev_type in ("OPTIX", "CUDA"):
    try:
        prefs.compute_device_type = dev_type; prefs.get_devices()
        if any(d.type == dev_type for d in prefs.devices):
            for d in prefs.devices:
                d.use = d.type == dev_type
            scene.cycles.device = "GPU"; break
    except TypeError:
        continue
```

(`05/tools/blender_light/scene.py:28-37`.) OptiX renders headless on this box
(`project_3d_character_animation_pipeline`); small texture jobs may pin `"CPU"`
(`HB/post/blender/build_note_text.py:28`).

## Colour management

| Job | View transform / look | Source |
|---|---|---|
| Plate pass-through, push, light passes, textures, VSE | `Standard`, look `None`, exposure 0 | `push.py:46`, `scene.py:42`, `build_screen_textures.py:47`, `build-edit.py:12-13` |
| A new picture (blockout for Flow) | `AgX`, exposure a little under neutral | `tool-blender-scene-reference` |
| A depth/control pass | `Raw` (falls back to `Standard`) — a filmic/AgX curve bends the depth ramp | `scripts/blockout_depth_probe.py:310-317` |

- Plates load as `sRGB` (`push.py:87`); so do VSE strips and the sequencer (`build-edit.py:14, 22`).
- Depth, masks, normals: non-colour data (`tool-blender-comfyui-video` step 6).
- Material colours are linear: convert sRGB hex first (`build_screen_textures.py:17-21`).
- Compositing outside Blender: linearise before any multiply (`composite.py:62-68, 79-83`).

## Plate texture and pixel filter

For a re-photographed plate (`push.py:42-47, 75-78`): emission shader only,
`max_bounces = 0`, no denoise, 16 samples; image texture `extension = "EXTEND"`,
`interpolation = "Linear"`; `cycles.filter_width = 0.35`. Cycles `Cubic` is a smoothing B-spline (Laplacian 109 → 41); Linear + 0.35 gave
PSNR 46.8 and sharpness 89 against the source's 109 at zero push (`push.py:43, 76`).
`Closest` is sharper but shimmers under motion
(`feedback_blender_light_layer_on_flow_plates`). Span the mesh edge to edge
(`linspace(0, 1)`), not on pixel centres, or a half-cell border appears
(`push.py:54-56`).

## Parity check — before any effect

Render at least one frame with the effect at zero (`--push 0`, no light) and
compare it with the source: PSNR and Laplacian sharpness (`push.py:9`). Record
both; 05's accepted values are above. No general threshold has been set.

## Frame rate and frame I/O

- 24 fps, whole frames: `fps = 24`, `fps_base = 1` (`build-edit.py:9`, `web_light_blender.py:32`).
- Render a PNG (or EXR) sequence, then encode with
  `ffmpeg -framerate 24 -i o%04d.png …` (`composite.py:94`). Light passes are
  32-bit EXR (`scene.py:43`); plate renders 8-bit PNG (`push.py:47`); text and
  ink films 16-bit RGBA on transparent film (`build_note_text.py:29-35`).
- **A frame sequence never outlives its encode.** Once the final picture is
  encoded, delete its frames, but only after checking that the video holds
  every one (same count and size, every frame ≥ 35 dB PSNR against its source),
  and never frames with alpha, more than 8 bits or a palette, which an MP4
  drops. This covers frames the current run rendered. Frames already on disk
  from earlier work are the user's to approve, item by item. Kept frames from
  finished shots filled 33 GB of one MV workspace (2026-11-24 storage
  audit).
- **Extracting frames:** pass `-fps_mode passthrough` (05 uses the older
  `-vsync 0`, `depth.py:22-23`). Without it, the image2 muxer writes 25 fps — a
  48-frame trim gave 49 PNGs (*verified*).
- Assert counts: extracted = requested (`depth.py:25`); output = source.
- Audio for the VSE: PCM decoded once from the master, never the MP3
  (`v80/source-manifest.json` `audio_note`, 23 ms early offset).

## Video output from Blender 5.0

`image_settings.file_format = "FFMPEG"` on its own raises *enum not found*
(*verified 5.0.1*). Set `image_settings.media_type = "VIDEO"` first; 算了吧
then sets `file_format = "FFMPEG"`, MPEG4/H264, AAC 48 kHz, and switches back
with `media_type = "IMAGE"` for a PNG still (`build-edit.py:52-54, 79`).

## Blender 5.0 API traps

| Trap | Use instead | Source |
|---|---|---|
| `scene.node_tree` (compositor) is gone | `scene.compositing_node_group`, or avoid the compositor: `view_layer.material_override` + emission | `blockout_depth_probe.py:17-21` |
| `Action.fcurves` is gone (slotted actions) | walk `action.layers → strips → channelbags → fcurves` | `blockout_depth_probe.py:110-123`; `project_3d_character_animation_pipeline` |
| Mesh edited per frame renders stale on GPU | `mesh.update()`, `mesh.update_gpu_tag()`, `obj.update_tag(refresh={"DATA"})` | `push.py:86`, `scene.py:106`; `tool-blender-comfyui-video` SKILL |
| Video `file_format` | `media_type` first (above) | `build-edit.py:52` |
| EEVEE identifier | 5.0 scripts set `BLENDER_EEVEE`; 04 tries `BLENDER_EEVEE_NEXT` first | `blockout_depth_probe.py:300`, `web_light_blender.py:25-30` |
| VSE collection | `sequence_editor.strips.new_movie / new_sound / new_effect / new_scene` | `build-edit.py:20, 26, 31`; `lyrics-design.py:143` |

`material.use_nodes = True` still works in 5.0 for emission materials
(`tool-blender-comfyui-video/references/local-fix-toolkit.md`).

## Determinism and long renders

- Light passes: fixed seed, `use_animated_seed = False` (`scene.py:38`).
  Start empty: delete factory objects (`scene.py:24-25`) or
  `read_factory_settings(use_empty=True)` (`build-edit.py:6`).
- A long VSE render crashed mid-file (`nvoglv64.dll`, frame 1314,
  `v80/render.log`; cause unrecorded). Render frame-range chunks to separate
  files, check each chunk's frame count, then concatenate.
