"""Prepare the owner-operated Windows home HTTPS proxy; never restart EmptyOS."""
from __future__ import annotations

import argparse
import hashlib
import http.cookiejar
import ipaddress
import json
import pathlib
import re
import ssl
import tomllib
import urllib.parse
import urllib.request
import zipfile

VERSION = "2.11.9"
ARCHIVE_SHA512 = "98753d5d42650383d00619ac70917a217141f9e92314185bf6c1b8b439cfcfdf8393da0ebb4675c8cb3b23d29a19aabe99dc5aca64fa1bfc3a1ba22509b06871"
BINARY_SHA256 = "2622e239c79df700b0eb92cbd950d1edee365e155a7859f358f0e55f002df591"
ROOT = pathlib.Path(__file__).resolve().parents[1]
STATE = ROOT / "data" / "home-https"


def caddy_config(address: str, port: int, storage: pathlib.Path) -> str:
    ip = ipaddress.IPv4Address(address)
    if not any(ip in ipaddress.IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("Home address must be a private LAN IPv4 address")
    if not 1024 <= port <= 65535 or port in range(9000, 9010):
        raise ValueError("Use a dedicated unprivileged HTTPS port outside 9000-9009")
    path = storage.resolve().as_posix()
    return ('{\n admin 127.0.0.1:19443\n persist_config off\n auto_https disable_redirects\n skip_install_trust\n'
            f' storage file_system {{\n  root "{path}"\n }}\n}}\n'
            f'https://{ip}:{port} {{\n bind {ip}\n tls internal\n'
            ' reverse_proxy 127.0.0.1:9000\n}\n')


def prepare(address: str, port: int) -> None:
    config = caddy_config(address, port, STATE / "pki")
    STATE.mkdir(parents=True, exist_ok=True)
    binary = STATE / "caddy.exe"
    if binary.exists() and hashlib.sha256(binary.read_bytes()).hexdigest() != BINARY_SHA256:
        raise ValueError("Existing Caddy binary differs from the pinned release")
    if not binary.exists():
        url = f"https://github.com/caddyserver/caddy/releases/download/v{VERSION}/caddy_{VERSION}_windows_amd64.zip"
        archive = STATE / "caddy.zip"
        urllib.request.urlretrieve(url, archive)
        try:
            if hashlib.sha512(archive.read_bytes()).hexdigest() != ARCHIVE_SHA512:
                raise ValueError("Caddy archive checksum mismatch")
            with zipfile.ZipFile(archive) as source:
                binary.write_bytes(source.read("caddy.exe"))
        finally:
            archive.unlink(missing_ok=True)
    config_path = STATE / "Caddyfile"
    if config_path.exists() and config_path.read_text(encoding="utf-8") != config:
        raise ValueError("Existing home HTTPS configuration differs; inspect it before replacing")
    config_path.write_text(config, encoding="utf-8")
    (STATE / "endpoint.json").write_text(json.dumps({"address": address, "port": port}), encoding="utf-8")
    print(f"Prepared https://{address}:{port}; Caddy {VERSION}")


def export_profile(output: pathlib.Path) -> None:
    endpoint = json.loads((STATE / "endpoint.json").read_text(encoding="utf-8"))
    ca = (STATE / "pki/pki/authorities/local/root.crt").read_text(encoding="ascii")
    fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(ca)).hexdigest()
    config = tomllib.loads((ROOT / "emptyos.toml").read_text(encoding="utf-8"))
    network = config.get("network", {})
    secret = network.get("auth_token") or network.get("password")
    if not secret:
        raise ValueError("Configure EmptyOS authentication before exporting a home connection")
    if network.get("auth_token"):
        request = urllib.request.Request("http://127.0.0.1:9000/api/mobile/workspace", headers={"Authorization": "Bearer " + secret})
        opener = urllib.request.urlopen
    else:
        browser = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        form = urllib.parse.urlencode({"token": secret, "next": "/"}).encode()
        with browser.open(urllib.request.Request("http://127.0.0.1:9000/login", data=form), timeout=8) as response:
            response.read()
        request = urllib.request.Request("http://127.0.0.1:9000/api/mobile/workspace")
        opener = browser.open
    with opener(request, timeout=8) as response:
        workspace = json.load(response)["id"]
    if not re.fullmatch(r"[0-9a-f]{32}", workspace):
        raise ValueError("PC returned an invalid workspace identity")
    profile = {"version": 1, "url": f'https://{endpoint["address"]}:{endpoint["port"]}',
               "workspace_id": workspace, "ca_pem": ca, "ca_sha256": fingerprint}
    output.write_text(json.dumps(profile, indent=2), encoding="utf-8")
    print(f"Connection file: {output}\nCA SHA-256: {fingerprint}")


def restrict_backend() -> None:
    """Keep authentication mode, but remove the daemon's plaintext LAN listener."""
    path = ROOT / "emptyos.toml"
    source = path.read_text(encoding="utf-8")
    config = tomllib.loads(source)
    if config.get("network", {}).get("mode") not in ("private", "public"):
        raise ValueError("Home HTTPS requires an authenticated private/public daemon mode")
    section = re.search(r"(?ms)^\[network\][^\n]*\n(.*?)(?=^\[|\Z)", source)
    if section is None:
        raise ValueError("Explicit [network] section is required")
    body = section.group(1)
    if re.search(r"(?m)^\s*host\s*=", body):
        body = re.sub(r"(?m)^\s*host\s*=[^\n]*", 'host = "127.0.0.1"', body)
    else:
        body = 'host = "127.0.0.1"\n' + body
    updated = source[:section.start(1)] + body + source[section.end(1):]
    expected = {**config, "network": {**config["network"], "host": "127.0.0.1"}}
    if tomllib.loads(updated) != expected:
        raise ValueError("Ambiguous configuration: edit network.host manually; no changes were written")
    path.write_text(updated, encoding="utf-8")
    print("Backend host set to loopback; the owner must run restart.bat for this to take effect")


def status() -> None:
    endpoint = json.loads((STATE / "endpoint.json").read_text(encoding="utf-8"))
    context = ssl.create_default_context(cafile=str(STATE / "pki/pki/authorities/local/root.crt"))
    url = f'https://{endpoint["address"]}:{endpoint["port"]}/api/health'
    try:
        with urllib.request.urlopen(url, context=context, timeout=5) as response:
            if response.status != 200:
                raise ValueError("Unexpected health response")
        print("Home HTTPS: certificate verification and PC health succeeded")
    except (OSError, ValueError):
        raise SystemExit("Home HTTPS unavailable: check the proxy task, certificate, and PC daemon") from None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "export", "restrict-backend", "status"])
    parser.add_argument("--address", help="This PC's private home LAN IPv4 address (required for prepare)")
    parser.add_argument("--port", type=int, default=9443)
    parser.add_argument("--output", type=pathlib.Path, default=STATE / "home.emptyos-connection.json")
    args = parser.parse_args()
    if args.action == "prepare":
        if not args.address:
            parser.error("prepare needs --address <this PC's home LAN IPv4 address>")
        prepare(args.address, args.port)
    elif args.action == "export":
        export_profile(args.output)
    elif args.action == "restrict-backend":
        restrict_backend()
    else:
        status()
