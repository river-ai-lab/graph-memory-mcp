#!/usr/bin/env python3
"""Paired bootstrap between two saved eval runs (``--out`` JSON files).

  python compare_runs.py old.json new.json                # every system present in both
  python compare_runs.py old.json new.json --system auto  # one system

Leaves are lists of per-query scores (same query order in both runs); output
rows are ``path | system | mean old | mean new | Δ (95% CI)``. LongMemEval
``--out`` files are lists of per-question rows and are compared per system.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from evalkit import fmt_ci, paired_bootstrap  # noqa: E402


def leaves(node, path=()):
    if isinstance(node, list) and node and isinstance(node[0], dict):
        # LongMemEval rows: [{"id":..,"type":..,<system>: value}, ...]
        for key in node[0]:
            if key not in ("id", "type"):
                yield (*path, "ndcg10"), key, [r[key] for r in node]
    elif isinstance(node, list):
        yield path[:-1], path[-1], node
    elif isinstance(node, dict):
        for k, v in node.items():
            yield from leaves(v, (*path, k))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("old")
    ap.add_argument("new")
    ap.add_argument("--system", default=None)
    ap.add_argument("--old-system", default=None, help="system name in the old file")
    a = ap.parse_args()
    old = {(p, s): v for p, s, v in leaves(json.loads(Path(a.old).read_text()))}
    new = {(p, s): v for p, s, v in leaves(json.loads(Path(a.new).read_text()))}
    print("| set | system | old | new | Δ new−old (95% CI) |\n|---|---|---|---|---|")
    for (p, s), nv in new.items():
        if a.system and s != a.system:
            continue
        ov = old.get((p, a.old_system or s))
        if ov is None or len(ov) != len(nv):
            continue
        print(
            f"| {'/'.join(p)} | {s} | {statistics.fmean(ov):.3f} | "
            f"{statistics.fmean(nv):.3f} | {fmt_ci(paired_bootstrap(nv, ov))} |"
        )


if __name__ == "__main__":
    main()
