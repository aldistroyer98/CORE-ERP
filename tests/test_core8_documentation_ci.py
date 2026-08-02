from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _read(relative_path: str) -> str:
    return (PROJECT_ROOT / relative_path).read_text(encoding="utf-8")


def test_ci_uses_node_24_generation_actions_and_keeps_core8_checks():
    workflow = _read(".github/workflows/ci.yml")

    assert "actions/checkout@v5" in workflow
    assert "actions/setup-python@v6" in workflow
    assert "verify_fulfillment_integrity" in workflow
    assert "test_fulfillment_concurrency.py" in workflow


def test_current_documentation_distinguishes_core8_from_historical_scope():
    documents = {
        path: _read(path)
        for path in (
            "README.md",
            "docs/BRIEF.md",
            "docs/ROADMAP.md",
            "docs/FLOWS.md",
            "docs/DECISIONS.md",
        )
    }
    combined = "\n".join(documents.values())

    assert "CORE8 implementará picking" not in combined
    assert "CORE8 será responsable de\npicking y despacho" not in combined
    assert "CORE8 deberá consumir reserva y físico" not in combined
    assert "No existen todavía picking, despacho" not in combined
    assert "WarehouseUserAccess" in combined
    assert "ReservationConsumption" in combined
    assert "ADR-013" in documents["docs/DECISIONS.md"]
