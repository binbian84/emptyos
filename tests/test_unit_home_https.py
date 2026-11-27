"""Home HTTPS configuration and credential-free enrollment export."""
import importlib.util
import io
import json
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("home_https", Path(__file__).parents[1] / "scripts/home_https.py")
home = importlib.util.module_from_spec(spec)
spec.loader.exec_module(home)


@pytest.mark.parametrize("address", ["8.8.8.8", "127.0.0.1", "169.254.1.2", "0.0.0.0", "192.0.2.1", "192.168.1.1\nadmin off", "::1"])
def test_only_explicit_home_ipv4_addresses(address, tmp_path):
    with pytest.raises(ValueError):
        home.caddy_config(address, 9443, tmp_path)


@pytest.mark.parametrize("port", [80, 9000, 9001, 9009, 65536])
def test_dedicated_port(port, tmp_path):
    with pytest.raises(ValueError):
        home.caddy_config("192.168.0.10", port, tmp_path)


def test_proxy_exposes_only_home_tls_and_loopback_control(tmp_path):
    config = home.caddy_config("192.168.0.10", 9443, tmp_path)
    assert "bind 192.168.0.10" in config
    assert "https://192.168.0.10:9443" in config
    assert "reverse_proxy 127.0.0.1:9000" in config
    assert "admin 127.0.0.1:19443" in config
    assert "disable_redirects" in config
    assert "skip_install_trust" in config


def test_export_contains_public_enrollment_only(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(home, "STATE", tmp_path)
    monkeypatch.setattr(home, "ROOT", tmp_path)
    (tmp_path / "endpoint.json").write_text('{"address":"192.168.0.10","port":9443}')
    ca = tmp_path / "pki/pki/authorities/local/root.crt"
    ca.parent.mkdir(parents=True)
    ca.write_text("PUBLIC TEST CERTIFICATE")
    (tmp_path / "emptyos.toml").write_text('[network]\nauth_token="secret-sentinel"\npassword="password-sentinel"')
    monkeypatch.setattr(home.ssl, "PEM_cert_to_DER_cert", lambda _: b"public certificate bytes")

    def serve(request, timeout):
        assert request.full_url == "http://127.0.0.1:9000/api/mobile/workspace"
        assert request.get_header("Authorization") == "Bearer secret-sentinel"
        return io.BytesIO(json.dumps({"id": "a" * 32}).encode())

    monkeypatch.setattr(home.urllib.request, "urlopen", serve)
    output = tmp_path / "connection.json"
    home.export_profile(output)
    profile = json.loads(output.read_text())
    assert set(profile) == {"version", "url", "workspace_id", "ca_pem", "ca_sha256"}
    assert profile["url"] == "https://192.168.0.10:9443"
    assert len(profile["ca_sha256"]) == 64
    assert "sentinel" not in output.read_text() + capsys.readouterr().out


def test_existing_modified_binary_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(home, "STATE", tmp_path)
    (tmp_path / "caddy.exe").write_bytes(b"unexpected executable")
    with pytest.raises(ValueError, match="pinned release"):
        home.prepare("192.168.0.10", 9443)


def test_backend_restriction_preserves_auth_and_other_sections(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(home, "ROOT", tmp_path)
    path = tmp_path / "emptyos.toml"
    path.write_text('[notes]\npath="vault"\n[network]\nmode="private"\nhost="0.0.0.0"\npassword="secret-sentinel"\n[other]\nvalue=1\n')
    home.restrict_backend()
    value = home.tomllib.loads(path.read_text())
    assert value["network"] == {"mode": "private", "host": "127.0.0.1", "password": "secret-sentinel"}
    assert value["other"] == {"value": 1}
    assert "secret-sentinel" not in capsys.readouterr().out


def test_password_only_export_uses_login_cookie_not_bearer(tmp_path, monkeypatch):
    monkeypatch.setattr(home, "STATE", tmp_path)
    monkeypatch.setattr(home, "ROOT", tmp_path)
    (tmp_path / "endpoint.json").write_text('{"address":"192.168.0.10","port":9443}')
    ca = tmp_path / "pki/pki/authorities/local/root.crt"
    ca.parent.mkdir(parents=True)
    ca.write_text("PUBLIC TEST CERTIFICATE")
    (tmp_path / "emptyos.toml").write_text('[network]\npassword="human-password"')
    monkeypatch.setattr(home.ssl, "PEM_cert_to_DER_cert", lambda _: b"public certificate")
    calls = []

    class Browser:
        def open(self, request, timeout):
            calls.append(request)
            assert request.get_header("Authorization") is None
            if request.full_url.endswith("/login"):
                assert home.urllib.parse.parse_qs(request.data.decode())["token"] == ["human-password"]
                return io.BytesIO(b"")
            return io.BytesIO(json.dumps({"id": "a" * 32}).encode())

    monkeypatch.setattr(home.urllib.request, "build_opener", lambda *_: Browser())
    home.export_profile(tmp_path / "public.json")
    assert len(calls) == 2
    assert "human-password" not in (tmp_path / "public.json").read_text()


def test_backend_restriction_never_rewrites_multiline_password(tmp_path, monkeypatch):
    monkeypatch.setattr(home, "ROOT", tmp_path)
    path = tmp_path / "emptyos.toml"
    source = '[network]\nmode="private"\npassword="""line1\nhost = \\"secret\\"\nline3"""\nhost="0.0.0.0"\n'
    # A valid multiline string containing a line resembling a TOML host key.
    source = source.replace('\\"', '"')
    path.write_text(source, encoding="utf-8")
    home.tomllib.loads(source)
    with pytest.raises(ValueError, match="no changes were written"):
        home.restrict_backend()
    assert path.read_text(encoding="utf-8") == source


def test_prepare_has_no_built_in_address():
    # A shipped default would be one person's home network; the operator names the address.
    import subprocess
    import sys

    script = Path(__file__).resolve().parents[1] / "scripts/home_https.py"
    result = subprocess.run([sys.executable, str(script), "prepare"], capture_output=True, text=True, timeout=60)
    assert result.returncode == 2
    assert "--address" in result.stderr
