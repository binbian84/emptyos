"""Create and remove only recorded, dedicated home-connection reading fixtures."""
import argparse
import hashlib
import io
import json
import time
import tomllib
import uuid
import zipfile
from pathlib import Path

# httpx, not requests: CI installs httpx explicitly and requests not at all,
# and the unit test loads this file at collection.
import httpx

ROOT = Path(__file__).resolve().parents[1]
RECORD = ROOT / "data/home-https/reading-fixture.json"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "cleanup", "restore-missing"])
    args = parser.parse_args()
    config = tomllib.loads((ROOT / "emptyos.toml").read_text(encoding="utf-8"))
    vault = Path(config["notes"]["path"]).resolve()
    session = httpx.Client(follow_redirects=True)
    if config["network"].get("auth_token"):
        session.headers["Authorization"] = "Bearer " + config["network"]["auth_token"]
    else:
        session.post("http://127.0.0.1:9000/login", data={"token": config["network"]["password"]}, timeout=8).raise_for_status()

    def api(path, **kwargs):
        result = session.request(kwargs.pop("method", "GET"), "http://127.0.0.1:9000" + path, timeout=20, **kwargs)
        result.raise_for_status()
        return result.json()

    def owned_path(record, entry):
        path = (vault / entry["path"]).resolve()
        if not path.is_relative_to(vault):
            raise ValueError("Fixture path escaped Vault")
        if entry["kind"] in ("note", "image") and not path.name.startswith(record["prefix"]):
            raise ValueError("Fixture filename no longer matches its ownership prefix")
        if entry["kind"] == "source" and path.stem not in {book["id"] for book in record["books"]}:
            raise ValueError("Source does not belong to a recorded fixture book")
        return path

    if args.action == "restore-missing":
        record = json.loads(RECORD.read_text(encoding="utf-8"))
        if record.get("cleaned"):
            raise ValueError("Fixture already cleaned")
        for entry in record["files"]:
            path = owned_path(record, entry)
            if entry["kind"] in ("note", "image") and not path.exists():
                if "content" not in entry:
                    raise ValueError("Fixture content not recorded; cannot restore safely")
                api("/api/vault/write", method="POST", json={"path": entry["path"], "content": entry["content"]})
        print("Restored only missing, recorded fixture notes")
        return
    if args.action == "cleanup":
        record = json.loads(RECORD.read_text(encoding="utf-8"))
        for entry in record["files"]:
            path = owned_path(record, entry)
            if not path.exists():
                continue
            if entry["kind"] == "note":
                text = path.read_text(encoding="utf-8")
                if record["prefix"] not in text and record["prefix"] not in path.name:
                    raise ValueError("Fixture ownership changed; refusing cleanup")
            elif hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
                raise ValueError("Fixture bytes changed; refusing cleanup")
            path.unlink()
        print("Removed only recorded reading fixture files")
        record["cleaned"] = True
        RECORD.write_text(json.dumps(record, indent=2), encoding="utf-8")
        return
    if RECORD.exists() and not json.loads(RECORD.read_text(encoding="utf-8")).get("cleaned"):
        raise ValueError("Existing fixture record requires cleanup before creating another")
    prefix = "PLAYWRIGHT-TEST-home-https-" + uuid.uuid4().hex[:8]
    record = {"prefix": prefix, "books": [], "files": []}

    def save():
        RECORD.write_text(json.dumps(record, indent=2), encoding="utf-8")

    text = (prefix + "\n" + "家庭 HTTPS 离线阅读验证。原始文件保持不变，阅读进度在恢复网络后同步。\n" * 250).encode()
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as epub:
        epub.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        epub.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        epub.writestr("OEBPS/book.opf", f'''<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">{prefix}</dc:identifier><dc:title>{prefix}-EPUB</dc:title><dc:language>zh</dc:language><meta property="dcterms:modified">2026-11-13T00:00:00Z</meta></metadata><manifest><item id="chapter" href="chapter.xhtml" media-type="application/xhtml+xml"/><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/><item id="image" href="image.svg" media-type="image/svg+xml"/></manifest><spine><itemref idref="chapter"/></spine></package>''')
        epub.writestr("OEBPS/chapter.xhtml", '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>家庭阅读</title></head><body><h1>家庭无线阅读验证</h1><img src="image.svg" alt="测试图形"/>' + ''.join(f'<p id="p{i}">第{i}段。家庭 HTTPS 阅读与图片缓存验证。</p>' for i in range(150)) + '</body></html>')
        epub.writestr("OEBPS/nav.xhtml", '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><head><title>目录</title></head><body><nav epub:type="toc"><ol><li><a href="chapter.xhtml">阅读验证</a></li></ol></nav></body></html>')
        epub.writestr("OEBPS/image.svg", '<svg xmlns="http://www.w3.org/2000/svg" width="128" height="96"><rect width="128" height="96" fill="white"/><circle cx="64" cy="48" r="35" fill="black"/></svg>')
    for suffix, content in [("txt", text), ("epub", archive.getvalue())]:
        book = api("/reader/api/originals", method="POST", files={"file": (prefix + "." + suffix, content)})["book"]
        record["books"].append({"id": book["id"], "format": suffix})
        record["files"].extend([{"path": book["source_file"], "kind": "source", "sha256": hashlib.sha256(content).hexdigest()}, {"path": book["note_path"], "kind": "note"}])
        save()
        record["files"][-1]["content"] = api("/api/vault/read", params={"path": book["note_path"]})["content"]
        save()
    image = "99_Attachments/" + prefix + ".svg"
    svg = '<svg xmlns="http://www.w3.org/2000/svg" width="128" height="96"><rect width="128" height="96" fill="white"/><circle cx="64" cy="48" r="35" fill="black"/></svg>'
    record["files"].append({"path": image, "kind": "image", "sha256": hashlib.sha256(svg.encode()).hexdigest(), "content": svg})
    save()
    api("/api/vault/write", method="POST", json={"path": image, "content": svg})
    note = "00_Inbox/" + prefix + ".md"
    record["note"] = note
    record["files"].append({"path": note, "kind": "note"})
    save()
    api("/api/vault/write", method="POST", json={"path": note, "content": f"# 家庭连接验证\n\n{prefix}\n\n中文 **粗体** 与离线图片。\n\n| 验证 | 状态 |\n|---|---|\n| 家庭 HTTPS | 测试 |\n\n![](../{image})\n"})
    record["files"][-1]["content"] = api("/api/vault/read", params={"path": note})["content"]
    save()
    for _attempt in range(20):
        response = api("/notebook/api/mobile-note", params={"path": note})
        if "html" in response:
            break
        time.sleep(1)
    else:
        raise ValueError("Fixture note was not indexed")
    print("Prepared dedicated Chinese TXT, illustrated EPUB, and Markdown/image fixtures")


if __name__ == "__main__":
    main()
