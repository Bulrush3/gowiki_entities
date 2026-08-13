"""Tests for agent/safe_write.py."""
from __future__ import annotations
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import pytest
from gowiki.agent.safe_write import write_page, append_log, clear_audit, get_audit


@pytest.fixture(autouse=True)
def fresh_audit():
    clear_audit()
    yield
    clear_audit()


def test_write_page_creates_file(tmp_path):
    path = tmp_path / "wiki" / "papers" / "test-paper.md"
    rec = write_page(path, "# Test", project_root=tmp_path)
    assert rec.action == "create"
    assert path.exists()
    assert path.read_text() == "# Test"


def test_write_page_user_owned_skipped(tmp_path):
    path = tmp_path / "raw" / "papers" / "myfile.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = write_page(path, "content", project_root=tmp_path)
    assert rec.action == "skip"
    assert not path.exists()


def test_write_page_dry_run(tmp_path):
    path = tmp_path / "wiki" / "concepts" / "foo.md"
    rec = write_page(path, "# Foo", project_root=tmp_path, dry_run=True)
    assert rec.action == "create"  # logged as create
    assert not path.exists()  # but not actually written


def test_append_log(tmp_path):
    wiki_root = tmp_path / "wiki"
    wiki_root.mkdir()
    (wiki_root / "log.md").write_text("# Log\n")
    append_log(wiki_root, "test", "test entry")
    content = (wiki_root / "log.md").read_text()
    assert "test" in content
    assert "test entry" in content


def test_audit_trail(tmp_path):
    path = tmp_path / "wiki" / "papers" / "paper.md"
    write_page(path, "# Paper", project_root=tmp_path)
    audit = get_audit()
    assert len(audit) == 1
    assert audit[0].action == "create"
