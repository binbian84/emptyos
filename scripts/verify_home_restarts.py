"""Repeat real app process restarts and verify remembered HTTPS login on a device."""
import argparse
import json
import os
import re
import subprocess
import time
from pathlib import Path


def independent_wifi(wifi: str, connectivity: str) -> bool:
    return "state: CONNECTED/CONNECTED" in wifi and not re.search(r"Transports?:[^\r\n]*\bVPN\b", connectivity, re.IGNORECASE)


def verified_home_status(text: str, expected_url: str) -> bool:
    return text.startswith("Connected") and "HTTPS" in text and (expected_url + " " in text or text.endswith(expected_url))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--cycles", type=int, default=10)
    parser.add_argument("--android-cli", type=Path, required=True)
    args = parser.parse_args()
    if args.cycles < 1:
        parser.error("--cycles must be positive")
    root = Path(__file__).resolve().parents[1]
    expected_url = json.loads((root / "data/home-https/home.emptyos-connection.json").read_text(encoding="utf-8"))["url"]
    adb = Path(os.environ["LOCALAPPDATA"]) / "Android/Sdk/platform-tools/adb.exe"

    def run(*command):
        return subprocess.run([str(adb), "-s", args.serial, *command], check=True, capture_output=True).stdout

    def texts(node):
        if isinstance(node, dict):
            if node.get("text"):
                yield node["text"]
            for value in node.values():
                yield from texts(value)
        elif isinstance(node, list):
            for value in node:
                yield from texts(value)

    if run("reverse", "--list").strip():
        raise SystemExit("Remove USB forwarding before wireless restart verification")
    wifi = run("shell", "dumpsys", "wifi").decode("utf-8", errors="replace")
    connectivity = run("shell", "dumpsys", "connectivity").decode("utf-8", errors="replace")
    if not independent_wifi(wifi, connectivity):
        raise SystemExit("Expected connected home Wi-Fi without an active VPN")
    for cycle in range(args.cycles):
        run("shell", "am", "force-stop", "net.emptyos.mobile")
        run("shell", "am", "start", "-n", "net.emptyos.mobile/.MainActivity")
        deadline = time.monotonic() + 25
        verified = False
        while time.monotonic() < deadline:
            output = subprocess.run([str(args.android_cli), "layout", "--device=" + args.serial], check=True, capture_output=True).stdout.decode("utf-8", errors="replace")
            try:
                tree = json.loads(output[output.index("["):])
                verified = any(verified_home_status(text, expected_url) for text in texts(tree))
            except (ValueError, json.JSONDecodeError):
                pass
            if verified:
                break
            time.sleep(1)
        if not verified:
            raise SystemExit(f"Restart {cycle + 1} did not restore a verified HTTPS connection")
        print(f"Restart {cycle + 1}/{args.cycles}: verified HTTPS; no password entry", flush=True)
    print("PASS: real device process restarts and remembered home HTTPS login")


if __name__ == "__main__":
    main()
