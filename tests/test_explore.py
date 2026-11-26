"""End-to-end checks for the read-only graph explorer."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import duckdb


CLI = Path(__file__).resolve().parents[1] / "scripts" / "explore.py"


class ExploreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "graph.duckdb"

    def cli(self, *args):
        result = subprocess.run([sys.executable, str(CLI), str(self.db), *args],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def flat(self, legacy=False):
        columns = "src VARCHAR, dst VARCHAR, edge_type VARCHAR" if legacy else (
            "caller VARCHAR, callee VARCHAR, kind VARCHAR")
        with duckdb.connect(str(self.db)) as conn:
            conn.execute("CREATE TABLE declarations(name VARCHAR, module VARCHAR, kind VARCHAR)")
            conn.execute("INSERT INTO declarations VALUES ('Proof', 'Main', 'theorem'),"
                         " ('H', 'Part', 'theorem'), ('Classical.choice', 'Init', 'axiom')")
            conn.execute(f"CREATE TABLE edges({columns})")
            conn.execute("INSERT INTO edges VALUES ('Proof','H','value'),"
                         " ('Proof','Domain','type'), ('H','Witness','value'),"
                         " ('H','Proof','type'), ('Proof','Classical.choice','axiom')")

    def lumi(self):
        with duckdb.connect(str(self.db)) as conn:
            conn.execute("CREATE TABLE lumi_nodes(id UINTEGER,name VARCHAR,kind VARCHAR,module_id UINTEGER)")
            conn.execute("CREATE TABLE lumi_modules(id UINTEGER,name VARCHAR)")
            conn.execute("CREATE TABLE lumi_deps(src UINTEGER,type_ids UINTEGER[],value_ids UINTEGER[])")
            conn.execute("INSERT INTO lumi_modules VALUES (4,'Main')")
            conn.execute("INSERT INTO lumi_nodes VALUES (1,'Proof','thm',4),(2,'H','ctor',4),"
                         "(3,'Aux','rec',4),(4,'Domain','induct',4)")
            conn.execute("INSERT INTO lumi_deps VALUES (1,[4],[2]),(2,[],[3]),(3,[],[77]),(4,[],[2])")
            # These generic views deliberately expose no edges. Traversal should use native ID arrays.
            conn.execute("CREATE VIEW declarations AS SELECT n.name,m.name AS module,n.kind "
                         "FROM lumi_nodes n JOIN lumi_modules m ON n.module_id=m.id")
            conn.execute("CREATE VIEW edges AS SELECT NULL::VARCHAR AS caller, NULL::VARCHAR AS callee,"
                         " NULL::VARCHAR AS kind WHERE FALSE")

    def test_missing_database_is_never_created(self):
        result = subprocess.run([sys.executable, str(CLI), str(self.db), "info"],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("database", result.stderr.lower())
        self.assertFalse(self.db.exists())

    def test_literal_name_search_and_module_filter(self):
        self.flat()
        self.assertEqual([r["name"] for r in self.cli("find", "roof", "--module", "Main")["rows"]], ["Proof"])
        self.assertEqual(self.cli("find", "%' OR TRUE --")["rows"], [])

    def test_flat_modes_and_external_path_endpoint(self):
        self.flat()
        self.assertEqual(self.cli("info")["declarations"], 3)
        self.assertEqual(self.cli("info")["schema"], "lean-re-kit")
        result = self.cli("deps", "Proof", "--depth", "1")
        triples = [(e["caller"], e["kind"], e["callee"]) for e in result["edges"]]
        self.assertCountEqual(triples, [("Proof", "value", "H"), ("Proof", "type", "Domain")])
        self.assertEqual(result["missing_declarations"], ["Domain"])
        path = self.cli("path", "Proof", "Witness", "--edge-kind", "value")
        self.assertEqual(path["status"], "found")
        self.assertEqual([e["callee"] for e in path["path"]], ["H", "Witness"])
        self.assertIn("Witness", path["missing_declarations"])
        self.assertEqual(self.cli("callers", "H")["edges"][0]["caller"], "Proof")
        self.assertNotEqual(self.cli("path", "ZZ", "ZZ")["status"], "found")

    def test_legacy_excludes_axiom_shortcuts(self):
        self.flat(legacy=True)
        self.assertEqual(self.cli("info")["schema"], "legacy")
        self.assertEqual(self.cli("path", "Proof", "Classical.choice")["status"], "not_found_within_bounds")
        self.assertEqual(self.cli("path", "Proof", "H")["path"][0]["kind"], "value")

    def test_ambiguous_names_cannot_create_paths_across_modules(self):
        self.flat(legacy=True)
        with duckdb.connect(str(self.db)) as conn:
            conn.execute("INSERT INTO declarations VALUES ('H','Other','def')")
        self.assertEqual(self.cli("deps", "H")["status"], "ambiguous_declaration")
        path = self.cli("path", "Proof", "Witness")
        self.assertEqual(path["status"], "not_found_within_bounds")
        self.assertEqual(path["ambiguous_declarations"], ["H"])
        self.assertIn("ambiguous_declaration", path["stopped_by"])

    def test_attached_provenance_identifies_edition_separately_from_schema(self):
        self.flat()
        with duckdb.connect(str(self.db)) as conn:
            conn.execute("CREATE TABLE graph_metadata(key VARCHAR,value VARCHAR)")
            conn.execute("INSERT INTO graph_metadata VALUES ('root','Proof'),('edition','original'),"
                         " ('revision','fixture'),('lean_version','4.33.1'),('coverage_modules','[\"Main\"]')")
        result = self.cli("deps", "Proof")
        self.assertEqual(result["schema"], "lean-re-kit")
        self.assertEqual(result["provenance"]["edition"], "original")
        self.assertEqual(result["provenance"]["coverage_modules"], '["Main"]')

    def test_edge_node_frontier_and_depth_limits(self):
        self.flat()
        with duckdb.connect(str(self.db)) as conn:
            conn.execute("INSERT INTO edges SELECT 'Proof', 'leaf' || i::VARCHAR, 'type' FROM range(1000) AS r(i)")
        query = self.cli("deps", "Proof", "--limit", "3", "--depth", "4")
        self.assertEqual(len(query["edges"]), 3)
        self.assertIn("edge_limit", query["stopped_by"])
        query = self.cli("deps", "Proof", "--max-nodes", "2", "--depth", "4")
        self.assertLessEqual(query["visited"], 2)
        self.assertIn("node_limit", query["stopped_by"])
        query = self.cli("deps", "Proof", "--max-frontier", "1", "--depth", "2")
        self.assertIn("frontier_limit", query["stopped_by"])
        query = self.cli("path", "Proof", "Witness", "--depth", "1", "--edge-kind", "value")
        self.assertEqual(query["status"], "not_found_within_bounds")
        self.assertIn("depth_limit", query["stopped_by"])

    def test_lumi_typed_arrays_reverse_callers_and_unresolved_ids(self):
        self.lumi()
        self.assertEqual(self.cli("info")["schema"], "lumi")
        self.assertEqual(self.cli("find", "Domain")["rows"][0]["module"], "Main")
        result = self.cli("path", "Proof", "Aux")
        self.assertEqual([(e["callee_id"], e["kind"]) for e in result["path"]], [(2,"value"), (3,"support")])
        result = self.cli("callers", "H", "--edge-kind", "support")
        self.assertEqual([e["caller"] for e in result["edges"]], ["Domain"])
        result = self.cli("deps", "Aux")
        self.assertIsNone(result["edges"][0]["callee"])
        self.assertEqual(result["unresolved_ids"], [77])
        self.assertIn("Missing", self.cli("path", "Proof", "Missing")["missing_declarations"])


if __name__ == "__main__":
    unittest.main()
