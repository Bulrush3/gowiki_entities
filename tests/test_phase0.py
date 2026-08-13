"""Tests for Phase 0 CLI commands."""
from __future__ import annotations
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import pytest


def test_bootstrap_creates_dirs(tmp_path):
    """bootstrap_cmd should create all required wiki/ and raw/ subdirs."""
    from gowiki.commands.phase0 import bootstrap_cmd
    bootstrap_cmd(tmp_path)
    
    from runtime.loader import ENTITY_DIRS
    required_wiki = [*ENTITY_DIRS, "graph"]
    required_raw = ["documents", "notes", "web", "discovered", "tmp"]
    
    for d in required_wiki:
        assert (tmp_path / "wiki" / d).is_dir(), f"wiki/{d} missing"
    for d in required_raw:
        assert (tmp_path / "raw" / d).is_dir(), f"raw/{d} missing"
    
    assert (tmp_path / "wiki" / "index.md").exists()
    assert (tmp_path / "wiki" / "log.md").exists()


def test_bootstrap_is_idempotent(tmp_path):
    """bootstrap_cmd should be safe to run twice."""
    from gowiki.commands.phase0 import bootstrap_cmd
    bootstrap_cmd(tmp_path)
    bootstrap_cmd(tmp_path)  # should not raise


def test_check_env_runs(tmp_path):
    """check_env_cmd should not raise on empty directory."""
    (tmp_path / ".env").write_text("LLM_BASE_URL=\nLLM_API_KEY=\n")
    from gowiki.commands.phase0 import check_env_cmd
    check_env_cmd(tmp_path)  # should not raise
