"""Shared test fixtures for gowiki tests."""
from __future__ import annotations
import pytest
from pathlib import Path
import tempfile
import shutil

@pytest.fixture
def tmp_project(tmp_path: Path) -> Path:
    """Create a minimal gowiki project in a temp directory."""
    # Create directory structure
    for d in [
        "wiki/papers", "wiki/concepts", "wiki/topics", "wiki/methods",
        "wiki/people", "wiki/foundations", "wiki/Summary", "wiki/graph",
        "wiki/ideas", "raw/papers", "raw/notes", "raw/web",
        "raw/discovered", "raw/tmp",
    ]:
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
    
    # Create wiki/index.md and wiki/log.md
    (tmp_path / "wiki/index.md").write_text("# Wiki Index\n")
    (tmp_path / "wiki/log.md").write_text("# Wiki Log\n")
    
    # Copy runtime/ from actual project
    actual_project = Path(__file__).parent.parent
    runtime_src = actual_project / "runtime"
    if runtime_src.exists():
        shutil.copytree(runtime_src, tmp_path / "runtime")
    
    # Create minimal .env
    (tmp_path / ".env").write_text(
        "LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai\n"
        "LLM_API_KEY=test-key\n"
        "LLM_MODEL=gemini-2.0-flash\n"
    )
    
    return tmp_path


@pytest.fixture
def sample_paper_dict() -> dict:
    return {
        "title": "Attention Is All You Need",
        "abstract": "The dominant sequence transduction models are based on complex recurrent or convolutional neural networks...",
        "authors": ["Ashish Vaswani", "Noam Shazeer"],
        "arxiv_id": "1706.03762",
        "arxiv_url": "https://arxiv.org/abs/1706.03762",
        "year": 2017,
        "category": "cs.CL",
    }
