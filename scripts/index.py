#!/usr/bin/env python3
"""Index selected compiled Lean modules and publish a reproducible DuckDB catalogue."""

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from contextlib import chdir
from pathlib import Path

import duckdb

SCHEMA = 1
DUMP = Path(__file__).with_name("Dump.lean")
IDENT = re.compile(r"[^/\\\s.]+(?:\.[^/\\\s.]+)*\Z")


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def git_revision(project, timeout):
    if not shutil.which("git"):
        return None
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"], cwd=project,
        capture_output=True, text=True, timeout=timeout,
    )
    return result.stdout.strip() if result.returncode == 0 else None


def project_pins(project):
    pins = {}
    for name in ("lean-toolchain", "lake-manifest.json", "comparator.json"):
        path = project / name
        if path.is_file():
            pins[name] = {"sha256": sha256(path)}
            if name == "lean-toolchain":
                pins[name]["value"] = path.read_text().strip()
            elif name == "lake-manifest.json":
                packages = json.loads(path.read_text()).get("packages", [])
                pins[name]["git_revisions"] = {
                    p["name"]: p["rev"] for p in packages if p.get("type") == "git" and p.get("rev")
                }
            else:
                pins[name]["challenge_module"] = json.loads(path.read_text()).get("challenge_module")
    return pins


def lake(project, executable, timeout, *args):
    command = [executable, "env", *map(str, args)]
    with subprocess.Popen(
        command,
        cwd=project,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    ) as proc:
        try:
            output, errors = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate()
            raise
        if proc.returncode:
            raise ValueError(
                f"lake env {args[0]} exited {proc.returncode}\n" f"{(output + errors)[-4000:]}"
            )
        return output.strip()


def resolve_module(module, paths):
    relative = Path(*module.split(".")).with_suffix(".olean")
    for base in paths:
        candidate = base / relative
        if candidate.is_file():
            return candidate.resolve()
    raise ValueError(f"could not locate compiled module {module} in Lean's search path")


def module_files(compiled):
    candidates = [
        compiled,
        compiled.with_suffix(".olean.private"),
        compiled.with_suffix(".olean.server"),
        compiled.with_suffix(".ir"),
        compiled.with_suffix(".ir.sig"),
    ]
    return [path for path in candidates if path.is_file()]


def index_project(args):
    start_time = time.monotonic()
    project = args.project.resolve(strict=True)
    target = args.out.resolve()
    if target.exists():
        raise ValueError(f"output exists: {target}; supply a new index directory")
    modules = list(args.module)
    if args.module_list:
        modules.extend(
            line.strip()
            for line in args.module_list.read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        )
    modules = sorted(set(modules))
    if not modules or not all(IDENT.fullmatch(m) and m not in (".", "..") for m in modules):
        raise ValueError("provide one or more exact, dot-separated module names")
    if min(args.batch_size, args.timeout, args.max_dump_bytes) < 1:
        raise ValueError("batch size, timeout and maximum dump size must be positive")
    project_inputs = project_pins(project)
    challenge = project_inputs.get("comparator.json", {}).get("challenge_module")
    if challenge in modules:
        raise ValueError(f"Comparator challenge module {challenge!r} contains stubs")
    revision = git_revision(project, args.timeout)
    executable = shutil.which(args.lake)
    if not executable:
        raise ValueError(f"could not find {args.lake!r}; set --lake or PATH")

    version = lake(project, executable, args.timeout, "lean", "--version")
    raw_paths = lake(project, executable, args.timeout, "printenv", "LEAN_PATH").split(os.pathsep)
    prefix = lake(project, executable, args.timeout, "lean", "--print-prefix")
    search = [project / p for p in raw_paths if p] + [Path(prefix) / "lib" / "lean"]
    pins = {m: resolve_module(m, search) for m in modules}
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".lean-re-", dir=target.parent) as tmp:
        staging = Path(tmp) / "index"
        staging.mkdir()
        raw = staging / "audit.jsonl"
        input_files = {m: module_files(path) for m, path in pins.items()}
        pin_hashes = {path: sha256(path) for files in input_files.values() for path in files}
        with raw.open("wb") as out:
            for start in range(0, len(modules), args.batch_size):
                batch = modules[start : start + args.batch_size]
                part = Path(tmp) / "part.jsonl"
                remaining = args.max_dump_bytes - out.tell()
                lake(project, executable, args.timeout, "lean", "--run", DUMP, part, remaining, *batch)
                with part.open("rb") as inp:
                    shutil.copyfileobj(inp, out)
                part.unlink()
        if not raw.stat().st_size:
            raise ValueError("empty declaration dump")
        if any(module_files(path) != input_files[m] for m, path in pins.items()) or any(
            sha256(path) != digest for path, digest in pin_hashes.items()
        ):
            raise ValueError("a compiled input changed during indexing")
        if project_inputs != project_pins(project) or revision != git_revision(project, args.timeout):
            raise ValueError("project revision or pins changed during indexing")
        coverage = "Constants owned by requested modules; referenced external names retained."
        value_scope = "Direct constant references in definition, theorem and opaque bodies."
        axiom_scope = "Lean.collectAxioms on each declaration in its imported environment."
        db = duckdb.connect(str(staging / "catalog.duckdb"))
        try:
            db.execute("SET threads=1")
            db.execute(
                "CREATE TABLE declarations(name VARCHAR PRIMARY KEY, module VARCHAR NOT NULL, "
                "kind VARCHAR NOT NULL, projection BOOLEAN NOT NULL, instance BOOLEAN NOT NULL, "
                "internal BOOLEAN NOT NULL, noncomputable BOOLEAN NOT NULL, unsafe BOOLEAN NOT NULL, "
                "axioms VARCHAR[] NOT NULL)"
            )
            # read_json treats glob metacharacters in its path as a pattern.
            with chdir(staging):
                db.execute(
                    """CREATE TEMP TABLE raw AS SELECT * FROM read_json(
                    ?, format='newline_delimited', columns={name:'VARCHAR', module:'VARCHAR', kind:'VARCHAR',
                    projection:'BOOLEAN', instance:'BOOLEAN', internal:'BOOLEAN', noncomputable:'BOOLEAN',
                    unsafe:'BOOLEAN', types:'VARCHAR[]',
                    values:'VARCHAR[]', axioms:'VARCHAR[]'})""",
                    [raw.name],
                )
            db.execute(
                "INSERT INTO declarations SELECT name, module, kind, projection, instance, "
                "internal, noncomputable, unsafe, axioms FROM raw"
            )
            db.execute(
                """CREATE TABLE edges AS
                SELECT DISTINCT name AS caller, unnest(types) AS callee, 'type' AS kind FROM raw
                UNION ALL
                SELECT DISTINCT name AS caller, unnest(values) AS callee, 'value' AS kind FROM raw"""
            )
            db.execute("CREATE INDEX edge_caller ON edges(caller)")
            db.execute("CREATE INDEX edge_callee ON edges(callee)")
            count = db.execute("SELECT count(*) FROM declarations").fetchone()[0]
            root_is_indexed = bool(
                db.execute("SELECT 1 FROM declarations WHERE name = ?", [args.root]).fetchone()
            )
            edge_counts = dict(
                db.execute("SELECT kind, count(*) FROM edges GROUP BY kind").fetchall()
            )
            missing = sorted(
                set(modules)
                - {
                    row[0]
                    for row in db.execute("SELECT DISTINCT module FROM declarations").fetchall()
                }
            )
            # An imported module may have no locally declared constants.
            metadata = {
                "schema_version": str(SCHEMA),
                "edition": args.edition,
                "root": args.root,
                "root_is_indexed": json.dumps(root_is_indexed),
                "revision": revision,
                "lean_version": version,
                "duckdb_version": duckdb.__version__,
                "coverage": coverage,
                "coverage_modules": json.dumps(modules, ensure_ascii=False),
                "edge_direction": "caller-to-callee",
                "edge_kinds": "type,value",
                "value_scope": value_scope,
                "axiom_scope": axiom_scope,
            }
            db.execute("CREATE TABLE graph_metadata(key VARCHAR PRIMARY KEY, value VARCHAR)")
            db.executemany("INSERT INTO graph_metadata VALUES (?, ?)", metadata.items())
        finally:
            db.close()
        meta = {
            "schema": SCHEMA,
            "edition": args.edition,
            "revision": revision,
            "project_pins": project_inputs,
            "root": args.root,
            "root_is_indexed": root_is_indexed,
            "lean": version,
            "edge_direction": "caller_to_dependency",
            "edge_kinds": ["type", "value"],
            "value_scope": value_scope,
            "axiom_scope": axiom_scope,
            "coverage": coverage,
            "limits": {"batch_size": args.batch_size, "timeout_seconds_per_lake_command": args.timeout,
                       "max_dump_bytes": args.max_dump_bytes},
            "elapsed_seconds": round(time.monotonic() - start_time, 3),
            "modules": {
                m: {
                    "compiled_path": str(path),
                    "sha256": pin_hashes[path],
                    "compiled_files": {str(part): pin_hashes[part] for part in input_files[m]},
                }
                for m, path in pins.items()
            },
            "modules_without_own_constants": missing,
            "declarations": count,
            "edges": edge_counts,
            "duckdb_version": duckdb.__version__,
            "indexer_sha256": sha256(Path(__file__)),
            "dumper_sha256": sha256(DUMP),
            "rows_sha256": sha256(raw),
            "catalogue_sha256": sha256(staging / "catalog.duckdb"),
        }
        (staging / "provenance.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
        staging.rename(target)
    return {"out": str(target), "declarations": count, "edges": edge_counts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument(
        "--module", action="append", default=[], help="exact compiled module; repeatable"
    )
    parser.add_argument("--module-list", type=Path, help="UTF-8 file, one module per line")
    parser.add_argument("--out", type=Path, required=True, help="new directory for the index")
    parser.add_argument("--root", required=True, help="exact theorem or definition under study")
    parser.add_argument("--edition", required=True, help="edition, revision or snapshot identifier")
    parser.add_argument("--lake", default="lake")
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--timeout", type=int, default=120, help="seconds per Lake command")
    parser.add_argument("--max-dump-bytes", type=int, default=134217728,
                        help="maximum bytes of declaration JSONL across all batches (default 128 MiB)")
    args = parser.parse_args()
    try:
        print(json.dumps(index_project(args), sort_keys=True))
    except (ValueError, OSError, subprocess.TimeoutExpired, duckdb.Error) as err:
        parser.exit(1, f"index: {err}\n")


if __name__ == "__main__":
    main()
