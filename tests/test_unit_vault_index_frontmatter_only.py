"""Vault index reads `[index] frontmatter_only` dirs from the head of each note.

Root cause it pins (2026-11-09): :9000 binds only after the full vault scan,
and 5,308 raw conversation transcripts were 467 MB of it (their largest
frontmatter: 13 KB). Nothing queries a transcript's body through the index,
but the assistant's file picker and the conversation evidence audit find them
by name and tag, so leaving them out would break both. Listed dirs are now
indexed from the first 16 KB: same tags, properties and name; no `##` list.
"""

from __future__ import annotations

import asyncio
import types

import pytest

from emptyos.runtime import vault_index as vi_mod
from emptyos.runtime.vault_index import (
    STRUCTURE_CONTRACT_REL,
    VaultIndex,
    load_index_dirs,
)

HEAD = vi_mod._FRONTMATTER_HEAD_BYTES
RAW = "Archive/originals"
CONTRACT = f'[index]\nfrontmatter_only = ["{RAW}"]\n'


def _contract(vault, text=CONTRACT):
    p = vault / STRUCTURE_CONTRACT_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _note(vault, rel, data: bytes):
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)


def _md(fm_lines, body=""):
    return ("---\n" + "\n".join(fm_lines) + "\n---\n" + body).encode("utf-8")


class _Syslog:
    def __init__(self):
        self.rows = []

    def info(self, source, message, **kw):
        self.rows.append(("info", source, message))

    def warn(self, source, message, **kw):
        self.rows.append(("warn", source, message))


def _started(vault):
    syslog = _Syslog()
    kernel = types.SimpleNamespace(
        config=types.SimpleNamespace(notes_path=vault),
        events=types.SimpleNamespace(on=lambda *a, **k: None),
        syslog=syslog,
    )
    idx = VaultIndex(kernel)

    async def go():
        await idx.start()
        idx._rescan_task.cancel()  # keep the index; stop() would clear it

    asyncio.run(go())
    return idx, syslog


# ── reading the contract ──────────────────────────────────────────────


def test_contract_list_is_read_and_normalised(tmp_path):
    _contract(tmp_path, '[index]\nfrontmatter_only = ["/A/b/", "C\\\\d", "", "../x"]\n')
    assert load_index_dirs(tmp_path) == ((), ("A/b", "C/d"), None)


@pytest.mark.parametrize("value", ['"A/b"', "[1, 2]", "{ a = 1 }"])
def test_bad_list_is_an_error_and_keeps_backup_dirs(tmp_path, value):
    _contract(tmp_path, f'[retention]\n"Bak" = 9\n[index]\nfrontmatter_only = {value}\n')
    backup, fm_only, error = load_index_dirs(tmp_path)
    assert backup == ("Bak",)
    assert fm_only == ()
    assert error == "[index] frontmatter_only is not a list of folder paths"


def test_index_not_a_table_is_an_error(tmp_path):
    _contract(tmp_path, 'index = "x"\n')
    assert load_index_dirs(tmp_path)[2] == "[index] frontmatter_only is not a list of folder paths"


def test_no_index_section_is_fine(tmp_path):
    _contract(tmp_path, '[retention]\n"Bak" = 9\n')
    assert load_index_dirs(tmp_path) == (("Bak",), (), None)


# ── the boot scan ─────────────────────────────────────────────────────


def _vault(tmp_path):
    _contract(tmp_path)
    fm = ["title: A chat", "provider: claude", "tags:", "  - conversation-source"]
    _note(tmp_path, f"{RAW}/chat.md", _md(fm, "\n## Turn 1\nhi\n## Turn 2\n"))
    _note(tmp_path, f"{RAW}/deep/sub/chat2.md", _md(fm, "\n## Turn\n"))
    # Same prefix, different folder: read in full.
    _note(tmp_path, f"{RAW}-other/chat.md", _md(fm, "\n## Kept\n"))
    _note(tmp_path, "notes/live.md", _md(["tags:", "  - kb"], "\n## Body\n"))
    return tmp_path


def test_listed_notes_keep_metadata_and_lose_sections(tmp_path):
    idx, syslog = _started(_vault(tmp_path))
    e = idx._files[f"{RAW}/chat.md"]
    assert e["tags"] == ["conversation-source"]
    assert e["properties"] == {"title": "A chat", "provider": "claude"}
    assert e["name"] == "chat"
    assert e["sections"] == []
    assert idx._files[f"{RAW}/deep/sub/chat2.md"]["sections"] == []
    assert [x["path"] for x in idx.find(tags=["conversation-source"])] == [
        f"{RAW}-other/chat.md",
        f"{RAW}/chat.md",
        f"{RAW}/deep/sub/chat2.md",
    ]
    # Outside the listed dir: sections still read.
    assert idx._files[f"{RAW}-other/chat.md"]["sections"] == ["Kept"]
    assert idx._files["notes/live.md"]["sections"] == ["Body"]
    assert idx._frontmatter_only_count == 2
    [row] = [r for r in syslog.rows if r[1] == "vault_index"]
    assert row[2].endswith("; 2 in frontmatter-only dirs")


def test_body_past_the_head_is_never_read(tmp_path):
    # A byte that is not UTF-8, past the head: a full read_text raises and the
    # note would not be indexed at all. Indexed means the body was not read.
    _contract(tmp_path)
    data = _md(["tags:", "  - t"], "\n" + "x" * (HEAD + 100)) + b"\xff\xfe\n## Late\n"
    _note(tmp_path, f"{RAW}/big.md", data)
    idx, _ = _started(tmp_path)
    assert idx._files[f"{RAW}/big.md"]["tags"] == ["t"]


def test_frontmatter_longer_than_the_head_falls_back_to_a_full_read(tmp_path):
    _contract(tmp_path)
    long_value = "y" * (HEAD + 500)
    _note(tmp_path, f"{RAW}/long.md", _md([f"blob: {long_value}", "after: 1", "tags:", "  - t"], "\n## S\n"))
    idx, _ = _started(tmp_path)
    e = idx._files[f"{RAW}/long.md"]
    assert "after" in e["properties"]  # the key past the head was parsed
    assert e["properties"]["blob"] == long_value
    assert e["tags"] == ["t"]
    assert e["sections"] == []


def test_character_cut_at_the_head_boundary_is_fine(tmp_path):
    _contract(tmp_path)
    head = _md(["tags:", "  - t"], "\n")
    pad = b"a" * (HEAD - len(head) - 1)
    _note(tmp_path, f"{RAW}/cjk.md", head + pad + "时间线".encode("utf-8"))  # 3-byte chars straddle
    idx, _ = _started(tmp_path)
    assert idx._files[f"{RAW}/cjk.md"]["tags"] == ["t"]


@pytest.mark.parametrize(
    "data",
    [
        _md(["title: crlf", "tags:", "  - a", "  - b"], "\n## X\n").replace(b"\n", b"\r\n"),
        _md(["title: cr", "tags:", "  - a"], "\n").replace(b"\n", b"\r"),
        "﻿---\ntitle: bom\n---\n".encode("utf-8"),
        b"no frontmatter at all\n## Heading\n",
        b"---\ntitle: never closed\ntags:\n  - a\n",
        _md(["title: \"A---B\"", "count: 3", "flag: true", "tags: x, y"]),
        b"",
    ],
    ids=["crlf", "lone-cr", "bom", "no-fm", "unclosed-short", "values", "empty"],
)
def test_head_read_metadata_matches_a_full_read(tmp_path, data):
    _note(tmp_path, f"{RAW}/n.md", data)
    full = VaultIndex.__new__(VaultIndex)
    full._vault = tmp_path
    full._skipped_blocking = 0
    head = VaultIndex.__new__(VaultIndex)
    head._vault = tmp_path
    head._skipped_blocking = 0
    head._frontmatter_only_dirs = (RAW,)
    a = full._build_entry(f"{RAW}/n.md", tmp_path / RAW / "n.md")
    b = head._build_entry(f"{RAW}/n.md", tmp_path / RAW / "n.md")
    assert a is not None and b is not None
    assert b["sections"] == []
    a.pop("sections")
    b.pop("sections")
    assert a == b


def test_note_written_after_boot_is_frontmatter_only_too(tmp_path):
    idx, _ = _started(_vault(tmp_path))
    _note(tmp_path, f"{RAW}/later.md", _md(["tags:", "  - t"], "\n## S\n"))
    idx.index_file(f"{RAW}/later.md")  # write / vault:changed path
    assert idx._files[f"{RAW}/later.md"]["tags"] == ["t"]
    assert idx._files[f"{RAW}/later.md"]["sections"] == []


def test_without_the_list_everything_is_read_in_full(tmp_path):
    _note(tmp_path, f"{RAW}/chat.md", _md(["tags:", "  - t"], "\n## Turn\n"))
    idx, syslog = _started(tmp_path)
    assert idx._files[f"{RAW}/chat.md"]["sections"] == ["Turn"]
    assert "frontmatter-only" not in [r for r in syslog.rows if r[1] == "vault_index"][0][2]


def test_bad_list_warns_and_reads_in_full(tmp_path):
    _contract(tmp_path, '[index]\nfrontmatter_only = "Archive/originals"\n')
    _note(tmp_path, f"{RAW}/chat.md", _md(["tags:", "  - t"], "\n## Turn\n"))
    idx, syslog = _started(tmp_path)
    assert idx._files[f"{RAW}/chat.md"]["sections"] == ["Turn"]
    warns = [r for r in syslog.rows if r[0] == "warn" and r[1] == "vault_index"]
    assert len(warns) == 1 and "frontmatter_only" in warns[0][2]


# ── the scanner's generated contract carries the section ─────────────


def test_generated_contract_has_an_empty_index_section(tmp_path):
    import importlib.util
    import sys
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "check_vault_structure.py"
    spec = importlib.util.spec_from_file_location("check_vault_structure_t", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    target = tmp_path / STRUCTURE_CONTRACT_REL
    mod.write_contract(target, mod.default_contract())
    text = target.read_text(encoding="utf-8")
    assert "[index]\nfrontmatter_only = []\n" in text
    assert load_index_dirs(tmp_path) == ((), (), None)


# ── only the head is read ─────────────────────────────────────────────


def test_only_one_head_sized_read_and_no_full_read(tmp_path, monkeypatch):
    from pathlib import Path

    _contract(tmp_path)
    data = _md(["title: t", "tags:", "  - t"], "\n" + "x" * (HEAD * 4) + "\n## Late\n")
    _note(tmp_path, f"{RAW}/big.md", data)
    target = (tmp_path / RAW / "big.md").resolve()
    returned = []
    real_open = open

    class _Counting:
        def __init__(self, fh):
            self._fh = fh

        def read(self, *a):
            out = self._fh.read(*a)
            returned.append(len(out))
            return out

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._fh.close()

    def spy_open(path, *a, **k):
        fh = real_open(path, *a, **k)
        return _Counting(fh) if Path(path).resolve() == target else fh

    real_read_text = Path.read_text

    def no_full_read(self, *a, **k):
        assert self.resolve() != target, "the body of a frontmatter-only note was read"
        return real_read_text(self, *a, **k)

    monkeypatch.setattr(vi_mod, "open", spy_open, raising=False)
    monkeypatch.setattr(Path, "read_text", no_full_read)
    idx, _ = _started(tmp_path)
    assert idx._files[f"{RAW}/big.md"]["tags"] == ["t"]
    assert returned == [HEAD]


# ── parity with a full read where the head really cuts the file ──────


def _parity(tmp_path, data: bytes):
    _note(tmp_path, f"{RAW}/n.md", data)
    full = VaultIndex.__new__(VaultIndex)
    full._vault = tmp_path
    full._skipped_blocking = 0
    head = VaultIndex.__new__(VaultIndex)
    head._vault = tmp_path
    head._skipped_blocking = 0
    head._frontmatter_only_dirs = (RAW,)
    a = full._build_entry(f"{RAW}/n.md", tmp_path / RAW / "n.md")
    b = head._build_entry(f"{RAW}/n.md", tmp_path / RAW / "n.md")
    if a is None:
        assert b is None
        return None
    assert b is not None and b["sections"] == []
    a.pop("sections")
    b.pop("sections")
    assert a == b
    return a


def _padded_fm(after: bytes, at: int) -> bytes:
    """A frontmatter whose `pad:` value is sized so `after` starts at byte `at`."""
    start = b"---\ntitle: t\npad: "
    return start + b"p" * (at - len(start) - 1) + b"\n" + after


def test_parity_crlf_split_at_the_cut(tmp_path):
    fm = b"---\r\ntitle: crlf\r\ntags:\r\n  - a\r\n---\r\n"
    body = b"b" * (HEAD - len(fm) - 1) + b"\r\n## X\r\n" + b"y" * 100
    assert len(fm + body) > HEAD and (fm + body)[HEAD - 1 : HEAD + 1] == b"\r\n"
    assert _parity(tmp_path, fm + body)["tags"] == ["a"]


def test_parity_closing_line_ends_exactly_at_the_cut(tmp_path):
    data = _padded_fm(b"---\n## body\n" + b"z" * 100, HEAD - 3)
    assert data[HEAD - 3 : HEAD] == b"---"
    assert _parity(tmp_path, data)["properties"]["title"] == "t"


def test_parity_partial_dash_line_at_the_cut_is_not_a_close(tmp_path):
    # "----" starts 3 bytes before the cut: the head sees a bare "---".
    data = _padded_fm(b"----\nkey: v\n---\n", HEAD - 3)
    assert data[HEAD - 3 : HEAD] == b"---"
    assert _parity(tmp_path, data)["properties"]["key"] == "v"


def test_parity_file_of_exactly_head_size(tmp_path):
    data = _padded_fm(b"---\n", HEAD - 4)
    assert len(data) == HEAD
    assert _parity(tmp_path, data)["properties"]["title"] == "t"


@pytest.mark.parametrize(
    "data",
    [b"---\ntags:\n  - a\n---\nbad \xff byte\n", b"---\ntags:\n  - a\n---\ncut \xe6\x97"],
    ids=["bad-byte", "cut-char-at-eof"],
)
def test_parity_whole_file_with_bad_utf8_is_refused_like_a_full_read(tmp_path, data):
    assert _parity(tmp_path, data) is None


# ── the agent tool says "not indexed", not "no sections" ─────────────


def test_agent_tool_reports_sections_not_indexed(tmp_path):
    from emptyos.sdk.agent_tools.vault_query import VaultQueryTool

    idx, _ = _started(_vault(tmp_path))

    class _App:
        kernel = types.SimpleNamespace(
            services=types.SimpleNamespace(get_optional=lambda name: idx)
        )

        def vault_sections(self, path):
            entry = idx._files.get(path)
            return list(entry.get("sections", [])) if entry else []

    tool = VaultQueryTool()
    listed = asyncio.run(tool._op_sections(_App(), {"path": f"{RAW}/chat.md"}))
    assert "not indexed" in listed.content
    assert listed.display == {"sections": [], "sections_indexed": False}
    _note(tmp_path, "notes/plain.md", b"no headings\n")
    idx.index_file("notes/plain.md")
    plain = asyncio.run(tool._op_sections(_App(), {"path": "notes/plain.md"}))
    assert plain.content == "No sections found in: notes/plain.md"


def test_count_includes_only_notes_actually_indexed(tmp_path):
    _vault(tmp_path)
    _note(tmp_path, f"{RAW}/broken.md", b"---\ntags:\n  - a\n---\nbad \xff\n")  # refused
    idx, syslog = _started(tmp_path)
    assert f"{RAW}/broken.md" not in idx._files
    assert idx._frontmatter_only_count == 2
