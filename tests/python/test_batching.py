import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

from bpc import batching  # noqa: E402


def item(key, weight, priority=1):
    return {"key": key, "weight": weight, "priority": priority}


def keys(batches):
    return [[i["key"] for i in b] for b in batches]


class PackTest(unittest.TestCase):
    def test_first_fit_decreasing(self):
        items = [item("a", 2), item("b", 5), item("c", 4), item("d", 3), item("e", 6)]
        self.assertEqual(keys(batching.pack(items, max_weight=10, max_items=10)),
                         [["e", "c"], ["b", "d", "a"]])

    def test_weight_cap(self):
        batches = batching.pack([item(str(i), 3) for i in range(7)], max_weight=10, max_items=10)
        self.assertEqual([len(b) for b in batches], [3, 3, 1])
        self.assertTrue(all(sum(i["weight"] for i in b) <= 10 for b in batches))

    def test_item_cap(self):
        batches = batching.pack([item(f"p{i:02d}", 1) for i in range(45)], max_weight=1000, max_items=20)
        self.assertEqual([len(b) for b in batches], [20, 20, 5])

    def test_heavy_item_gets_its_own_batch(self):
        batches = batching.pack([item("huge", 50), item("small", 1)], max_weight=10, max_items=5)
        self.assertEqual(keys(batches), [["huge"], ["small"]])

    def test_ties_are_ordered_by_key(self):
        items = [item("b", 1), item("c", 1), item("a", 1)]
        self.assertEqual(keys(batching.pack(items, max_weight=10, max_items=10)), [["a", "b", "c"]])

    def test_priorities_are_packed_apart_most_urgent_first(self):
        items = [item("old-heavy", 9), item("new-light", 1, 0), item("old-light", 1),
                 item("new-heavy", 8, 0), item("failed", 1, 2)]
        self.assertEqual(keys(batching.pack(items, max_weight=10, max_items=10)),
                         [["new-heavy", "new-light"], ["old-heavy", "old-light"], ["failed"]])

    def test_empty(self):
        self.assertEqual(batching.pack([], 10, 10), [])

    def test_rejects_non_positive_caps(self):
        with self.assertRaises(ValueError):
            batching.pack([item("a", 1)], 0, 1)
        with self.assertRaises(ValueError):
            batching.pack([item("a", 1)], 1, 0)


class OrderTest(unittest.TestCase):
    def batch(self, name, priority=1):
        return {"name": name, "items": [item(name, 1, priority)]}

    def test_prioritise_is_stable_and_most_urgent_first(self):
        batches = [self.batch("r1"), self.batch("f1", 5), self.batch("n1", 0), self.batch("r2"),
                   self.batch("n2", 0)]
        self.assertEqual([b["name"] for b in batching.prioritise(batches)],
                         ["n1", "n2", "r1", "r2", "f1"])

    def test_cap_defers_the_tail(self):
        batches = [self.batch(str(i)) for i in range(5)]
        kept, deferred = batching.cap(batches, 3)
        self.assertEqual([b["name"] for b in kept], ["0", "1", "2"])
        self.assertEqual([b["name"] for b in deferred], ["3", "4"])
        self.assertEqual(batching.cap(batches, 10), (batches, []))

    def capped(self, names, max_jobs, reserved):
        """Names of the kept and deferred batches; names that start with f have reserved jobs."""
        batches = [self.batch(name) for name in names]
        parts = batching.cap(batches, max_jobs, reserved, lambda b: b["name"].startswith("f"))
        return tuple([b["name"] for b in part] for part in parts)

    def test_cap_reserves_jobs(self):
        names = ["n1", "r1", "r2", "r3", "f1", "f2", "f3"]
        self.assertEqual(self.capped(names, 4, 2), (["n1", "r1", "f1", "f2"], ["r2", "r3", "f3"]))
        self.assertEqual(self.capped(names, 4, 0), (["n1", "r1", "r2", "r3"], ["f1", "f2", "f3"]))
        self.assertEqual(self.capped(names, 2, 5), (["f1", "f2"], ["n1", "r1", "r2", "r3", "f3"]))

    def test_unused_reserved_jobs_go_to_other_batches(self):
        self.assertEqual(self.capped(["n1", "r1", "r2", "f1"], 3, 2), (["n1", "r1", "f1"], ["r2"]))
        self.assertEqual(self.capped(["n1", "r1", "r2"], 2, 2), (["n1", "r1"], ["r2"]))
        self.assertEqual(self.capped(["n1", "f1", "f2", "f3"], 3, 1), (["n1", "f1", "f2"], ["f3"]))
        self.assertEqual(self.capped(["n1", "f1"], 5, 1), (["n1", "f1"], []))

    def test_cap_rejects_negative(self):
        for arguments in ((-1,), (1, -1)):
            with self.assertRaises(ValueError):
                batching.cap([], *arguments)


if __name__ == "__main__":
    unittest.main()
