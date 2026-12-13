import json
import unittest

from gis_load import DATES, field, statistics, summarize, validate


class LoadTest(unittest.TestCase):
    def test_nearest_rank(self):
        self.assertEqual(statistics(list(range(100, 0, -1)))["p95_ms"], 95)
        self.assertEqual(statistics([4])["p99_ms"], 4)

    def test_per_route_and_global_gates(self):
        good = [("history", 5, "")] * 1000
        self.assertTrue(summarize(good, 10)["passed"])
        self.assertFalse(summarize(good, 11)["passed"])
        self.assertFalse(summarize(good + [("write", 501, "")], 10)["passed"])
        self.assertFalse(summarize(good + [("write", 1, "http_500")], 10)["passed"])
        self.assertFalse(summarize(good + [("history", 1001, "")] * 12, 10)["passed"])

    def test_history_checks_exact_dates_and_next_cursor(self):
        key = field(0, 2)
        rows = [
            {
                "entity_ref": "field:" + key,
                "metric": "ndvi",
                "source_ref": f"sensor-{i % 4}",
                "t": DATES[1 + i // 4],
            }
            for i in range(128)
        ]
        page = {
            "items": rows,
            "next_cursor": json.dumps([DATES[32], "ndvi", "sensor-3"]),
        }
        validate("history", 0, key, 200, page, 1)
        with self.assertRaises(ValueError):
            validate("history", 0, key, 200, page, 0)
        rows[4] = rows[0]
        with self.assertRaises(ValueError):
            validate("history", 0, key, 200, page, 1)

    def test_wrong_organization_fails_even_when_http_ok(self):
        with self.assertRaises(ValueError):
            validate(
                "spatial",
                0,
                field(0, 1),
                200,
                {"ids": [field(1, n) for n in range(64)]},
            )
        with self.assertRaises(ValueError):
            validate("denied", 0, field(0, 1), 200, {})
        validate("denied", 0, field(0, 1), 404, None)


if __name__ == "__main__":
    unittest.main()
