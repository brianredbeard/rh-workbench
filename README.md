# rh-workbench

Explore Lean proofs of the Riemann Hypothesis with DuckDB. Look up a declaration, find the theorems that use it, or follow a chain of references from a named proof root. Start with the included synthetic graph. The same commands work with the published original RH graph and with a catalog built from selected compact GRH modules.

## Try a graph in one minute

Use Python 3.11 or newer. The demo needs the DuckDB Python package and the small text fixture included in this checkout. Run from the repository root.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
mkdir -p data
python scripts/import_lumi.py --demo --out data/demo.duckdb
python scripts/explore.py data/demo.duckdb info
python scripts/explore.py data/demo.duckdb deps Demo.root
python scripts/explore.py data/demo.duckdb path Demo.root Demo.leaf --edge-kind value
```

The final query asks for a witness that `Demo.root` uses `Demo.leaf` through declaration bodies. Compare it with `callers Demo.leaf` to look in the other direction. Each edge points from the declaration using a name to the name it uses. A path establishes a reference in this build. An unsuccessful bounded search is meaningful only together with its coverage and limits.

## Explore a proof

| What you have | How to start | Coverage |
| --- | --- | --- |
| The three files in the published LUMI graph release | Import them once with `scripts/import_lumi.py`. No Lean installation is required. | Declaration types, theorem and definition bodies, and inductive support across the union of the five original solution roots. |
| A compiled compact GRH checkout | Run `scripts/index.py` against a short list of exact module names. | Types and available bodies of declarations owned by those modules, transitive axiom reports, and external names they reference. |
| An existing original `rh_graph.duckdb` or kit `catalog.duckdb` | Pass its path directly to `scripts/explore.py`. | Coverage and available edges follow the producer. The original declaration catalog can have empty theorem-value lists even when the published graph records body edges. |

[Import the real data and run the worked queries](docs/exploration.md) · [Upstream sources and how to cite results](SOURCES.md)

## Test the workbench

```sh
python -m unittest discover -s tests -v
```

The Python tests use small temporary databases. The compiled-module integration test uses Lake when available. Each generated database is a local research artifact. Choose a fresh output path when indexing a different edition or module set.
