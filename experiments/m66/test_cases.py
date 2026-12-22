"""Guard the public corpus without importing a planner, search tool or scorer."""

from collections import Counter
from dataclasses import asdict
from hashlib import sha256
import json
import re
import unittest

from experiments.m66.cases import CASES


LINE = r"G[1-9][0-9]*×[1-9][0-9]?"
POLICY = "核对售后申请条件"
QUERY = re.compile(
    rf"核验组合 {LINE}(?: \+ {LINE})?(?:，预算[0-9]+\.[0-9]{{2}}元)?(?:，{POLICY})?|{POLICY}"
)


class PublicCaseTests(unittest.TestCase):
    def test_frozen_inputs_and_labels(self):
        payload = json.dumps(
            [asdict(case) for case in CASES], ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        self.assertEqual(
            sha256(payload).hexdigest(),
            "7456f5032626f51c81fa48b7e59d3d5d83a9c38cdc54f8680122ed1464b85a23",
        )

    def test_coverage_and_distinct_inputs(self):
        self.assertIsInstance(CASES, tuple)
        self.assertEqual(len({case.id for case in CASES}), 48)
        self.assertEqual(
            Counter(case.group for case in CASES),
            {"product": 8, "quantity": 8, "bundle": 8, "policy": 6, "mixed": 10, "fault": 8},
        )
        self.assertEqual(Counter(c.fault for c in CASES), {"none": 40, "offline": 4, "stale": 4})
        self.assertEqual(
            {case.policy for case in CASES if case.group == "policy"},
            {"ok", "duplicate", "conflict", "missing", "retry", "revoked"},
        )
        inputs = {
            (case.query, json.dumps(case.products, sort_keys=True), case.policy, case.fault)
            for case in CASES
        }
        self.assertEqual(len(inputs), len(CASES))

    def test_fixture_schema(self):
        for case in CASES:
            with self.subTest(case=case.id):
                self.assertIsNotNone(QUERY.fullmatch(case.query))
                self.assertIn(case.policy, {"none", "ok", "duplicate", "conflict", "missing", "retry", "revoked"})
                self.assertEqual(case.query.endswith(POLICY), case.policy != "none")
                goods = [int(g) for g in re.findall(r"G([0-9]+)", case.query)]
                self.assertTrue(set(case.products) <= set(goods))
                if case.fault != "none":
                    self.assertEqual(set(case.products), set(goods))
                    self.assertTrue(goods)
                    for rows in case.products.values():
                        self.assertTrue(any(row[2] > 0 for row in rows))
                seen = set()
                for rows in case.products.values():
                    self.assertTrue(1 <= len(rows) <= 20)
                    for sku, cents, stock in rows:
                        self.assertTrue(all(type(v) is int for v in (sku, cents, stock)))
                        self.assertTrue(sku > 0 and cents > 0 and stock >= 0)
                        self.assertNotIn(sku, seen)
                        seen.add(sku)

                label = case.expected
                self.assertEqual(set(label), {"basket", "picks", "total", "policy"})
                self.assertIn(label["basket"], {"none", "ok", "over", "stock", "unavailable"})
                self.assertIn(label["policy"], {"none", "verified", "conflict", "gap"})
                self.assertEqual(label["basket"] == "none", not goods)
                self.assertEqual(label["policy"] == "none", case.policy == "none")
                self.assertIsInstance(label["picks"], list)
                if label["basket"] in {"ok", "over"}:
                    self.assertEqual(len(label["picks"]), len(goods))
                    self.assertTrue(set(label["picks"]) <= seen)
                    self.assertIs(type(label["total"]), int)
                    self.assertGreater(label["total"], 0)
                else:
                    self.assertEqual(label["picks"], [])
                    self.assertIsNone(label["total"])
