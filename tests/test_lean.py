"""Build a two-module offline fixture with the selected local Lean toolchain."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import duckdb

INDEX = Path(__file__).resolve().parents[1] / "scripts/index.py"


class LeanIndexTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("lake"), "put the installed toolchain's bin on PATH")
    def test_selected_module(self):
        pin = os.environ.get("RH_TEST_TOOLCHAIN", "leanprover/lean4:v4.35.0")
        with tempfile.TemporaryDirectory() as scratch:
            project = Path(scratch)
            env = {**os.environ, "ELAN_TOOLCHAIN": pin}

            def run(*cmd, check=True):
                result = subprocess.run(
                    cmd, cwd=project, env=env, capture_output=True, text=True,
                    timeout=60,
                )
                if check:
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                return result

            lake = Path(shutil.which("lake"))
            elan = lake.with_name("elan")
            if elan.is_file() and lake.samefile(elan):
                # Elan's lake proxy would auto-install a missing toolchain. "run" is offline.
                prefix = run(elan, "run", pin, "lean", "--print-prefix", check=False)
                if prefix.returncode:
                    self.skipTest(f"install {pin} to run the Lean fixture")
                env["PATH"] = str(Path(prefix.stdout.strip()) / "bin") + os.pathsep + env["PATH"]

            (project / "lean-toolchain").write_text(pin + "\n")
            (project / "lakefile.toml").write_text(
                'name = "fixture"\n[[lean_lib]]\nname = "Fixture"\nroots = ["Witness", "Fixture"]\n'
            )
            (project / "Witness.lean").write_text(
                "namespace Witness\naxiom premise : True\n"
                "theorem wrapper : True := premise\nend Witness\n"
            )
            (project / "Fixture.lean").write_text(
                "import Witness\nnamespace Fixture\n"
                "def successor (n : Nat) := n + 1\n"
                "theorem root : True := Witness.wrapper\nend Fixture\n"
            )
            # Only this temporary fixture gets built. The real indexer reads compiled modules.
            run("git", "init", "-q")
            run("git", "add", "lean-toolchain", "lakefile.toml", "Witness.lean", "Fixture.lean")
            run("git", "-c", "user.name=Fixture", "-c", "user.email=test@example.org",
                "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
            run("lake", "build", "+Witness", "+Fixture")
            command = (sys.executable, "-B", INDEX, "--project", ".", "--root", "Fixture.root",
                       "--edition", "fixture", "--module", "Fixture")
            out = project / "research[12]" / "index"
            # A glob expansion would scan the same staged rows twice.
            for alias in ("research1", "research2"):
                (project / alias).symlink_to(out.parent, target_is_directory=True)
            run(*command, "--out", out)
            provenance = json.loads((out / "provenance.json").read_text())
            self.assertEqual(provenance["revision"], run("git", "rev-parse", "HEAD").stdout.strip())
            self.assertEqual(provenance["project_pins"]["lean-toolchain"]["value"], pin)
            self.assertIn("version " + pin.rsplit(":v", 1)[-1] + ",", provenance["lean"])
            manifest_hash = hashlib.sha256((project / "lake-manifest.json").read_bytes()).hexdigest()
            self.assertEqual(provenance["project_pins"]["lake-manifest.json"]["sha256"], manifest_hash)
            self.assertEqual(set(provenance["modules"]), {"Fixture"})
            self.assertTrue(provenance["root_is_indexed"])
            self.assertEqual(provenance["edge_direction"], "caller_to_dependency")
            with duckdb.connect(str(out / "catalog.duckdb"), read_only=True) as db:
                metadata = dict(db.execute("SELECT key, value FROM graph_metadata").fetchall())
                self.assertEqual(metadata["edition"], "fixture")
                self.assertEqual(metadata["root"], "Fixture.root")
                self.assertEqual(metadata["revision"], provenance["revision"])
                self.assertEqual(metadata["lean_version"], provenance["lean"])
                self.assertEqual(json.loads(metadata["coverage_modules"]), ["Fixture"])
                self.assertEqual(metadata["coverage"], provenance["coverage"])
                self.assertEqual(
                    db.execute("SELECT DISTINCT module FROM declarations").fetchall(), [("Fixture",)]
                )
                refs = db.execute(
                    "SELECT callee, kind FROM edges WHERE caller = 'Fixture.root'"
                ).fetchall()
                self.assertIn(("True", "type"), refs)
                self.assertIn(("Witness.wrapper", "value"), refs)
                self.assertNotIn(("Witness.wrapper", "type"), refs)
                ax = dict(db.execute("SELECT name, axioms FROM declarations").fetchall())
                self.assertEqual(ax["Fixture.successor"], [])
                self.assertEqual(ax["Fixture.root"], ["Witness.premise"])
            fail = run(*command, "--max-dump-bytes", "1", "--out", "too-big", check=False)
            self.assertNotEqual(fail.returncode, 0)
            self.assertIn("byte limit", fail.stderr)
            self.assertFalse((project / "too-big").exists())
            (project / "comparator.json").write_text('{"challenge_module": "Challenge"}\n')
            fail = run(*command, "--module", "Challenge", "--out", "stubs", check=False)
            self.assertNotEqual(fail.returncode, 0)
            self.assertIn("Comparator", fail.stderr)
            self.assertFalse((project / "stubs").exists())


if __name__ == "__main__":
    unittest.main()
