"""Exercise the public LUMI importer and query its DuckDB views."""

import gzip
import hashlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import duckdb


REPO = Path(__file__).resolve().parents[1]
DEMO = REPO / "examples" / "demo"
IMPORTER = REPO / "scripts" / "import_lumi.py"
sys.path.insert(0, str(IMPORTER.parent))
import import_lumi


class LumiImportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.out = self.directory / "test's graph.duckdb"

    def invoke(self, *args):
        return subprocess.run(
            [sys.executable, str(IMPORTER), "--out", str(self.out), *map(str, args)],
            capture_output=True, text=True, timeout=30,
        )

    def test_demo_readonly_views_typed_paths_and_pin(self):
        result = self.invoke("--demo", "--threads", "2")
        self.assertEqual(result.returncode, 0, result.stderr)
        with duckdb.connect(str(self.out), read_only=True) as db:
            self.assertEqual(db.execute("""
                SELECT id, name, module, kind FROM declarations ORDER BY id LIMIT 1
            """).fetchone(), (0, "Demo.root", "Demo.Main", "thm"))
            self.assertEqual(db.execute("""
                SELECT a.callee FROM edges a JOIN edges b ON a.callee = b.caller
                WHERE a.caller = 'Demo.root' AND b.callee = 'Demo.leaf'
                  AND a.kind = 'value' AND b.kind = 'value' ORDER BY a.callee
            """).fetchall(), [("Demo.alternate",), ("Demo.middle",)])
            self.assertEqual(db.execute("""
                SELECT caller, kind FROM edges WHERE callee = 'Demo.Shape'
                ORDER BY caller, kind
            """).fetchall(), [("Demo.Shape.rec", "type"), ("Demo.mk", "support"), ("Demo.mk", "type")])
            self.assertEqual(db.execute("""
                SELECT caller FROM edges WHERE callee = 'Demo.mk' AND kind = 'support'
                ORDER BY caller
            """).fetchall(), [("Demo.Shape",), ("Demo.Shape.rec",)])
            self.assertEqual(db.execute("SELECT kind FROM edges WHERE callee = 'Demo.typeOnly'").fetchall(), [("type",)])
            self.assertEqual(db.execute("SELECT count(*) FROM edges WHERE caller = 'Demo.leaf'").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT count(*) FROM declarations WHERE name = 'Demo.leaf'").fetchone(), (1,))
            metadata = dict(db.execute("SELECT key, value FROM graph_metadata").fetchall())
            self.assertEqual(metadata["edition"], "synthetic")
            self.assertEqual(metadata["root"], "Demo.root")
            self.assertEqual(metadata["nodes"], "8")
            self.assertEqual(dict(db.execute("FROM graph_inputs").fetchall()), {
                path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in DEMO.iterdir() if path.name.startswith("graph-")
            })

    def test_list_order_multiplicity_and_unicode_names_survive(self):
        fixture = self.directory / "sample's [fixture]"
        shutil.copytree(DEMO, fixture)
        shutil.copytree(DEMO, self.directory / "sample's f")
        with (fixture / "graph-nodes.tsv").open("a", encoding="utf-8") as f:
            f.write('11\tdef\t1\tDemo.«λ \"quoted\"»\n')
        with (fixture / "graph-edges.txt").open("a", encoding="utf-8") as f:
            f.write("11\t\t2 0 2\n")
        result = self.invoke("--demo", "--inputs", fixture)
        self.assertEqual(result.returncode, 0, result.stderr)
        with duckdb.connect(str(self.out), read_only=True) as db:
            self.assertEqual(db.execute("SELECT value_ids FROM lumi_deps WHERE src = 11").fetchone(), ([2, 0, 2],))
            self.assertEqual(db.execute("""
                SELECT callee FROM edges WHERE caller = ? AND kind = 'value' ORDER BY callee
            """, ['Demo.«λ "quoted"»']).fetchall(), [("Demo.leaf",), ("Demo.leaf",), ("Demo.root",)])

    def test_invalid_inputs_never_publish_partial_database(self):
        for name, bad_row in [
            ("graph-edges.txt", "2\tmissing\t\n"),
            ("graph-edges.txt", "2\t\t98\n"),
            ("graph-edges.txt", "98\t\t0\n"),
            ("graph-edges.txt", "0\t\t0\n"),
            ("graph-nodes.tsv", "98\tdef\t99\tDemo.unknownModule\n"),
            ("graph-nodes.tsv", "98\tunknown\t1\tDemo.unknownKind\n"),
            ("graph-nodes.tsv", "98.5\tdef\t1\tDemo.fractionalId\n"),
            ("graph-modules.tsv", "0\tDuplicateId\n"),
        ]:
            with self.subTest(name=name, bad_row=bad_row):
                with tempfile.TemporaryDirectory(dir=self.directory) as folder:
                    fixture = Path(folder) / "inputs"
                    self.out = Path(folder) / "graph.duckdb"
                    shutil.copytree(DEMO, fixture)
                    with (fixture / name).open("a", encoding="utf-8") as f:
                        f.write(bad_row)
                    self.assertNotEqual(self.invoke("--demo", "--inputs", fixture).returncode, 0)
                    self.assertFalse(self.out.exists())

    def test_official_mode_rejects_unpinned_compressed_files(self):
        for source in DEMO.glob("graph-*"):
            with gzip.open(self.directory / (source.name + ".gz"), "wb") as f:
                f.write(source.read_bytes())
        result = self.invoke("--inputs", self.directory)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SHA-256", result.stderr)
        self.assertFalse(self.out.exists())

    def test_existing_destination_is_untouched(self):
        self.out.write_bytes(b"existing content")
        self.assertNotEqual(self.invoke("--demo").returncode, 0)
        self.assertEqual(self.out.read_bytes(), b"existing content")

    def test_changed_input_during_import_prevents_publication(self):
        fixture = self.directory / "inputs"
        shutil.copytree(DEMO, fixture)
        record_metadata = import_lumi.record_metadata

        def mutate_then_record(db, digests, demo):
            with (fixture / "graph-nodes.tsv").open("a", encoding="utf-8") as stream:
                stream.write("98\tdef\t1\tDemo.arrivedDuringImport\n")
            record_metadata(db, digests, demo)

        with patch.object(import_lumi, "record_metadata", mutate_then_record):
            with self.assertRaisesRegex(ValueError, "changed"):
                import_lumi.import_graph(fixture, self.out, demo=True, threads=1)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
