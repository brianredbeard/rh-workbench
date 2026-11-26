#!/usr/bin/env python3
"""Explore a Lean dependency catalog in place. Results are JSON."""
import argparse
import json
import math
from pathlib import Path
import sys
import threading
import time

import duckdb


DIRECT = ("type", "value", "support")
PROVENANCE = ("edition", "revision", "lean_version", "root", "coverage", "coverage_roots",
              "coverage_modules", "represented_modules", "release")
SUPPORT_KINDS = "('induct','ctor','rec')"


def bounded_int(low, high):
    def parse(raw):
        value = int(raw)
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f"expected an integer in [{low}, {high}]")
        return value
    return parse


def seconds(raw):
    value = float(raw)
    if not math.isfinite(value) or not 0.001 <= value <= 120:
        raise argparse.ArgumentTypeError("timeout must be between 0.001 and 120 seconds")
    return value


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("info", "identify schema and count stored records"),
        ("find", "find declarations containing a literal substring, case-sensitive"),
        ("deps", "follow caller to callee, retaining typed edges"),
        ("callers", "follow callee to caller, retaining the stored edge orientation"),
        ("path", "find a bounded dependency witness from source to target"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--timeout", type=seconds, default=20,
                             help="query wall-time budget in seconds (default 20, max 120)")
        if name == "info":
            continue
        if name == "find":
            command.add_argument("text")
            command.add_argument("--module", help="exact defining module")
            command.add_argument("--kind", help="exact declaration kind")
            command.add_argument("--limit", type=bounded_int(1, 5000), default=30)
            continue
        command.add_argument("source", help="exact declaration name")
        if name == "path":
            command.add_argument("target", help="exact declaration name")
        depth = 4 if name == "path" else 1
        command.add_argument("--depth", type=bounded_int(0, 16), default=depth,
                             help=f"maximum hops (default {depth}, max 16)")
        command.add_argument("--edge-kind", choices=DIRECT, action="append",
                             help="include this edge kind (repeatable, default all direct kinds)")
        command.add_argument("--limit", type=bounded_int(1, 10000), default=200,
                             help="total traversal edge budget (default 200, max 10000)")
        command.add_argument("--max-nodes", type=bounded_int(1, 10000), default=500,
                             help="total distinct nodes including source (default 500, max 10000)")
        command.add_argument("--max-frontier", type=bounded_int(1, 512), default=100,
                             help="nodes expanded per layer (default 100, max 512)")
    return parser.parse_args()


class Budget:
    """Interrupt long SQL scans even if Python is waiting inside DuckDB."""
    def __init__(self, conn, timeout):
        self.conn = conn
        self.timeout = timeout
        self.deadline = time.monotonic() + timeout
        self.done = threading.Event()
        self.thread = threading.Thread(target=self.watch, daemon=True)

    def watch(self):
        if not self.done.wait(self.timeout):
            while not self.done.is_set():
                self.conn.interrupt()
                self.done.wait(0.05)

    def check(self):
        if time.monotonic() >= self.deadline:
            raise TimeoutError()

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.done.set()
        self.thread.join()


class Graph:
    def __init__(self, conn):
        self.conn = conn
        columns = {}
        for table, column in conn.execute("""
            SELECT table_name, column_name FROM information_schema.columns
            WHERE table_schema = 'main' AND table_name IN
                ('declarations','edges','lumi_nodes','lumi_deps','lumi_modules','graph_metadata')
        """).fetchall():
            columns.setdefault(table, set()).add(column)
        self.has_metadata = {"key", "value"} <= columns.get("graph_metadata", set())
        if not {"name", "module", "kind"} <= columns.get("declarations", set()):
            raise ValueError("missing declarations(name, module, kind) in database")
        edge_cols = columns.get("edges", set())
        self.native = ({"id", "name", "kind", "module_id"} <= columns.get("lumi_nodes", set())
                       and {"src", "type_ids", "value_ids"} <= columns.get("lumi_deps", set())
                       and {"id", "name"} <= columns.get("lumi_modules", set()))
        self.names = {}
        self.ambiguous = set()
        if self.native:
            self.schema = "lumi"
        elif {"caller", "callee", "kind"} <= edge_cols:
            self.schema = "lean-re-kit"
            self.src, self.dst, self.kind = "caller", "callee", "kind"
        elif {"src", "dst", "edge_type"} <= edge_cols:
            self.schema = "legacy"
            self.src, self.dst, self.kind = "src", "dst", "edge_type"
        else:
            raise ValueError("unrecognized dependency edge schema in database")

    def provenance(self):
        if not self.has_metadata:
            return {}
        rows = self.conn.execute("SELECT key,value FROM graph_metadata WHERE key IN (SELECT unnest(?))",
                                 [list(PROVENANCE)]).fetchall()
        return dict(rows)

    def info(self):
        if self.native:
            counts = self.conn.execute("""
                SELECT (SELECT count(*) FROM lumi_nodes),
                    coalesce(sum(coalesce(len(type_ids),0) + coalesce(len(value_ids),0)),0)
                FROM lumi_deps
            """).fetchone()
        else:
            counts = self.conn.execute("""
                SELECT (SELECT count(*) FROM declarations), (SELECT count(*) FROM edges)
            """).fetchone()
        result = {"schema": self.schema, "declarations": counts[0], "stored_edges": counts[1],
                  "direction": "caller_to_callee", "traversed_kinds": DIRECT}
        if self.has_metadata:
            metadata = self.conn.execute("SELECT key,value FROM graph_metadata ORDER BY key LIMIT 101").fetchall()
            result["metadata"] = dict(metadata[:100])
            result["metadata_truncated"] = len(metadata) > 100
        return result

    def find(self, args):
        filters, params = ["contains(name, ?)"], [args.text]
        for field in ("module", "kind"):
            value = getattr(args, field)
            if value is not None:
                filters.append(f"{field} = ?")
                params.append(value)
        where = " AND ".join(filters)
        rows = self.conn.execute(
            f"SELECT name,module,kind FROM declarations WHERE {where} ORDER BY name LIMIT ?",
            [*params, args.limit + 1],
        ).fetchall()
        return {"schema": self.schema, "rows": [dict(zip(("name", "module", "kind"), row))
                                               for row in rows[:args.limit]],
                "truncated": len(rows) > args.limit}

    def lookup(self, name):
        table, key = ("lumi_nodes", "id") if self.native else ("declarations", "name")
        rows = self.conn.execute(f"SELECT {key} FROM {table} WHERE name = ? LIMIT 2", [name]).fetchall()
        if len(rows) > 1:
            self.ambiguous.add(name)
        if rows:
            node = rows[0][0]
            self.names[node] = name
            return node, True
        return (None if self.native else name), False

    def edges(self, frontier, reverse, kinds, bound):
        if not self.native:
            side = self.dst if reverse else self.src
            placeholders = ",".join("?" for _ in frontier)
            tags = ",".join("?" for _ in kinds)
            rows = self.conn.execute(f"""
                SELECT {self.src}, {self.dst}, {self.kind} FROM edges
                WHERE {side} IN ({placeholders}) AND {self.kind} IN ({tags}) LIMIT ?
            """, [*frontier, *kinds, bound]).fetchall()
            unknown = {node for src, dst, _ in rows for node in (src, dst) if node not in self.names}
            if unknown:
                names = self.conn.execute("""
                    SELECT name,count(*) FROM declarations WHERE name IN (SELECT unnest(?)) GROUP BY name
                """, [list(unknown)]).fetchall()
                self.names.update(dict.fromkeys(unknown))
                self.names.update((name, name) for name, _ in names)
                self.ambiguous.update(name for name, count in names if count > 1)
            return rows

        # Keep the adjacency lists on disk. Expand only the selected sources (or
        # matching target IDs for a reverse lookup) and cap each expansion.
        parts = []
        for field in ("type_ids", "value_ids"):
            if field == "type_ids" and "type" not in kinds:
                continue
            if field == "value_ids" and not {"value", "support"}.intersection(kinds):
                continue
            kind, join, kind_filter = "'type'", "", ""
            if field == "value_ids":
                join = "JOIN lumi_nodes n ON n.id = d.src"
                kind = f"CASE WHEN n.kind IN {SUPPORT_KINDS} THEN 'support' ELSE 'value' END"
                if "value" not in kinds:
                    kind_filter = f" AND n.kind IN {SUPPORT_KINDS}"
                elif "support" not in kinds:
                    kind_filter = f" AND n.kind NOT IN {SUPPORT_KINDS}"
            if reverse:
                predicate = f"list_has_any(d.{field}, $frontier)"
                matches = f"list_filter(d.{field}, lambda item: list_contains($frontier, item))"
            else:
                predicate, matches = "d.src IN (SELECT unnest($frontier))", f"d.{field}"
            parts.append(f"""
                SELECT d.src, unnest(list_slice({matches}, 1, $bound)) AS dst, {kind} AS kind
                FROM lumi_deps d {join} WHERE {predicate} {kind_filter}
            """)
        sql = " UNION ALL ".join(parts) + " LIMIT $bound"
        rows = self.conn.execute(sql, {"frontier": frontier, "bound": bound}).fetchall()
        unknown = {node for src, dst, _ in rows for node in (src, dst) if node not in self.names}
        if unknown:
            names = self.conn.execute("SELECT id,name FROM lumi_nodes WHERE id IN (SELECT unnest(?))",
                                      [list(unknown)]).fetchall()
            self.names.update(dict.fromkeys(unknown))
            self.names.update(dict(names))
        return rows

    def record(self, edge):
        src, dst, kind = edge
        if self.native:
            return {"caller": self.names[src], "callee": self.names[dst], "kind": kind,
                    "caller_id": src, "callee_id": dst}
        return {"caller": src, "callee": dst, "kind": kind}


def traverse(graph, args, budget):
    reverse = args.command == "callers"
    is_path = args.command == "path"
    kinds = tuple(dict.fromkeys(args.edge_kind or DIRECT))
    source, known = graph.lookup(args.source)
    missing = [] if known else [args.source]
    target = None
    if is_path:
        target, target_known = graph.lookup(args.target)
        if not target_known and args.target not in missing:
            missing.append(args.target)
    stops = set()
    result = {
        "schema": graph.schema, "source": args.source,
        "direction": "callee_to_caller" if reverse else "caller_to_callee", "edge_kinds": kinds,
        "bounds": {"depth": args.depth, "edges": args.limit, "nodes": args.max_nodes,
                   "frontier": args.max_frontier, "seconds": args.timeout},
        "visited": 0, "edges_examined": 0, "missing_declarations": missing, "stopped_by": [],
        "status": "not_found_within_bounds" if is_path else "ok",
    }
    output = []
    result["path" if is_path else "edges"] = output
    if is_path:
        result["target"] = args.target
    result["ambiguous_declarations"] = sorted(graph.ambiguous)
    if graph.ambiguous:
        result["status"] = "ambiguous_declaration"
        result["stopped_by"] = ["ambiguous_declaration"]
        return result
    if graph.native and missing:
        result["status"] = "missing_declaration"
        return result

    frontier = [source]
    parents = {source: None}
    found = is_path and known and source == target
    try:
        for depth in range(1, args.depth + 1):
            if found or not frontier:
                break
            budget.check()
            remaining = args.limit - result["edges_examined"]
            if not remaining:
                stops.add("edge_limit")
                break
            rows = graph.edges(frontier, reverse, kinds, remaining + 1)
            if len(rows) > remaining:
                stops.add("edge_limit")
            frontier = []
            for edge in rows[:remaining]:
                budget.check()
                src, dst, _ = edge
                neighbor = src if reverse else dst
                result["edges_examined"] += 1
                if neighbor not in parents:
                    if len(parents) >= args.max_nodes:
                        stops.add("node_limit")
                        continue
                    parents[neighbor] = edge
                    if not graph.native and neighbor in graph.ambiguous:
                        stops.add("ambiguous_declaration")
                    elif len(frontier) < args.max_frontier:
                        frontier.append(neighbor)
                    elif depth < args.depth:
                        stops.add("frontier_limit")
                if is_path:
                    if neighbor == target:
                        found = True
                        break
                else:
                    output.append({**graph.record(edge), "depth": depth})
            if "edge_limit" in stops:
                break
        else:
            if frontier and not found:
                stops.add("depth_limit")
    except (duckdb.InterruptException, TimeoutError):
        stops.add("timeout")
        result["status"] = "timeout"

    if found:
        result["status"] = "found"
        node = target
        while node != source:
            edge = parents[node]
            output.append(graph.record(edge))
            node = edge[0]
        output.reverse()
    elif not is_path and not known and not result["edges_examined"]:
        result["status"] = "missing_declaration" if not stops else result["status"]
    if graph.native:
        result["unresolved_ids"] = sorted(node for node, name in graph.names.items() if name is None)
    if not graph.native:
        missing.extend(node for node in parents if node in graph.names and graph.names[node] is None)
        result["missing_declarations"] = sorted(set(missing))
    result["ambiguous_declarations"] = sorted(graph.ambiguous.intersection(parents))
    result["visited"] = len(parents)
    result["stopped_by"] = sorted(stops)
    return result


def main():
    args = arguments()
    if not args.database.is_file():
        print(f"database file does not exist: {args.database}", file=sys.stderr)
        return 2
    try:
        with duckdb.connect(str(args.database.resolve()), read_only=True,
                            config={"threads": 2, "memory_limit": "768MB", "temp_directory": ""}) as conn:
            with Budget(conn, args.timeout) as budget:
                graph = Graph(conn)
                provenance = graph.provenance() if args.command != "info" else {}
                if args.command == "info":
                    result = graph.info()
                elif args.command == "find":
                    result = graph.find(args)
                else:
                    result = traverse(graph, args, budget)
                if args.command != "info":
                    result["provenance"] = provenance
    except (duckdb.InterruptException, TimeoutError):
        result = {"status": "timeout", "stopped_by": ["timeout"], "seconds": args.timeout}
    except (duckdb.Error, ValueError, OSError) as err:
        print(f"database query failed: {err}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 124 if result.get("status") == "timeout" else 0


if __name__ == "__main__":
    sys.exit(main())
