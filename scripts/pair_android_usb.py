"""Explicit USB enrollment of this PC's home or Tailscale HTTPS on an authorized Android device.

The login password travels only to a short-lived, app-private payload over ADB
stdin. Android authenticates with TLS and stores an Android Keystore encrypted
session. No password is embedded in the APK, exported profile, or command line.

The payload is removed by the phone before it logs in, again by this script when
it finishes, and by the app itself at its next start once it is older than the
validity window, so a dropped cable or a killed script cannot leave it for long.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import time
import tomllib
from pathlib import Path

#: How long the phone accepts a payload. UsbPairingTest allows the same again for clock skew.
VALID_MS = 300_000
LOCAL_BACKENDS = ("http://localhost:9000", "http://127.0.0.1:9000")
PAYLOAD = "files/usb-pairing.json"


def tailscale_url(executable: Path) -> str:
    status = json.loads(subprocess.run([str(executable), "status", "--json"], check=True, capture_output=True, timeout=15).stdout)
    if status.get("BackendState") != "Running":
        raise ValueError("PC Tailscale must be running")
    host = str((status.get("Self") or {}).get("DNSName") or "").rstrip(".")
    if not re.fullmatch(r"[a-z0-9-]+\.[a-z0-9-]+\.ts\.net", host):
        raise ValueError("Unexpected PC Tailscale DNS name")
    serve = json.loads(subprocess.run([str(executable), "serve", "status", "--json"], check=True, capture_output=True, timeout=15).stdout)
    endpoint = host + ":443"
    handlers = ((serve.get("Web") or {}).get(endpoint) or {}).get("Handlers") or {}
    # Serve routes by longest path prefix, so one foreign handler (say /login) would
    # receive the password even while "/" points at EmptyOS. Every handler must be local.
    local = bool(handlers) and "/" in handlers and all(
        (handler or {}).get("Proxy") in LOCAL_BACKENDS for handler in handlers.values())
    if not ((serve.get("TCP") or {}).get("443") or {}).get("HTTPS") or not local:
        raise ValueError("PC Tailscale Serve must proxy HTTPS only to the local EmptyOS backend")
    if (serve.get("AllowFunnel") or {}).get(endpoint):
        raise ValueError("Tailscale Funnel exposes this address publicly; turn it off before pairing")
    return "https://" + host


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True, help="Explicit physical USB device serial; never auto-select a device")
    parser.add_argument("--channel", required=True, choices=("home", "tailscale"))
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9]+", args.serial):
        parser.error("Use the physical USB serial, not a network ADB address")
    root = Path(__file__).resolve().parents[1]
    adb = Path(os.environ["LOCALAPPDATA"]) / "Android/Sdk/platform-tools/adb.exe"

    # Everything the PC must supply is read before the device is touched.
    exported = root / "data/home-https/home.emptyos-connection.json"
    if not exported.is_file():
        raise SystemExit("Export the home connection first (scripts/home-https.ps1 -Action Export); "
                         "its workspace identity is needed for either channel")
    profile = json.loads(exported.read_text(encoding="utf-8"))
    network = tomllib.loads((root / "emptyos.toml").read_text(encoding="utf-8")).get("network") or {}
    # Only the human login password is sent. The machine token is never handed to a phone.
    password = str(network.get("password") or "").strip()
    if not password:
        raise SystemExit("Set a login password ([network] password) on the PC before pairing a phone")
    url = profile["url"] if args.channel == "home" else tailscale_url(Path(os.environ["ProgramFiles"]) / "Tailscale/tailscale.exe")

    def run(*command, timeout=90, **kwargs):
        return subprocess.run([str(adb), "-s", args.serial, *command], check=True, timeout=timeout, **kwargs)

    run("get-state", capture_output=True)
    model = run("shell", "getprop", "ro.product.model", capture_output=True).stdout.decode().strip()
    run("install", "-r", str(root / "clients/android/app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk"), capture_output=True)
    nonce = secrets.token_hex(32)
    data = {"version": 1, "url": url, "workspace_id": profile["workspace_id"], "password": password,
            "nonce": nonce, "expires_at": int(time.time() * 1000) + VALID_MS}
    if args.channel == "home":
        data["profile"] = profile
    paired = removed = False
    try:
        run("shell", "run-as", "net.emptyos.mobile", "dd", "of=" + PAYLOAD,
            input=json.dumps(data).encode(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            # The instrumentation output is captured and never shown: it can quote the payload.
            result = run("shell", "am", "instrument", "-w", "-e", "pairing_nonce", nonce, "-e", "class",
                         "net.emptyos.mobile.UsbPairingTest#testEnrollExplicitlyProvisionedDevice",
                         "net.emptyos.mobile.test/android.test.InstrumentationTestRunner",
                         timeout=180, capture_output=True)
        except subprocess.TimeoutExpired:
            raise SystemExit("USB pairing did not answer in time; the phone may still finish. "
                             "Open EmptyOS on the phone to see whether it is connected") from None
        if "OK (1 test)" not in result.stdout.decode(errors="replace"):
            raise SystemExit("USB pairing did not finish")
        paired = True
    finally:
        try:
            run("shell", "run-as", "net.emptyos.mobile", "rm", "-f", PAYLOAD,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            removed = True
        except (subprocess.SubprocessError, OSError):
            print("WARNING: could not confirm the temporary credential was removed from the phone. "
                  "Reconnect it and run: adb -s <serial> shell run-as net.emptyos.mobile rm -f " + PAYLOAD)
    if paired:
        print(f"Paired {model}: {args.channel} HTTPS; encrypted login saved"
              + ("; temporary credential removed" if removed else ""))


if __name__ == "__main__":
    main()
