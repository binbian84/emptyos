@echo off
setlocal

REM Detect elevation up front. We do NOT self-elevate unconditionally — that
REM would force a UAC prompt on every restart and push the restart into a
REM separate elevated console, breaking the WezTerm in-tab cockpit (Ctrl+Shift+R
REM follows the daemon's output in its tab). Instead we try a normal kill
REM first and only relaunch as admin if the daemon SURVIVES it (it was running
REM elevated and a non-elevated taskkill couldn't reach it — the WinError 10048
REM case). `net session` returns errorlevel 0 only when already elevated.
net session >nul 2>&1
set _elevated=0
if %errorlevel%==0 set _elevated=1

echo ============================================
echo   EmptyOS Restart
echo ============================================

echo.
echo [1/3] Stopping processes...
REM Kill the watchdog window FIRST. In --restart mode it respawns the daemon
REM detached; if it survives the python kill below it can re-grab :9000 during
REM the gap before our own start binds. Title set by the `start "EmptyOS
REM Watchdog"` line further down.
taskkill /F /FI "WINDOWTITLE eq EmptyOS Watchdog" >nul 2>nul
taskkill /F /IM python.exe 2>nul
timeout /t 2 /nobreak >nul

REM If :9000 is STILL held after the kill, the daemon ignored it — it's running
REM at admin integrity a non-elevated taskkill can't touch. Relaunch as admin
REM (one UAC prompt) so the kill can land; the elevated copy re-runs from the
REM top. When already elevated we skip this and the port-free guard below
REM force-kills the listener by PID. The common case (a non-elevated daemon)
REM frees the port here and never elevates, so a WezTerm Ctrl+Shift+R keeps
REM its output in-tab with no UAC prompt.
REM "Still held" is asked of the port itself, not only of netstat: on this
REM machine netstat has shown a live daemon with no LISTENING row and an
REM elevated one as PID 0, so the check passed and the admin relaunch never
REM happened (2026-10-11). The helper also kills the daemon's recorded PID.
python "%~dp0scripts\free_daemon_port.py" --port 9000 --timeout 5
if errorlevel 1 (
    if %_elevated%==0 (
        echo   Port 9000 is still held after the kill - likely an elevated daemon. Relaunching as admin...
        powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs -WorkingDirectory '%~dp0'"
        exit /b
    )
)

echo.
echo [2/3] Checking services...

REM Check Ollama (separate process, not killed by taskkill python.exe)
curl -s http://localhost:11434/api/tags >nul 2>nul
if %errorlevel%==0 (
    echo   Ollama: OK
) else (
    echo   Ollama: Starting...
    start /min "" ollama serve
    timeout /t 3 /nobreak >nul
)

REM Check ComfyUI — runs under its own python.exe, killed by taskkill above.
REM Restart headless via the embedded interpreter (no extra window).
curl -s http://localhost:8188/system_stats >nul 2>nul
if %errorlevel%==0 (
    echo   ComfyUI: OK
) else (
    echo   ComfyUI: Starting...
    pushd D:\ComfyUI_windows_portable
    REM ComfyUI keeps its own timestamped log (ComfyUI\user\comfyui.log, 3
    REM generations) and the per-prompt timings live there — do not re-derive a
    REM baseline from this file. What this one adds is the boot and crash output
    REM that precedes that logger, which >nul threw away. Rotate to bound it,
    REM then APPEND: the comfyui plugin's auto_start() writes the same path when
    REM it revives a dead ComfyUI, and truncating there would erase this boot.
    if exist comfyui.log move /y comfyui.log comfyui.prev.log >nul 2>nul
    REM --disable-pinned-memory: ComfyUI otherwise pins host memory during model
    REM loads, up to 40 percent of RAM, and does not check the commit limit, so
    REM renders exhausted system commit. Keep these flags in step with
    REM COMFYUI_LAUNCH_ARGS in plugins\comfyui\plugin.py.
    REM --use-sage-attention only when ComfyUI's python imports sageattention:
    REM with the flag and no package ComfyUI exits at boot (COMFYUI_SAGE_ARG in
    REM plugin.py runs the same probe). CALL re-expands COMFY_SAGE, which a
    REM plain %%COMFY_SAGE%% inside this block would read before it is set.
    set "COMFY_SAGE="
    .\python_embeded\python.exe -s -c "import sageattention" >nul 2>nul && set "COMFY_SAGE=--use-sage-attention"
    call start /b "" .\python_embeded\python.exe -s ComfyUI\main.py --windows-standalone-build --disable-pinned-memory %%COMFY_SAGE%% >>comfyui.log 2>&1
    popd
    timeout /t 5 /nobreak >nul
)

REM Check Voice API (port 8602) — also python.exe, killed above.
REM Fingerprint the response so a stray service doesn't fool us.
curl -s http://localhost:8602/health 2>nul | findstr /C:"edge_voices" >nul 2>nul
if %errorlevel%==0 (
    echo   Voice API: OK
) else (
    echo   Voice API: Starting on 8602...
    pushd "%~dp0services\voice-api"
    set VOICE_API_PORT=8602
    start /b "" python server.py >nul 2>nul
    popd
    timeout /t 3 /nobreak >nul
)

REM Check Pronounce API (port 8603) — phoneme-scoring service. Model is lazy-
REM loaded on first /score, so booting here just gets the listener ready; the
REM plugin re-spawns if missing on daemon boot. Fingerprint on the model id.
curl -s http://localhost:8603/health 2>nul | findstr /C:"wav2vec2-xlsr" >nul 2>nul
if %errorlevel%==0 (
    echo   Pronounce API: OK
) else (
    echo   Pronounce API: Starting on 8603...
    pushd "%~dp0services\pronounce"
    set PRONOUNCE_API_PORT=8603
    start /b "" python server.py >nul 2>nul
    popd
    timeout /t 3 /nobreak >nul
)

echo.
echo [3/3] Starting EmptyOS...
REM %~dp0 is the directory of this .bat file (with trailing backslash) — keeps
REM the script portable for fresh clones at any path, not just D:\emptyos.
cd /d "%~dp0"

REM The dogfood :9001 sidecar is owned by plugins/dogfood-demo/ now and
REM auto-starts when the main daemon's kernel boots — same lifecycle as
REM ComfyUI/voice-api/Ollama. No separate starter here. To enable it,
REM copy dogfood/emptyos.toml.example to dogfood/emptyos.toml and set
REM `[plugins.dogfood-demo] enabled = true` in your top-level emptyos.toml.

REM Clear any stale wedge-alert flag from a previous boot — the upcoming
REM session starts clean. The watchdog re-writes the flag only on a real
REM mid-runtime wedge.
if exist data\wedge-alert.flag del data\wedge-alert.flag >nul 2>nul

REM Daemon watchdog — separate window so a Ctrl+C in this tab doesn't take it
REM down with the same console group. Watchdog has its own
REM boot-grace: it won't capture evidence until the daemon has been healthy
REM at least once, so the 70-80s boot window won't trip a false positive.
REM Next restart.bat kills + relaunches it (it's python.exe, so the taskkill
REM above gets it). On wedge: snapshots data/wedge-evidence/<ts>/ + writes
REM data/wedge-alert.flag + telegram push (if [plugins.telegram] configured).
REM --restart turns on crash/wedge recovery: after capturing evidence it
REM targeted-kills the wedged daemon's PID tree + respawns it detached, with a
REM storm guard (max 3 restarts / 30 min, then it gives up + alerts). Drop
REM --restart for evidence-only (the diagnostic default).
REM Guard: confirm nothing still holds :9000 before we start. After the
REM elevated taskkill above this should already be free; this catches a
REM lingering elevated listener or a slow-dying process, rather than dying
REM with WinError 10048 on bind. free_daemon_port.py tests the port by
REM connecting, binding and reading netstat (TIME_WAIT entries block none of
REM them) and kills the daemon's recorded PID, plus netstat's listener only
REM when that is a Python process. A foreign holder is reported, not killed.
echo   Ensuring port 9000 is free...
python scripts\free_daemon_port.py --port 9000 --timeout 20
if errorlevel 1 (
    echo   WARNING: port 9000 is still held; the new daemon will fail to bind.
) else (
    echo   Port 9000 is free.
)

REM Prefer the durable Scheduled Task watchdog (scripts\install_watchdog_task.ps1)
REM — it survives a closed WezTerm tab / logoff / reboot and runs elevated, so it
REM can kill an elevated :9000. We /End then /Run so a fresh instance picks up any
REM code change and resumes recovery immediately (instead of waiting for the
REM task's 5-min relaunch tick). Launching ONLY the task here (not also the window
REM below) avoids two watchdogs racing on the recovery lock — a non-elevated
REM window watchdog could grab the lock and then fail to kill the elevated daemon.
REM If the task isn't installed, fall back to the per-session minimized window.
schtasks /query /TN "EmptyOS Watchdog" >nul 2>nul
if not errorlevel 1 (
    schtasks /End /TN "EmptyOS Watchdog" >nul 2>nul
    schtasks /Run /TN "EmptyOS Watchdog" >nul 2>nul
    echo   Watchdog: kicked durable Scheduled Task ^(survives terminal/logoff/reboot^).
) else (
    echo   Watchdog: no Scheduled Task installed - using per-session window.
    echo            Run scripts\install_watchdog_task.ps1 once for durable recovery.
    start "EmptyOS Watchdog" /min cmd /c python scripts\daemon_watchdog.py --restart
)

REM Probe :9000/:9001/:9100 in the background while the daemon boots.
REM Results print into this console; :9001 is optional and never makes
REM the restart fail. The main daemon's plugins own restoration of both sidecars.
start "" /b python scripts\restart_health_check.py

REM Main daemon, started DETACHED from this terminal. It used to run in the
REM foreground here, which made it a child of the terminal: when WezTerm crashed
REM twice on 2026-11-28 the daemon died with it and wrote nothing. The launcher
REM starts it with no console and outside the terminal's job, then prints its
REM output (data\daemon-console.log) in this tab. Ctrl+C here stops following,
REM not the daemon; stop.bat or the next restart.bat stops it. Builds that ship
REM without the launcher fall back to the old foreground start.
if exist scripts\start_daemon_detached.py (
    python scripts\start_daemon_detached.py
) else (
    python -m emptyos start
)
