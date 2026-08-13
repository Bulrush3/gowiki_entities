"""Tests for tools/fetch_arxiv.py."""
from __future__ import annotations
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent / "src" / "gowiki" / "tools"))

import pytest
from fetch_arxiv import extract_id


def test_extract_id_basic():
    assert extract_id("https://arxiv.org/abs/2106.09685") == "2106.09685"


def test_extract_id_versioned():
    assert extract_id("https://arxiv.org/abs/2106.09685v2") == "2106.09685"


def test_extract_id_empty():
    assert extract_id("") == ""


def test_extract_id_no_version():
    url = "https://arxiv.org/abs/1706.03762"
    assert extract_id(url) == "1706.03762"
