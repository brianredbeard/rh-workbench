# Exploring the original and compact proofs

## Original RH graph from a public release

From the repository root, download the three upstream files or point `--inputs` at an existing copy. The importer checks the pinned upstream SHA-256 digests. The compressed download is about 140 MiB. The database can be reused for subsequent queries. [LUMI dependency graph release](https://github.com/aapolipponen/rh-lean-check-lumi/releases/tag/dependency-graph-1)

```sh
mkdir -p data/lumi
base=https://github.com/aapolipponen/rh-lean-check-lumi/releases/download/dependency-graph-1
for file in graph-modules.tsv.gz graph-nodes.tsv.gz graph-edges.txt.gz; do
  curl --fail --location --retry 2 "$base/$file" --output "data/lumi/$file" || exit 1
done
python scripts/import_lumi.py --inputs data/lumi --out data/original.duckdb --threads 2
python scripts/explore.py data/original.duckdb info
python scripts/explore.py data/original.duckdb deps riemannHypothesis --edge-kind value
python scripts/explore.py data/original.duckdb callers GlobalTheory.Mass.classMass --edge-kind value
```

The original `riemannHypothesis` has a body edge to `rhOfAll`. The named class-mass query returns 21 distinct direct body callers. Replacing the name with `GlobalTheory.SeriesTie.Setup.hecke` returns 12. These counts reproduce the graph measurements behind the standalone Hecke mass kernel. [Hecke mass kernel and its proof bridges](https://github.com/brianredbeard/hecke-mass-kernel)

The LUMI release contains 1,478,243 distinct constants across **five** roots. The earlier traversal from classical `riemannHypothesis` alone reached 1,478,219. Record the population whenever publishing a caller count. The full local database took about 435 MiB with the pinned DuckDB version.

### Rank the operations a family of proofs uses

Start with a family of possible operations and a family of callers. This example looks for definitions in the jets module used by bodies in the product-moment module. A declaration that mentions an operation several times counts as one caller. The two literal module prefixes keep the query focused before DuckDB expands any dependency lists. [Ranking SQL](../queries/rank_body_users.sql)

```sh
python - <<'PY'
from pathlib import Path
import duckdb

params = [
    "Development.AbelianVarietyTheory.Definitions.Jets.SumIoPrAlt",
    "CompanionTheory.AutomorphicTheory.BesselWaveGrids.ProductMoment",
    5,
]
with duckdb.connect("data/original.duckdb", read_only=True) as db:
    sql = Path("queries/rank_body_users.sql").read_text()
    for name, module, users in db.execute(sql, params).fetchall():
        print(users, name, sep="\t")
PY
```

At the pinned release the prefixes select 33 candidate definitions or opaque declarations and 14 potential callers. `BranchingSupport.cmp` and `BranchingSupport.wedge` each have three distinct body callers in that scope. The equal counts suggest a follow-up question. Do the same three bodies use both operations?

### Find two operations used by the same theorem

The original proof uses `BranchingSupport.cmp` for compound matrices and `BranchingSupport.wedge` for exterior coordinates. The following query finds named theorem bodies that mention both. It tests integer IDs in the DuckDB adjacency lists before resolving witnesses to names. It can run on the published graph without loading a Lean environment into memory. [SQL](../queries/co_use.sql)

```sh
python - <<'PY'
from pathlib import Path
import duckdb

with duckdb.connect("data/original.duckdb", read_only=True) as db:
    sql = Path("queries/co_use.sql").read_text()
    for name, module in db.execute(sql, ["BranchingSupport.cmp", "BranchingSupport.wedge", 10]).fetchall():
        print(name, module, sep="\t")
PY
```

The first three results are `CompanionTheory.WaveGrid.MomL.fixes_wedge`, `CompanionTheory.WaveGrid.MomL.herm_wedge` and `CompanionTheory.WaveGrid.MomL.length_wedge`. All three belong to the product-moment module. The query also finds witnesses in other modules because it searches the full release.

For custom SQL, use the logical views `declarations(name, module, kind, ...)` and `edges(caller, callee, kind)` in an imported LUMI database. Use `lumi_nodes`, `lumi_modules` and `lumi_deps` for queries that only need integer IDs or lists. `type` and `value` record distinct reference kinds. For inductive types, constructors and recursors, the release uses the value field for structural references. The importer exposes those as `support`. Opening a database with `read_only=True` also protects against creating a new database when a path is mistyped.

`deps`, `callers` and `path` report their depth, edge, visited-node, frontier and time budgets in the JSON output. Check `stopped_by` for active limits and `missing_declarations` for names outside a module slice. A single-hop result can exhaust the requested depth after reporting every direct caller. An edge or frontier limit can cut off a search within the requested depth. Run `python scripts/explore.py data/original.duckdb path --help` for the available bounds.

## Compact GRH from compiled modules

Use a built checkout of `lsernau/grh-lean` at `72fead102f663d5c7a407964a13dc0cf9d977207`. Select the `grh-compact` Lake directory, its Lean 4.35.0 toolchain and its matching Mathlib cache. Building or fetching the upstream checkout is a separate step. [Pinned upstream setup](https://github.com/lsernau/grh-lean/tree/72fead102f663d5c7a407964a13dc0cf9d977207/grh-compact#build)

```sh
compact=/path/to/grh-lean/grh-compact
python scripts/index.py --project "$compact" \
  --edition "compact-grh@$(git -C "$compact" rev-parse HEAD)" \
  --root LFunction_eq_zero_re --module-list examples/compact-modules.txt \
  --batch-size 1 --timeout 180 --out data/compact
python scripts/explore.py data/compact/catalog.duckdb deps LFunction_eq_zero_re --edge-kind value
python scripts/explore.py data/compact/catalog.duckdb path LFunction_eq_zero_re New.grh --edge-kind value
```

The six starter modules at this revision yield 333 declarations, 6,966 type edges and 17,568 body edges. The path query returns the single body edge from `LFunction_eq_zero_re` to `New.grh`.

If using a project-local toolchain, add its `bin` directory to `PATH` before invoking the indexer. Start with `--module Main` in place of the starter list for a smaller catalog. The solution `Main` owns the public declarations. The comparator stub `Challenge` is outside the solution. A callee owned by a module outside the selected set can appear as a dependency endpoint. Add that module to the next index to follow its outgoing references. The index directory contains the DuckDB database, the exported rows in `audit.jsonl` and the compiler, artifact hashes and coverage in `provenance.json`.

## Inspect an original module outside the classical RH graph

The same module reader can inspect a compiled original checkout under Lean 4.33.1. Switch to that checkout's toolchain if you selected Lean 4.35.0 on `PATH` for the compact example. The original source contains an adaptive substitution theorem whose exact name is absent from the classical-root ranking. Inspect its module directly when asking what the theorem itself uses.

```sh
original=/path/to/compiled/riemann-hypothesis-original
python scripts/index.py --project "$original" \
  --edition "original-rh@$(git -C "$original" rev-parse HEAD)" \
  --root riemannHypothesis \
  --module Formalism.CyclotomicNorms.NonsquarefreeBounds.AdaptiveSubstitutionBound \
  --timeout 120 --out data/original-adaptive
python scripts/explore.py data/original-adaptive/catalog.duckdb \
  deps Formalism.CyclotomicNorms.adaptive_substitution_bound --edge-kind value
```

At the pinned revision this slice contains 17 declarations, 261 type references and 846 value references. The recorded root is the research context. The slice omits `Main`, so `root_is_indexed` is false. A module inventory can establish that a theorem exists even when a particular proof never refers to it. [Original source](https://github.com/homeowmorphism/riemann-hypothesis-original/blob/4e8bb36faa8c9e3f1bda144ccf5a637f8b96066e/src/Formalism/CyclotomicNorms/NonsquarefreeBounds/AdaptiveSubstitutionBound.lean)

## An existing original declaration catalog

```sh
python scripts/explore.py /path/to/rh_graph.duckdb info
python scripts/explore.py /path/to/rh_graph.duckdb find classMass --limit 10
```

The legacy workbench catalog stores declaration details and a separate transitive `axiom` edge category. An axiom dependency and a direct theorem-body reference answer different questions. For example, check the original `riemannHypothesis → rhOfAll` witness against the LUMI graph if the legacy catalog returns an empty body list. When comparing editions, run queries in each snapshot separately and record the declaration names and mathematical hypotheses on both sides.
