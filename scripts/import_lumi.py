#!/usr/bin/env python3
"""Import LUMI dependency-graph-1, or the synthetic example, into a new DuckDB."""

import argparse
import hashlib
import json
import os
import tempfile
from contextlib import chdir
from pathlib import Path

import duckdb


DEMO = Path(__file__).resolve().parents[1] / "examples" / "demo"
RELEASE = "https://github.com/aapolipponen/rh-lean-check-lumi/releases/tag/dependency-graph-1"
ARCHIVE_SHA256 = "9631b4f020199e580ba86178cb56c6e9b09f690c2369a80dc4334aa93f49c7fc"
OFFICIAL_SHA256 = {
    "graph-modules.tsv.gz": "f978ae3b13294fba15d9e31d6486674d00aa0cf9adb3df9da1c804870b02e288",
    "graph-nodes.tsv.gz": "be24f4a4e3ad3816c6c78db82ec2fcb5aafe2208e56cf633a84f10c08f03b527",
    "graph-edges.txt.gz": "e31e488fc3249be91267f9a39b88faf5bce273ddff100fcc5b80bb176774b453",
}
ROOTS = [
    "riemannHypothesis",
    "riemannZeta_eq_zero_re",
    "LFunction_ne_zero_of_half_lt_re",
    "LFunction_eq_zero_re",
    "LFunction_eq_zero_re_of_isPrimitive",
]

# Disable CSV type/dialect discovery and quoting. Lean names are literal UTF-8.
TSV = r"header=false, auto_detect=false, delim='\t', quote='', escape=''"
MODULE_COLUMNS = "{'id':'VARCHAR', 'name':'VARCHAR'}"
NODE_COLUMNS = "{'id':'VARCHAR', 'kind':'VARCHAR', 'module_id':'VARCHAR', 'name':'VARCHAR'}"
EDGE_COLUMNS = "{'src':'VARCHAR', 'types':'VARCHAR', 'vals':'VARCHAR'}"


def input_hashes(inputs, demo):
    digests = {}
    for archive, expected in OFFICIAL_SHA256.items():
        filename = archive.removesuffix(".gz") if demo else archive
        path = inputs / filename
        with path.open("rb") as f:
            actual = hashlib.file_digest(f, "sha256").hexdigest()
        if not demo and actual != expected:
            raise ValueError(f"{path} has SHA-256 {actual}, expected {expected}")
        digests[filename] = actual
    return digests


def create_tables(db, demo):
    suffix = "" if demo else ".gz"
    # DuckDB's integer cast accepts strings such as "1.5" and rounds them.
    db.execute("""
        CREATE TEMP MACRO parse_id(s) AS CASE
            WHEN regexp_full_match(s, '[0-9]+') THEN s::INTEGER
            ELSE error('invalid integer ID: ' || coalesce(s, '(empty)')) END
    """)
    db.execute(f"""
        CREATE TABLE lumi_modules AS SELECT parse_id(id) AS id, name
        FROM read_csv(?, {TSV}, columns={MODULE_COLUMNS}) ORDER BY 1
    """, ["graph-modules.tsv" + suffix])
    db.execute(f"""
        CREATE TABLE lumi_nodes AS SELECT parse_id(id) AS id, name, kind, parse_id(module_id) AS module_id
        FROM read_csv(?, {TSV}, columns={NODE_COLUMNS}) ORDER BY 1
    """, ["graph-nodes.tsv" + suffix])
    db.execute("""
        CREATE TEMP MACRO id_list(s) AS CASE
            WHEN s IS NULL THEN []::INTEGER[]
            WHEN regexp_full_match(s, '[0-9]+( [0-9]+)*') THEN string_split(s, ' ')::INTEGER[]
            ELSE error('invalid dependency ID list: ' || s) END
    """)
    db.execute(f"""
        CREATE TABLE lumi_deps AS
        SELECT parse_id(src) AS src, id_list(types) AS type_ids, id_list(vals) AS value_ids
        FROM read_csv(?, {TSV}, columns={EDGE_COLUMNS})
    """, ["graph-edges.txt" + suffix])


def validate(db, roots):
    # Validate integer keys once. Terminals need no adjacency row.
    for table, key in [("lumi_modules", "id"), ("lumi_nodes", "id"), ("lumi_deps", "src")]:
        total, unique, low = db.execute(f"""
            SELECT count(*), count(DISTINCT {key}), min({key}) FROM {table}
        """).fetchone()
        if total != unique or (low is not None and low < 0):
            raise ValueError(f"{table}.{key} must contain unique nonnegative integer IDs")
    for table in ["lumi_modules", "lumi_nodes"]:
        if db.execute(f"SELECT count(*) != count(DISTINCT name) FROM {table}").fetchone()[0]:
            raise ValueError(f"{table} contains a missing or duplicate name")
    if db.execute("""
        SELECT 1 FROM lumi_nodes WHERE kind IS NULL OR
            kind NOT IN ('thm','def','opaque','axiom','quot','induct','ctor','rec')
        UNION ALL
        SELECT 1 FROM lumi_nodes n ANTI JOIN lumi_modules m ON n.module_id = m.id
        LIMIT 1
    """).fetchone():
        raise ValueError("invalid declaration kind or unknown defining module")
    if db.execute("SELECT 1 FROM lumi_deps d ANTI JOIN lumi_nodes n ON d.src = n.id LIMIT 1").fetchone():
        raise ValueError("adjacency row for an unknown declaration")
    for root in roots:
        if not db.execute("SELECT 1 FROM lumi_nodes WHERE name = ?", [root]).fetchone():
            raise ValueError(f"missing graph root {root}")

    # The pinned release has consecutive IDs. Its endpoint check can scan list
    # ranges without expanding 158M references. Fixtures may use sparse IDs.
    count, low, high = db.execute("SELECT count(*), min(id), max(id) FROM lumi_nodes").fetchone()
    for field in ["type_ids", "value_ids"]:
        if count == high - low + 1:
            missing = db.execute(f"""
                SELECT src FROM lumi_deps WHERE list_min({field}) < ? OR list_max({field}) > ?
                LIMIT 1
            """, [low, high]).fetchone()
        else:
            missing = db.execute(f"""
                SELECT src FROM (SELECT src, unnest({field}) AS target FROM lumi_deps) d
                ANTI JOIN lumi_nodes n ON n.id = d.target LIMIT 1
            """).fetchone()
        if missing:
            raise ValueError(f"{field} of declaration {missing[0]} references an unknown declaration")


def create_views(db):
    db.execute("""
        CREATE VIEW declarations AS SELECT n.name, m.name AS module, n.kind, n.id, n.module_id
        FROM lumi_nodes n JOIN lumi_modules m ON n.module_id = m.id
    """)
    db.execute("""
        CREATE VIEW edges AS
        SELECT ref.caller, target.name AS callee, ref.kind
        FROM (
            SELECT n.name AS caller, unnest(d.type_ids) AS target_id, 'type' AS kind
            FROM lumi_deps d JOIN lumi_nodes n ON n.id = d.src
            UNION ALL
            SELECT n.name AS caller, unnest(d.value_ids) AS target_id,
                CASE WHEN n.kind IN ('induct','ctor','rec') THEN 'support' ELSE 'value' END AS kind
            FROM lumi_deps d JOIN lumi_nodes n ON n.id = d.src
        ) ref JOIN lumi_nodes target ON target.id = ref.target_id
    """)


def record_metadata(db, digests, demo):
    roots = ["Demo.root"] if demo else ROOTS
    metadata = {
        "schema_version": "1",
        "root": roots[0],
        "edition": "synthetic" if demo else "original RH archive",
        "coverage": "whole synthetic fixture" if demo else "union of five theorem dependency closures",
        "coverage_roots": json.dumps(roots),
        "edge_direction": "caller-to-callee",
        "edge_kinds": "type,value,support",
        "duckdb_version": duckdb.__version__,
    }
    if demo:
        manifest = json.dumps(digests, sort_keys=True).encode()
        metadata.update(revision="fixture-sha256:" + hashlib.sha256(manifest).hexdigest(),
                        lean_version="not applicable (synthetic)")
    else:
        metadata.update(revision="archive-sha256:" + ARCHIVE_SHA256, lean_version="4.33.1",
                        release=RELEASE, release_commit="d6881c906656e99c7486730c64507255bd661743")
    stats = db.execute("""
        SELECT (SELECT count(*) FROM lumi_modules), (SELECT count(*) FROM lumi_nodes),
            (SELECT count(DISTINCT module_id) FROM lumi_nodes), count(*),
            coalesce(sum(len(type_ids)), 0),
            coalesce(sum(len(value_ids)) FILTER (WHERE n.kind NOT IN ('induct','ctor','rec')), 0),
            coalesce(sum(len(value_ids)) FILTER (WHERE n.kind IN ('induct','ctor','rec')), 0)
        FROM lumi_deps d JOIN lumi_nodes n ON n.id = d.src
    """).fetchone()
    labels = ["modules", "nodes", "represented_modules", "adjacency_rows", "type_edges", "value_edges", "support_edges"]
    metadata.update(zip(labels, map(str, stats)))
    db.execute("CREATE TABLE graph_metadata(key VARCHAR PRIMARY KEY, value VARCHAR)")
    db.executemany("INSERT INTO graph_metadata VALUES (?, ?)", metadata.items())
    db.execute("CREATE TABLE graph_inputs(filename VARCHAR PRIMARY KEY, sha256 VARCHAR)")
    db.executemany("INSERT INTO graph_inputs VALUES (?, ?)", digests.items())


def import_graph(inputs, out, demo, threads):
    if os.path.lexists(out):
        raise FileExistsError(f"output already exists: {out}")
    digests = input_hashes(inputs, demo)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".lumi-") as temporary:
        staging = Path(temporary).resolve() / "graph.duckdb"
        with duckdb.connect(str(staging), config={"threads": str(threads)}) as db:
            # read_csv interprets directory names containing [*? as globs.
            # Feed only the three fixed basenames from the exact input directory.
            with chdir(inputs):
                create_tables(db, demo)
            validate(db, ["Demo.root"] if demo else ROOTS)
            create_views(db)
            record_metadata(db, digests, demo)
        if digests != input_hashes(inputs, demo):
            raise ValueError("graph inputs changed during import")
        # Publish a closed database atomically, including when two imports race.
        os.link(staging, out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, help="directory containing the three graph files")
    parser.add_argument("--out", type=Path, required=True, help="new output database path")
    parser.add_argument("--threads", type=int, default=2, help="DuckDB worker threads (default 2)")
    parser.add_argument("--demo", action="store_true", help="read synthetic uncompressed files (default examples/demo)")
    args = parser.parse_args()
    if not args.demo and args.inputs is None:
        parser.error("--inputs is required for the published release")
    if args.threads < 1:
        parser.error("--threads must be positive")
    try:
        import_graph(args.inputs or DEMO, args.out, args.demo, args.threads)
    except (OSError, ValueError, duckdb.Error) as error:
        parser.exit(1, f"import failed: {error}\n")
    print(args.out)


if __name__ == "__main__":
    main()
