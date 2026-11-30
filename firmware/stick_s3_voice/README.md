# StickS3 voice satellite firmware

Push-to-talk firmware for the M5Stack **StickS3** that talks to EmptyOS via the
existing voice-assistant device endpoint.

The StickS3 is a better all-in-one target than the AtomS3R puck: it has an
ESP32-S3, 8 MB flash, 8 MB PSRAM, 1.14" LCD, BMI270 IMU, ES8311 audio codec,
MEMS mic, speaker, and battery in one unit. The daemon still owns STT, TTS,
thinking, actions, and vault writes; the StickS3 is just mic, speaker, display,
and button.

## Find the device port

Connect the StickS3 with a data-capable USB-C cable and run `pio device list`.
On Windows, note its `COM` port; on macOS, note its `/dev/cu.*` port. If it
does not appear, connect it directly to the computer, then enter download mode
by holding the side reset/power button until the internal green LED flashes.
Run `pio device list` again. The port is machine-specific, so it is supplied
when uploading rather than stored in `platformio.ini`.

## Toolchain

Use a local PlatformIO installation. The generated `.pio/` and `.pio-core/`
directories are ignored by git.

Build:

```powershell
cd firmware/stick_s3_voice
$env:PLATFORMIO_CORE_DIR = (Join-Path (Get-Location) '.pio-core')
pio run
```

Upload:

```powershell
cd firmware/stick_s3_voice
$env:PLATFORMIO_CORE_DIR = (Join-Path (Get-Location) '.pio-core')
pio device list
pio run -t upload --upload-port COM7  # replace COM7 with the detected port
pio device monitor --port COM7 --baud 115200
```

The port can change after the first flash, so run `pio device list` again
before opening the monitor.

On macOS, set the core directory with `export PLATFORMIO_CORE_DIR="$PWD/.pio-core"`
instead of the `$env:` line, and use the detected `/dev/cu.*` path instead of
`COM7`.

Arduino IDE:

1. Install Arduino IDE 2.x.
2. Add the M5Stack board package or the Espressif ESP32 board package.
3. Install libraries: **M5Unified**, **M5PM1**, **ArduinoJson v7**, and
   **WiFiManager** by tzapu.
4. Select the StickS3 board if present. Otherwise select
   `esp32-s3-devkitc-1` with OPI/QIO PSRAM enabled.
5. Enable USB CDC on boot.
6. Select the StickS3 serial port and upload.

PlatformIO settings from M5Stack's StickS3 docs:

```ini
[env:m5stack-sticks3]
platform = espressif32@6.12.0
board = esp32-s3-devkitc-1
framework = arduino
board_build.arduino.partitions = default_8MB.csv
board_build.arduino.memory_type = qio_opi
build_flags =
    -DESP32S3
    -DBOARD_HAS_PSRAM
    -mfix-esp32-psram-cache-issue
    -DARDUINO_USB_CDC_ON_BOOT=1
    -DARDUINO_USB_MODE=1
lib_deps =
    M5Unified=https://github.com/m5stack/M5Unified
    M5PM1=https://github.com/m5stack/M5PM1
    bblanchon/ArduinoJson
    tzapu/WiFiManager
```

## Configure on-device

On first boot, or when it cannot reach saved Wi-Fi, the firmware opens a setup
AP named **EOS-Satellite**:

1. Join `EOS-Satellite` from a phone or laptop.
2. Open `http://192.168.4.1` if the captive portal does not appear.
3. Select a 2.4 GHz Wi-Fi network.
4. Set **Daemon URL** to `http://<this-machine-LAN-IP>:9000` or a tailnet URL.
5. Set **Auth token** from `emptyos.toml` `[network] auth_token`.
6. Set **Device id**, usually `sticks3-01`.

To reopen setup later, hold the primary button during boot.

## Use

- Tap: record one utterance, send it to EmptyOS, play the reply.
- Double tap: clear conversation context.
- Long press: freehand conversation mode.
- Shake: start a single turn using the IMU.

The screen turns off after 30 seconds of inactivity while the device stays
powered and connected. With the screen off, the first gesture only turns the
screen back on and the next one runs its action, so the second tap of a double
tap starts a turn.

Set `LOOPBACK_TEST` to `1` in `stick_s3_voice.ino` before flashing if you want
to verify local mic-to-speaker audio without Wi-Fi or EmptyOS.

## EmptyOS side

The firmware uses:

- `POST /voice-assistant/api/device_turn_stream`
- `GET /voice-assistant/audio/<file>.wav`
- `POST /devices/api/register`
- `POST /devices/api/devices/<id>/heartbeat`

The main daemon must be reachable from the StickS3 over Wi-Fi, and the response
audio should be WAV. If the device logs `reply not WAV`, pin the device speech
provider to a WAV-producing provider such as kokoro.
