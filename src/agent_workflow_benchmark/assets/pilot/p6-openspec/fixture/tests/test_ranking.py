from __future__ import annotations

import unittest

from priority_rules.ranking import rank, validate_items


class RankingTests(unittest.TestCase):
    def test_orders_by_descending_score(self) -> None:
        items = [
            {"id": "a", "score": 1},
            {"id": "b", "score": 3},
            {"id": "c", "score": 2},
        ]
        self.assertEqual([item["id"] for item in rank(items)], ["b", "c", "a"])

    def test_rejects_duplicate_ids(self) -> None:
        with self.assertRaises(ValueError):
            validate_items([{"id": "a", "score": 1}, {"id": "a", "score": 2}])

    def test_rejects_unknown_status(self) -> None:
        with self.assertRaises(ValueError):
            validate_items([{"id": "a", "score": 1, "status": "unknown"}])

    def test_limit(self) -> None:
        items = [{"id": str(index), "score": index} for index in range(5)]
        self.assertEqual([item["id"] for item in rank(items, limit=2)], ["4", "3"])


if __name__ == "__main__":
    unittest.main()
