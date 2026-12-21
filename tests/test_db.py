"""The Postgres compatibility layer, without a database: placeholder translation and rows."""
import decimal
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _env  # noqa: E402,F401

from fanout import db  # noqa: E402


class PgLayerTest(unittest.TestCase):
    def test_placeholders(self):
        self.assertEqual(db._to_pg("SELECT * FROM t WHERE a = ? AND b IN (?, ?)"),
                         "SELECT * FROM t WHERE a = %s AND b IN (%s, %s)")
        # quoted text keeps its ?, and % is escaped everywhere for psycopg
        self.assertEqual(db._to_pg("SELECT '?', x FROM t WHERE y LIKE '%a' AND z = ?"),
                         "SELECT '?', x FROM t WHERE y LIKE '%%a' AND z = %s")
        self.assertEqual(db._to_pg("SELECT a % 2 FROM t WHERE b = ?"), "SELECT a %% 2 FROM t WHERE b = %s")

    def test_row(self):
        keys = ["id", "views", "amt"]
        r = db.Row(keys, {k: i for i, k in enumerate(keys)}, ("x", decimal.Decimal("42"), decimal.Decimal("1.5")))
        self.assertEqual((r["id"], r[1], r["amt"]), ("x", 42, 1.5))
        self.assertIsInstance(r["views"], int)
        self.assertEqual(dict(r), {"id": "x", "views": 42, "amt": 1.5})
        self.assertEqual(tuple(r), ("x", 42, 1.5))
        self.assertEqual(r.keys(), keys)


if __name__ == "__main__":
    unittest.main()
