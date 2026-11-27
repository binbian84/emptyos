---
paths:
  - "plugins/**/plugin.py"
  - "restart.bat"
  - "stop.bat"
---

# External Service Launch Pattern

Moved out of CLAUDE.md (2026-09-25). External services (Ollama, ComfyUI,
voice-api, Blender) use embedded runtimes with relative paths. Two launch
contexts, same rules:

**restart.bat** — `pushd` + `start /b` for headless background:
```batch
pushd D:\ComfyUI_windows_portable
start /b "" .\python_embeded\python.exe -s ComfyUI\main.py --windows-standalone-build --disable-pinned-memory >>comfyui.log 2>&1
popd
```

**Plugin `auto_start()`** — embedded python directly with `CREATE_NO_WINDOW`:
```python
subprocess.Popen([python_exe, "-s", main_py, "--flags"],
                 cwd=launcher_dir, creationflags=subprocess.CREATE_NO_WINDOW,
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
```

Rules:
- **Never** `start /min` or `cmd /c start` (both open windows)
- **Always** set `cwd` to the service directory — launcher scripts use relative paths
- **ComfyUI always gets `--disable-pinned-memory`.** Its pinned host buffers are budgeted against free physical RAM, not the commit limit, and exhausted commit on 2026-11-06. Reuse `COMFYUI_LAUNCH_ARGS` from `plugins/comfyui/plugin.py`; `tests/test_unit_comfyui_launch_log.py` pins both existing launch paths
- **`--use-sage-attention` is conditional, never a fixed flag.** Both paths add it only when ComfyUI's own interpreter can `import sageattention` (`COMFYUI_SAGE_ARG` + `_sage_importable` in the plugin; the probe line before the `call start` in restart.bat). With the flag set and the import failing, ComfyUI calls `exit(-1)` at boot, and a stock install has no such package. Inside restart.bat's `( … )` block the launch must be `call start … %%COMFY_SAGE%%`: a plain `%COMFY_SAGE%` expands when the block is parsed, before the probe runs
- Config: `emptyos.toml` `[plugins.<id>]` `launcher = "path/to/run.bat"`
- Health check: poll service endpoint (e.g. `/system_stats`) until ready, 60s timeout
