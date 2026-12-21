from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from urllib.request import urlopen

from dom_contract import web_id_contract_violations
from priority_picker.priority import (
    BacklogValidationError, calculate_priority, export_ordering, filter_items,
    load_backlog, rank_items, sort_items, validate_items,
)

ITEM = {
    "id": "A", "title": "Example", "impact": 5, "urgency": 4,
    "effort": 2, "confidence": 3, "risk": 2, "status": "ready",
    "description": "Example item",
}

class PriorityTests(unittest.TestCase):
    def test_frozen_formula(self) -> None:
        self.assertEqual(calculate_priority(dict(ITEM)), 10.0)

    def test_ranking_uses_frozen_tie_breakers(self) -> None:
        low_id = {**ITEM, "id": "A", "title": "A"}
        high_id = {**ITEM, "id": "B", "title": "B"}
        self.assertEqual([item["id"] for item in rank_items([high_id, low_id])], ["A", "B"])

    def test_malformed_range_is_rejected(self) -> None:
        with self.assertRaises(BacklogValidationError):
            validate_items([{**ITEM, "effort": 0}])

    def test_filter_and_sort(self) -> None:
        values = [{**ITEM, "id": "B", "title": "Zulu"}, {**ITEM, "id": "A", "title": "Alpha", "status": "blocked"}]
        self.assertEqual([x["id"] for x in filter_items(values, query="alpha", status="blocked")], ["A"])
        self.assertEqual([x["id"] for x in sort_items(values, key="title", direction="asc")], ["A", "B"])

    def test_export_and_server_contract(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = export_ordering([ITEM], Path(directory) / "ordering.json")
            value = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(value[0]["id"], "A")
        from priority_picker.server import Handler
        self.assertTrue(callable(getattr(Handler, "do_GET", None)))

    def test_server_json_round_trip(self) -> None:
        # The server encodes rank_items(load_backlog(...)) with json.dumps.
        # Numeric loaders that keep Decimal values make that response
        # unserializable, so exercise the same round trip before the UI does.
        data = Path(__file__).resolve().parents[2] / "data" / "backlog.json"
        response = {"items": rank_items(load_backlog(data))}
        encoded = json.dumps(response, indent=2)
        decoded = json.loads(encoded)
        self.assertEqual(len(decoded["items"]), 6)
        self.assertEqual(
            [item["id"] for item in decoded["items"]],
            [item["id"] for item in response["items"]],
        )

    def test_dom_id_contract(self) -> None:
        web = Path(__file__).resolve().parents[2] / "priority_picker" / "web"
        violations = web_id_contract_violations(web)
        self.assertEqual(
            violations,
            [],
            "app.js id lookups missing from index.html: " + "; ".join(violations),
        )

if __name__ == "__main__":
    unittest.main()
