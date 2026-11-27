"""USB enrollment only targets this PC and always removes temporary credentials."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("android_usb_pairing", Path(__file__).resolve().parents[1] / "scripts/pair_android_usb.py")
pairing = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pairing)

SECRET = "private-password-sentinel"
HOST = "pc.test-tail.ts.net"


def _tailscale(monkeypatch, state=None, serve=None):
    state = state or {"BackendState": "Running", "Self": {"DNSName": HOST + "."}}
    serve = serve or {"TCP": {"443": {"HTTPS": True}},
                      "Web": {HOST + ":443": {"Handlers": {"/": {"Proxy": "http://localhost:9000"}}}}}
    monkeypatch.setattr(pairing.subprocess, "run", lambda command, **kwargs: subprocess.CompletedProcess(
        command, 0, json.dumps(serve if "serve" in command else state).encode()))
    return state, serve


def test_tailscale_address_is_derived_from_local_serve(monkeypatch):
    _tailscale(monkeypatch)
    assert pairing.tailscale_url(Path("tailscale.exe")) == "https://" + HOST


@pytest.mark.parametrize("break_it, message", [
    (lambda state, serve: state.update(BackendState="Stopped"), "must be running"),
    (lambda state, serve: state["Self"].update(DNSName="evil.example.com."), "DNS name"),
    (lambda state, serve: state.pop("Self"), "DNS name"),
    (lambda state, serve: state["Self"].update(DNSName="pc.tail.ts.net.attacker.ts.net."), "DNS name"),
    # "/" itself must be served by EmptyOS, not merely some other local path.
    (lambda state, serve: serve["Web"][HOST + ":443"].update(Handlers={"/app": {"Proxy": "http://localhost:9000"}}), "local EmptyOS"),
    (lambda state, serve: serve["Web"][HOST + ":443"]["Handlers"]["/"].update(Proxy="https://foreign.example"), "local EmptyOS"),
    # Serve routes by longest prefix: a foreign /login would receive the password.
    (lambda state, serve: serve["Web"][HOST + ":443"]["Handlers"].update({"/login": {"Proxy": "http://other-host:3000"}}), "local EmptyOS"),
    (lambda state, serve: serve["TCP"]["443"].update(HTTPS=False), "local EmptyOS"),
    (lambda state, serve: serve.update(Web=None), "local EmptyOS"),
    (lambda state, serve: serve.update(AllowFunnel={HOST + ":443": True}), "Funnel"),
])
def test_tailscale_address_is_refused_unless_it_is_only_this_pc(monkeypatch, break_it, message):
    state, serve = _tailscale(monkeypatch)
    break_it(state, serve)
    with pytest.raises(ValueError, match=message):
        pairing.tailscale_url(Path("tailscale.exe"))


def _repo(tmp_path, monkeypatch, network=f'password="{SECRET}"\nauth_token="machine-token-sentinel"', profile=True, channel="home"):
    (tmp_path / "scripts").mkdir()
    state = tmp_path / "data/home-https"
    state.mkdir(parents=True)
    if profile:
        (state / "home.emptyos-connection.json").write_text(json.dumps({"url": "https://192.168.1.1:9443", "workspace_id": "a" * 32}))
    (tmp_path / "emptyos.toml").write_text("[network]\n" + network + "\n")
    monkeypatch.setattr(pairing, "__file__", str(tmp_path / "scripts/pair_android_usb.py"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["pair_android_usb.py", "--serial", "PIXEL123", "--channel", channel])


def _adb(monkeypatch, fail=None):
    """Record every adb call; fail the named step. Assertions on the record run in the test."""
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        step = "dd" if "dd" in command else "instrument" if "instrument" in command else "rm" if "rm" in command else "other"
        if step == fail == "dd":
            raise subprocess.CalledProcessError(1, command)
        if step == fail == "rm":
            raise subprocess.CalledProcessError(1, command)
        if step == "instrument" and fail == "timeout":
            raise subprocess.TimeoutExpired(command, 180, output=SECRET.encode())
        output = b"Pixel 8 Pro" if "getprop" in command else b"OK (1 test)"
        if step == "instrument" and fail == "authenticate":
            output = b"failed: " + SECRET.encode()
        return subprocess.CompletedProcess(command, 0, stdout=output, stderr=output)

    monkeypatch.setattr(pairing.subprocess, "run", run)
    return calls


def _step(calls, word):
    found = [(command, kwargs) for command, kwargs in calls if word in command]
    assert len(found) == 1, f"expected exactly one {word} call"
    return found[0]


@pytest.mark.parametrize("fail, raised", [
    (None, None), ("dd", subprocess.CalledProcessError), ("authenticate", SystemExit),
    ("timeout", SystemExit), ("rm", None),
])
def test_password_only_travels_over_stdin_and_is_never_shown(tmp_path, monkeypatch, capsys, fail, raised):
    _repo(tmp_path, monkeypatch)
    calls = _adb(monkeypatch, fail)
    shown = ""
    if raised:
        with pytest.raises(raised) as caught:
            pairing.main()
        shown = str(caught.value)
    else:
        pairing.main()
    out = capsys.readouterr()
    for channel in (out.out, out.err, shown):
        assert SECRET not in channel
        assert "machine-token-sentinel" not in channel
    for command, _ in calls:
        assert SECRET not in " ".join(command)

    # The one place the password may be: the stdin of an app-private dd, output discarded.
    command, kwargs = _step(calls, "dd")
    assert command[command.index("run-as") + 1] == "net.emptyos.mobile"
    assert "of=files/usb-pairing.json" in command
    payload = json.loads(kwargs["input"])
    assert payload["password"] == SECRET
    assert kwargs["stdout"] is subprocess.DEVNULL and kwargs["stderr"] is subprocess.DEVNULL

    # Removal is always attempted, last, whatever happened before it.
    assert calls[-1][0][-3:] == ["rm", "-f", "files/usb-pairing.json"]
    if fail == "rm":
        assert "could not confirm" in out.out and "Paired" in out.out
        assert "credential removed" not in out.out
    elif fail is None:
        assert "Paired Pixel 8 Pro" in out.out
    else:
        assert "Paired" not in out.out


def test_payload_is_bound_to_one_short_lived_run(tmp_path, monkeypatch):
    _repo(tmp_path, monkeypatch)
    monkeypatch.setattr(pairing.time, "time", lambda: 1_000.0)
    calls = _adb(monkeypatch)
    pairing.main()
    payload = json.loads(_step(calls, "dd")[1]["input"])
    command, kwargs = _step(calls, "instrument")
    assert len(payload["nonce"]) == 64 and int(payload["nonce"], 16) > 0
    assert command[command.index("pairing_nonce") + 1] == payload["nonce"]
    assert payload["expires_at"] == 1_000_000 + 300_000
    assert payload["profile"]["url"] == payload["url"] == "https://192.168.1.1:9443"
    # Output that may quote the payload is captured, not passed through to the terminal.
    assert kwargs["capture_output"] is True

    first = payload["nonce"]
    calls.clear()
    pairing.main()
    assert json.loads(_step(calls, "dd")[1]["input"])["nonce"] != first


def test_the_machine_token_is_never_sent_in_place_of_a_password(tmp_path, monkeypatch):
    _repo(tmp_path, monkeypatch, network='auth_token="machine-token-sentinel"')
    calls = _adb(monkeypatch)
    with pytest.raises(SystemExit, match="login password"):
        pairing.main()
    assert calls == []


def test_missing_home_export_stops_before_the_device_is_touched(tmp_path, monkeypatch):
    _repo(tmp_path, monkeypatch, profile=False, channel="tailscale")
    calls = _adb(monkeypatch)
    with pytest.raises(SystemExit, match="Export the home connection"):
        pairing.main()
    assert calls == []


def test_tailscale_channel_sends_the_derived_address_and_no_home_certificate(tmp_path, monkeypatch):
    _repo(tmp_path, monkeypatch, channel="tailscale")
    calls = _adb(monkeypatch)
    monkeypatch.setattr(pairing, "tailscale_url", lambda executable: "https://" + HOST)
    pairing.main()
    payload = json.loads(_step(calls, "dd")[1]["input"])
    # The tailnet name is served by a public CA: the home address and its private CA must not ride along.
    assert payload["url"] == "https://" + HOST
    assert "profile" not in payload
    assert payload["workspace_id"] == "a" * 32


def test_password_is_sent_as_the_daemon_reads_it(tmp_path, monkeypatch):
    # The daemon strips its configured secrets; a padded value sent verbatim would never log in.
    _repo(tmp_path, monkeypatch, network=f'password="  {SECRET}  "')
    calls = _adb(monkeypatch)
    pairing.main()
    assert json.loads(_step(calls, "dd")[1]["input"])["password"] == SECRET


@pytest.mark.parametrize("serial", ["192.168.1.2:5555", "adb-1A2B3C._adb-tls-connect._tcp", "host.local", "-e", ""])
def test_network_adb_address_is_rejected_before_access(monkeypatch, serial):
    # "--serial=<value>" so a leading dash reaches the script's own check, not argparse's.
    monkeypatch.setattr(sys, "argv", ["pair_android_usb.py", "--serial=" + serial, "--channel", "home"])
    monkeypatch.setattr(pairing.subprocess, "run", lambda *args, **kwargs: pytest.fail("Network ADB target must be rejected before access"))
    with pytest.raises(SystemExit):
        pairing.main()
