"""The memory-rot scanner's INDEX half: what counts as indexed.

The memory index is a tree — ``MEMORY.md`` links to topic sub-indexes
(``MEMORY-dev.md``, ``MEMORY-media.md``, ...) that hold most of the pointers.
The scanner once knew only ``MEMORY.md`` and ``MEMORY-archive.md``, so it
reported 138 un-indexed files where 15 were real (measured 2026-11-14) and
scanned the sub-indexes as if they were fact files. Every case builds a small
memory directory on disk; nothing here reads the real one.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
_spec = importlib.util.spec_from_file_location(
    "check_memory_rot", ROOT / "scripts" / "check_memory_rot.py"
)
cmr = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = cmr      # its dataclasses look the module up by name
_spec.loader.exec_module(cmr)


def _fact(mem: Path, name: str, body: str = "A fact.") -> None:
    (mem / name).write_text(f"---\nname: {name[:-3]}\n---\n\n{body}\n", encoding="utf-8")


def _mem(tmp_path: Path, files: dict[str, str], facts=()) -> Path:
    mem = tmp_path / "memory"
    mem.mkdir()
    for name, text in files.items():
        (mem / name).write_text(text, encoding="utf-8")
    for f in facts:
        _fact(mem, f)
    return mem


def _orphans(rep) -> dict[str, str]:
    return {f.file: f.detail for f in rep.findings if f.cls == "index-orphan"}


def _dead(rep) -> set[tuple[str, str]]:
    return {(f.file, f.detail) for f in rep.findings if f.cls == "index-dead-pointer"}


@pytest.mark.parametrize("name, expected", [
    ("MEMORY.md", True), ("MEMORY-archive.md", True), ("MEMORY-dev.md", True),
    ("MEMORY-engineering.md", True),
    ("feedback_memory_index.md", False), ("project_x.md", False),
    ("MEMORYX.md", False), ("MEMORY-dev.txt", False), ("memory.md", False),
])
def test_is_index_name(name, expected):
    assert cmr.is_index_name(name) is expected


def test_a_file_listed_in_a_sub_index_is_indexed(tmp_path):
    """The defect: only MEMORY.md and the archive were read."""
    mem = _mem(tmp_path, {
        "MEMORY.md": "- [dev](MEMORY-dev.md)\n- [a](feedback_a.md)\n",
        "MEMORY-dev.md": "# Dev\n\n- [b](feedback_b.md) · [c](reference_c.md)\n",
    }, facts=["feedback_a.md", "feedback_b.md", "reference_c.md", "project_lost.md"])
    rep = cmr.scan(mem)
    assert set(_orphans(rep)) == {"project_lost.md"}
    assert rep.n_files == 4          # the two index files are not counted as facts


def test_a_sub_index_reached_through_another_sub_index_counts(tmp_path):
    """MEMORY.md -> ventures -> media: the real shape of the media index."""
    mem = _mem(tmp_path, {
        "MEMORY.md": "- [v](MEMORY-ventures.md)\n",
        "MEMORY-ventures.md": "- [m](MEMORY-media.md)\n",
        "MEMORY-media.md": "- [x](feedback_mv_x.md)\n",
    }, facts=["feedback_mv_x.md"])
    assert _orphans(cmr.scan(mem)) == {}


def test_a_sub_index_nothing_links_to_is_reported_and_its_pointers_do_not_count(tmp_path):
    """A pointer a session can never follow is not an index entry."""
    mem = _mem(tmp_path, {
        "MEMORY.md": "- [a](feedback_a.md)\n",
        "MEMORY-island.md": "- [b](feedback_b.md)\n",
    }, facts=["feedback_a.md", "feedback_b.md"])
    orphans = _orphans(cmr.scan(mem))
    assert set(orphans) == {"MEMORY-island.md", "feedback_b.md"}
    assert "not linked from MEMORY.md" in orphans["MEMORY-island.md"]


def test_index_files_that_link_each_other_in_a_loop_terminate(tmp_path):
    mem = _mem(tmp_path, {
        "MEMORY.md": "- [a](MEMORY-a.md)\n",
        "MEMORY-a.md": "- [b](MEMORY-b.md) · [root](MEMORY.md)\n",
        "MEMORY-b.md": "- [a](MEMORY-a.md) · [f](feedback_f.md)\n",
    }, facts=["feedback_f.md"])
    rep = cmr.scan(mem)
    assert _orphans(rep) == {}
    # Each index is visited once. Without the "already seen" check the walk
    # never ends; a version of that fault with a ceiling on it still gives the
    # right orphans, and is caught only by the repeats it leaves in this list.
    assert rep.indexes == ["MEMORY.md", "MEMORY-a.md", "MEMORY-b.md"]


def test_the_report_names_the_index_files_it_read(tmp_path):
    """A scanner that silently skipped the sub-indexes looked exactly like one
    that read them. Now the report says which it followed."""
    mem = _mem(tmp_path, {
        "MEMORY.md": "- [v](MEMORY-ventures.md)\n",
        "MEMORY-ventures.md": "- [m](MEMORY-media.md)\n",
        "MEMORY-media.md": "",
        "MEMORY-island.md": "",
    })
    assert cmr.scan(mem).indexes == ["MEMORY.md", "MEMORY-ventures.md", "MEMORY-media.md"]


def test_without_a_root_index_nothing_is_indexed(tmp_path):
    mem = _mem(tmp_path, {"MEMORY-dev.md": "- [a](feedback_a.md)\n"}, facts=["feedback_a.md"])
    assert set(_orphans(cmr.scan(mem))) == {"MEMORY.md", "MEMORY-dev.md", "feedback_a.md"}


def test_a_dead_pointer_is_found_in_any_index_file(tmp_path):
    """A missing target is high-severity wherever the pointer sits — including
    a sub-index, which the scanner used to skip, and an unreachable one."""
    mem = _mem(tmp_path, {
        "MEMORY.md": "- [dev](MEMORY-dev.md)\n- [gone](feedback_gone_root.md)\n",
        "MEMORY-dev.md": "- [gone](feedback_gone_dev.md)\n",
        "MEMORY-island.md": "- [gone](feedback_gone_island.md)\n",
    })
    rep = cmr.scan(mem)
    assert _dead(rep) == {
        ("MEMORY.md", "-> feedback_gone_root.md (missing)"),
        ("MEMORY-dev.md", "-> feedback_gone_dev.md (missing)"),
        ("MEMORY-island.md", "-> feedback_gone_island.md (missing)"),
    }
    assert rep.high == 3             # each one counts toward the exit code


@pytest.mark.parametrize("link", [
    "[d](./MEMORY-dev.md)",                 # a relative prefix
    "[d](MEMORY-dev.md#top)",               # an anchor
    "[d](<MEMORY-dev.md>)",                 # angle brackets
    '[d](MEMORY-dev.md "the dev index")',   # a title
    "[d]( MEMORY-dev.md )",                 # padding
    "[d](memory-dev.md)",                   # case, as a case-insensitive disk resolves it
])
def test_a_sub_index_link_is_followed_however_it_is_spelled(tmp_path, link):
    """A link the scanner failed to read detached the whole sub-index with no
    dead pointer to explain it: the file exists, it just was never followed."""
    mem = _mem(tmp_path, {
        "MEMORY.md": f"- {link}\n",
        "MEMORY-dev.md": "- [a](feedback_a.md) · [b](./feedback%5Fb.md#x)\n",
    }, facts=["feedback_a.md", "feedback_b.md"])
    rep = cmr.scan(mem)
    assert rep.indexes == ["MEMORY.md", "MEMORY-dev.md"]
    assert _orphans(rep) == {} and _dead(rep) == set()


def test_the_cause_is_listed_before_the_files_it_strands(tmp_path):
    """The report prints only the first 40 of a class. One unlinked sub-index
    with 60 pointers must not push its own line past the cut."""
    facts = [f"feedback_{i:02d}.md" for i in range(60)]
    mem = _mem(tmp_path, {
        "MEMORY.md": "",
        "MEMORY-island.md": "".join(f"- [x]({f})\n" for f in facts),
    }, facts=facts)
    orphans = [f for f in cmr.scan(mem).findings if f.cls == "index-orphan"]
    assert len(orphans) == 61
    assert orphans[0].file == "MEMORY-island.md"
    assert orphans[1].detail == "no pointer in any index reachable from MEMORY.md"


def test_a_missing_root_index_is_named_as_the_cause(tmp_path):
    mem = _mem(tmp_path, {"MEMORY-dev.md": "- [a](feedback_a.md)\n"}, facts=["feedback_a.md"])
    first = [f for f in cmr.scan(mem).findings if f.cls == "index-orphan"][0]
    assert first.file == "MEMORY.md" and "missing or unreadable" in first.detail


def test_main_reports_the_indexes_and_exits_with_the_high_count(tmp_path, capsys):
    import json

    mem = _mem(tmp_path, {
        "MEMORY.md": "- [dev](MEMORY-dev.md)\n- [gone](feedback_gone.md)\n",
        "MEMORY-dev.md": "- [a](feedback_a.md)\n",
        "MEMORY-island.md": "",
    }, facts=["feedback_a.md"])
    assert cmr.main(["--mem-dir", str(mem), "--json"]) == 1     # one dead pointer
    out = json.loads(capsys.readouterr().out)
    assert out["indexes"] == ["MEMORY.md", "MEMORY-dev.md"]
    assert (out["n_index_files"], out["n_files"], out["high"]) == (3, 1, 1)
    assert cmr.main(["--mem-dir", str(mem)]) == 1
    text = capsys.readouterr().out
    assert "2 of 3 index file(s) reached, starting at MEMORY.md: MEMORY.md, MEMORY-dev.md" in text
    assert "fix the index file named" in text


def test_exit_status_cannot_wrap_to_zero(tmp_path, capsys):
    """An exit status is one byte: 256 dead pointers must not read as clean."""
    mem = _mem(tmp_path, {
        "MEMORY.md": "".join(f"- [x](feedback_gone_{i}.md)\n" for i in range(256)),
    })
    assert cmr.scan(mem).high == 256
    assert cmr.main(["--mem-dir", str(mem), "--json"]) == 255
    capsys.readouterr()


def test_an_index_that_opens_with_a_rule_keeps_its_line_numbers(tmp_path):
    """An index file is never frontmatter-parsed, so a leading `---` block is
    just three more lines to count."""
    mem = _mem(tmp_path, {
        "MEMORY.md": "- [dev](MEMORY-dev.md)\n",
        "MEMORY-dev.md": "---\ntitle: dev\n---\n- `scripts/no_such_file_xyz.py`\n",
    })
    found = {(f.cls, f.file, f.line) for f in cmr.scan(mem).findings}
    assert ("dead-anchor", "MEMORY-dev.md", 4) in found


def test_a_sub_index_is_scanned_as_an_index_not_as_a_fact(tmp_path):
    """A sub-index is not frontmatter-parsed and its [[wikilinks]] are not
    judged (an index line may name a memory that is yet to be written); its
    dead code anchors are still reported, against the right line."""
    mem = _mem(tmp_path, {
        "MEMORY.md": "- [dev](MEMORY-dev.md)\n",
        "MEMORY-dev.md": "# Dev\n\n- see `scripts/no_such_file_xyz.py` and [[some-forward-link]]\n",
    })
    rep = cmr.scan(mem)
    found = {(f.cls, f.file, f.line) for f in rep.findings}
    assert ("dead-anchor", "MEMORY-dev.md", 3) in found
    assert not any(f.cls == "dangling-link" for f in rep.findings)
    assert rep.n_files == 0
