"""Тесты загрузчика схемы — сущностная модель базы знаний ЦК PM."""
from __future__ import annotations
import sys
from pathlib import Path

# Add runtime to sys.path
sys.path.insert(0, str(Path(__file__).parent.parent))

from runtime.loader import (
    ENTITIES, EDGES, XREF, REQUIRED_FIELDS,
    VALID_EDGE_TYPES, ENTITY_DIRS, edge_is_symmetric, edge_requires_confidence,
    edge_types_matching,
)


# ---------------------------------------------------------------------------
# Сущности
# ---------------------------------------------------------------------------

def test_report_layer_entities_loaded():
    """Слой отчётов — вытаскивается из шаблона PM-отчёта."""
    for kind in ("documents", "studies", "processes",
                 "data_sources", "tools", "findings"):
        assert kind in ENTITIES, kind


def test_reference_layer_entities_loaded():
    """Справочный слой — глоссарий, методологии, онтология."""
    for kind in ("terms", "inefficiency_types", "methods",
                 "methodologies", "topics"):
        assert kind in ENTITIES, kind


def test_studies_required_fields():
    """Исследование обязано указывать процесс — иначе граф не собирается."""
    required = REQUIRED_FIELDS.get("studies", [])
    assert "title" in required
    assert "process" in required


def test_findings_link_to_study_and_types():
    """Находка привязана к исследованию и классифицируется по типам."""
    fields = ENTITIES["findings"]["fields"]
    assert fields["study"]["to"] == "studies"
    assert fields["inefficiency_types"]["to"] == "inefficiency_types"


def test_paper_model_is_gone():
    """Сущности исходного научного форка не должны остаться в схеме."""
    for kind in ("papers", "concepts", "foundations", "people", "ideas"):
        assert kind not in ENTITIES, f"{kind} осталась от старой модели"


# ---------------------------------------------------------------------------
# Связи
# ---------------------------------------------------------------------------

def test_edges_loaded():
    for edge in ("investigates", "reveals", "uses_data_source",
                 "uses_tool", "classified_as", "cites"):
        assert edge in EDGES, edge


def test_symmetric_edges():
    assert edge_is_symmetric("similar_to") is True
    assert edge_is_symmetric("investigates") is False


def test_parsed_edges_do_not_require_confidence():
    """Связи из шаблона отчёта читаются, а не выводятся — обоснование не нужно."""
    for edge in edge_types_matching(workflow="parse"):
        assert edge_requires_confidence(edge) is False, edge


def test_inferred_edges_require_confidence():
    """Связи, предложенные моделью, обязаны нести confidence и evidence."""
    for edge in edge_types_matching(workflow="llm"):
        assert edge_requires_confidence(edge) is True, edge
        attrs = EDGES[edge]["attributes"]
        assert attrs["evidence"].get("required") is True, edge


def test_classified_as_bridges_the_two_layers():
    """Мост «находка → тип неэффективности» — ключевая связь модели."""
    spec = EDGES["classified_as"]["endpoints"]
    assert spec["from"] == "findings"
    assert spec["to"] == "inefficiency_types"


def test_no_legacy_edge_types():
    """Legacy-типы старой модели больше не проходят валидацию."""
    assert "extends" not in VALID_EDGE_TYPES
    assert "supersedes" not in VALID_EDGE_TYPES
    assert "builds_on" not in VALID_EDGE_TYPES


def test_every_edge_endpoint_is_a_known_entity():
    """Опечатка в endpoints молча отключила бы проверку концов связи."""
    known = set(ENTITY_DIRS) | {"*"}
    for edge_type, spec in EDGES.items():
        for side in ("from", "to"):
            kind = spec["endpoints"][side]
            assert kind in known, f"{edge_type}.{side} -> неизвестный вид {kind!r}"


# ---------------------------------------------------------------------------
# Прочее
# ---------------------------------------------------------------------------

def test_xref_rules():
    rules = XREF.get("rules", [])
    assert len(rules) > 0
    assert "terms" in XREF.get("terminal_targets", [])


def test_xref_rules_reference_known_entities():
    known = set(ENTITY_DIRS)
    for rule in XREF["rules"]:
        assert rule["forward"]["kind"] in known, rule
        assert rule["forward"]["target"] in known, rule
        assert rule["reverse"]["kind"] in known, rule


def test_entity_dirs():
    assert "documents" in ENTITY_DIRS
    assert "findings" in ENTITY_DIRS


def test_citation_edge_type_registry():
    from runtime.loader import CITATION_EDGE_TYPES
    assert "cites" in CITATION_EDGE_TYPES
