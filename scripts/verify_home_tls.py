"""Run the explicitly provisioned W7 TLS probe; credentials never enter argv/logs."""
from __future__ import annotations

import argparse
import base64
import ipaddress
import json
import os
import subprocess
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path


def rejection_fixture() -> bytes:
    """Disposable test keys only; no installed PC CA key is read or exported."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = datetime.now(UTC)

    def authority(name):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
                .not_valid_after(now + timedelta(days=2)).add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
                .sign(key, hashes.SHA256()))
        return key, cert

    ca_key, ca = authority("EmptyOS disposable TLS test CA")
    _, stranger = authority("EmptyOS unrelated disposable CA")
    leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    leaf = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")]))
            .issuer_name(ca.subject).public_key(leaf_key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=2))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    def pem(cert):
        return cert.public_bytes(serialization.Encoding.PEM).decode()
    return json.dumps({"ca": pem(ca), "stranger": pem(stranger), "leaf": pem(leaf),
                       "key": base64.b64encode(leaf_key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())).decode()}).encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--emulator-enrollment", action="store_true", help="Bootstrap a disposable emulator for phone-layout testing")
    parser.add_argument("--prepare-security-fixture", action="store_true", help="Provision disposable local TLS test keys; requires the development cryptography package")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    adb = Path(os.environ["LOCALAPPDATA"]) / "Android/Sdk/platform-tools/adb.exe"

    def run(*command, **kwargs):
        return subprocess.run([str(adb), "-s", args.serial, *command], check=True, **kwargs)

    if args.prepare_security_fixture:
        run("shell", "run-as", "net.emptyos.mobile", "dd", "of=files/tls-rejection.json", input=rejection_fixture(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print("Prepared disposable TLS rejection fixture; no PC CA private key exported")
        return

    run("install", "-r", str(root / "clients/android/app/build/outputs/apk/debug/app-debug.apk"))
    run("install", "-r", str(root / "clients/android/app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk"))
    subprocess.run([str(adb), "-s", args.serial, "reverse", "--remove", "tcp:9000"], capture_output=True)
    config = tomllib.loads((root / "emptyos.toml").read_text(encoding="utf-8"))
    secret = config["network"].get("password") or config["network"].get("auth_token")
    if not secret:
        raise SystemExit("PC login credential not configured")
    profile = root / "data/home-https/home.emptyos-connection.json"
    try:
        for filename, data in [("tls-probe.json", profile.read_bytes()), ("tls-probe-secret", secret.encode())]:
            run("shell", "run-as", "net.emptyos.mobile", "dd", "of=files/" + filename,
                input=data, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        test = "net.emptyos.mobile.EmulatorEnrollmentTest#testEnrollDisposableEmulator" if args.emulator_enrollment else "net.emptyos.mobile.HomeTlsProbeTest"
        result = run("shell", "am", "instrument", "-w", "-e", "class", test,
                     "net.emptyos.mobile.test/android.test.InstrumentationTestRunner", capture_output=True, text=True)
        print(result.stdout)
        if "OK (1 test)" not in result.stdout:
            raise SystemExit("Home TLS probe did not pass")
    finally:
        run("shell", "run-as", "net.emptyos.mobile", "rm", "-f", "files/tls-probe-secret", stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
