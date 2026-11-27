import importlib.util
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts/verify_home_restarts.py"
spec = importlib.util.spec_from_file_location("home_restart", SCRIPT)
verifier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verifier)


def test_requires_expected_home_origin():
    url = "https://192.168.0.10:9443"
    assert verifier.verified_home_status("Connected · HTTPS · " + url + " · workspace 1234", url)
    assert not verifier.verified_home_status("Connected · HTTPS · https://pc.tailnet.ts.net", url)
    assert not verifier.verified_home_status("Connected · HTTPS · " + url + "0", url)
    assert not verifier.verified_home_status("offline · " + url, url)


def test_mixed_vpn_transport_is_not_independent_home_wifi():
    wifi = "mNetworkInfo [type: WIFI[], state: CONNECTED/CONNECTED]"
    assert verifier.independent_wifi(wifi, "Transports: WIFI Capabilities: NOT_VPN")
    assert not verifier.independent_wifi(wifi, "Transports: VPN")
    assert not verifier.independent_wifi(wifi, "Transports: WIFI|VPN Capabilities: INTERNET")
    assert not verifier.independent_wifi(wifi, "Transports: WIFI VPN")
    assert not verifier.independent_wifi("DISCONNECTED", "Transports: WIFI")


def test_zero_cycles_cannot_report_success():
    result = subprocess.run([sys.executable, str(SCRIPT), "--serial", "unused", "--android-cli", "unused", "--cycles", "0"], capture_output=True, text=True)
    assert result.returncode == 2
    assert "must be positive" in result.stderr
    assert "PASS" not in result.stdout
