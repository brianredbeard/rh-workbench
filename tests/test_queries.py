"""Check the published discovery queries against a hand-counted LUMI graph."""
from pathlib import Path
import unittest

import duckdb


QUERIES = Path(__file__).resolve().parents[1] / "queries"


class DiscoveryQueries(unittest.TestCase):
    def setUp(self):
        self.db = duckdb.connect()
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE lumi_modules(id INT, name VARCHAR)")
        self.db.execute("CREATE TABLE lumi_nodes(id INT, name VARCHAR, kind VARCHAR, module_id INT)")
        self.db.execute("CREATE TABLE lumi_deps(src INT, type_ids INT[], value_ids INT[])")
        self.db.execute("""
            INSERT INTO lumi_modules VALUES (10,'Ops_a.Core'),(11,'OpsXa.Core'),
                (20,'Client_a.One'),(21,'Client_a.Two'),(22,'ClientZa.Three')
        """)
        self.db.execute("""
            INSERT INTO lumi_nodes VALUES
                (1,'sum','def',10),(2,'scale','opaque',10),(3,'statement','thm',10),
                (4,'outside','def',11),(5,'typeOnly','def',10),
                (6,'sameName','thm',20),(7,'sameName','def',21),(8,'shape','induct',20),
                (9,'intro','ctor',20),(10,'shapeRec','rec',20),(11,'third','thm',22)
        """)
        self.db.execute("""
            INSERT INTO lumi_deps VALUES
                (6,[5],[1,2,2,2,3,4]),(7,[],[1,1,3,4]),(8,[],[2]),(9,[],[2]),
                (10,[],[2]),(11,[],[2,3,4])
        """)

    def test_rank_counts_caller_ids_once_and_filters_literal_module_prefixes(self):
        sql = (QUERIES / "rank_body_users.sql").read_text()
        params = ["Ops_a.", "Client_a."]
        self.assertEqual(self.db.execute(sql, [*params, 5]).fetchall(), [
            ("sum", "Ops_a.Core", 2), ("scale", "Ops_a.Core", 1)])
        self.assertEqual(self.db.execute(sql, [*params, 1]).fetchall(), [("sum", "Ops_a.Core", 2)])

    def test_co_use_returns_only_theorem_body_witnesses(self):
        sql = (QUERIES / "co_use.sql").read_text()
        self.assertEqual(self.db.execute(sql, ["sum", "scale", 3]).fetchall(), [("sameName", "Client_a.One")])
        self.assertEqual(self.db.execute(sql, ["sum", "typeOnly", 3]).fetchall(), [])


if __name__ == "__main__":
    unittest.main()
