"""Publishing an Android build makes exactly that build what the daemon offers to phones."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path

import pytest

from emptyos.web.mobile_catalog import client_release

SPEC = importlib.util.spec_from_file_location(
    "publish_android_client", Path(__file__).resolve().parents[1] / "scripts/publish_android_client.py")
publisher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(publisher)


def _build(tmp_path, code=4, name="0.2.2", content=b"apk-one", application="net.emptyos.mobile"):
    build = tmp_path / "build"
    build.mkdir(exist_ok=True)
    (build / "app-debug.apk").write_bytes(content)
    (build / "output-metadata.json").write_text(json.dumps({
        "applicationId": application,
        "elements": [{"versionCode": code, "versionName": name, "outputFile": "app-debug.apk"}],
    }), encoding="utf-8")
    return build


def test_published_build_is_the_one_the_daemon_offers(tmp_path):
    data = tmp_path / "data"
    info = publisher.publish(_build(tmp_path), data / "mobile-client")
    assert info["version_code"] == 4 and info["version_name"] == "0.2.2"
    assert info["sha256"] == hashlib.sha256(b"apk-one").hexdigest() and info["size"] == 7
    # The daemon's own reader accepts what the publisher wrote, and the bytes are the build's.
    assert client_release(data) == info
    assert (data / "mobile-client" / info["file"]).read_bytes() == b"apk-one"


def test_dry_run_writes_nothing(tmp_path):
    info = publisher.publish(_build(tmp_path), tmp_path / "data" / "mobile-client", dry_run=True)
    assert info["version_code"] == 4
    assert not (tmp_path / "data").exists()


def test_a_newer_build_replaces_the_offer_and_republishing_the_same_build_is_harmless(tmp_path):
    target = tmp_path / "data" / "mobile-client"
    publisher.publish(_build(tmp_path), target)
    publisher.publish(_build(tmp_path), target)  # same bytes, same code
    newer = publisher.publish(_build(tmp_path, code=5, name="0.3.0", content=b"apk-two!"), target)
    assert client_release(tmp_path / "data") == newer
    assert newer["file"] != "emptyos-0.2.2-4.apk"


def test_phones_are_never_offered_a_downgrade_or_a_silent_swap(tmp_path):
    target = tmp_path / "data" / "mobile-client"
    current = publisher.publish(_build(tmp_path, code=5, name="0.3.0"), target)
    with pytest.raises(SystemExit, match="never downgrade"):
        publisher.publish(_build(tmp_path, code=4, name="0.2.2"), target)
    # Same version code, different bytes: installed phones would never pick it up.
    with pytest.raises(SystemExit, match="Raise versionCode"):
        publisher.publish(_build(tmp_path, code=5, name="0.3.0", content=b"changed"), target)
    assert client_release(tmp_path / "data") == current
    # Losing client.json must not turn the same swap into a quiet overwrite.
    (target / "client.json").write_text("{broken", encoding="utf-8")
    with pytest.raises(SystemExit, match="Raise versionCode"):
        publisher.publish(_build(tmp_path, code=5, name="0.3.0", content=b"changed"), target)
    assert (target / current["file"]).read_bytes() == b"apk-one"
    # The genuine build can still be republished, which repairs client.json.
    assert publisher.publish(_build(tmp_path, code=5, name="0.3.0"), target) == current
    assert client_release(tmp_path / "data") == current


def test_republishing_does_not_rewrite_a_package_a_phone_may_be_downloading(tmp_path):
    target = tmp_path / "data" / "mobile-client"
    info = publisher.publish(_build(tmp_path), target)
    package = target / info["file"]
    before = package.stat().st_mtime_ns
    os.utime(package, ns=(before - 10**10, before - 10**10))
    stamped = package.stat().st_mtime_ns
    publisher.publish(_build(tmp_path), target)
    assert package.stat().st_mtime_ns == stamped


@pytest.mark.parametrize("spoil, message", [
    (lambda build: (build / "output-metadata.json").unlink(), "Build it first"),
    (lambda build: (build / "app-debug.apk").unlink(), "missing"),
    (lambda build: _build(build.parent, application="com.other.app"), "not the EmptyOS"),
    (lambda build: _build(build.parent, code=0), "version code"),
    (lambda build: _build(build.parent, name="../escape"), "version name"),
])
def test_an_unusable_build_is_refused_and_nothing_is_published(tmp_path, spoil, message):
    build = _build(tmp_path)
    spoil(build)
    with pytest.raises(SystemExit, match=message):
        publisher.publish(build, tmp_path / "data" / "mobile-client")
    assert client_release(tmp_path / "data") is None
