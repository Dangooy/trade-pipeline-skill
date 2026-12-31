import unittest
from frontier import compare, digest, freeze


class Shadow(unittest.TestCase):
    def setUp(self):
        self.a = freeze(
            dict(
                cutoff="2025-01-01",
                lines=[
                    dict(order=k, id=k, qty=10, kg=2, cartons=1, unit="pcs")
                    for k in "AB"
                ],
            )
        )
        self.key = digest(self.a)
        self.rows = [
            dict(
                line=k,
                carton_id=k,
                qty=10,
                unit="pcs",
                evidence="fixture",
                net=2,
                gross=3,
                observed="2025-01-02",
                pallet="one",
            )
            for k in "AB"
        ]

    def score(self):
        return compare(self.a, self.key, "2025-01-02", self.rows)

    def test_shared(self):
        self.assertEqual(self.score()["pallets"], 1)
        self.assertFalse(self.score()["release"])
        self.assertEqual(self.score()["lines"]["A"]["state"], "MATCH")

    def test_missing(self):
        self.rows.pop()
        self.assertEqual(self.score()["lines"]["B"]["state"], "UNKNOWN")

    def test_offset(self):
        self.rows[0]["qty"] += 1
        self.rows[1]["qty"] -= 1
        self.assertEqual(
            [x["state"] for x in self.score()["lines"].values()], ["DIFF"] * 2
        )

    def test_mutated(self):
        self.a["lines"]["A"]["qty"] = "9"
        self.assertRaises(ValueError, self.score)

    def test_bad_evidence(self):
        for k, v in [
            ("carton_id", "B"),
            ("unit", "kg"),
            ("observed", "2025-01-01"),
            ("observed", "2025-01-03"),
            ("evidence", ""),
            ("gross", 2),
            ("qty", 1.5),
        ]:
            with self.subTest(k=k, v=v):
                self.rows[0][k], orig = v, self.rows[0][k]
                self.assertRaises(ValueError, self.score)
                self.rows[0][k] = orig
