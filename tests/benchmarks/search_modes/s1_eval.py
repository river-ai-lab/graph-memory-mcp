#!/usr/bin/env python3
"""Offline regression on Scenario 1 data plus typo / ident / agent probes.

Same questions and probes as ``run.py`` but without a graph DB, through the
systems in ``evalkit`` (which mirror the MCP search handler). Noise levels
are nested (0, 1k, 10k template distractor facts).

  uv run python tests/benchmarks/search_modes/s1_eval.py
  uv run python tests/benchmarks/search_modes/s1_eval.py --noise 0 1000
"""

from __future__ import annotations

import argparse
import hashlib
import random
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
from evalkit import (  # noqa: E402
    Corpus,
    add_variant_args,
    apply_rerank,
    make_embedder,
    mrr,
    recall_at,
    run_system,
    settings_from,
    systems_from,
    table,
)
from generate import build  # noqa: E402
from run import probe_sets  # noqa: E402

CACHE = Path.home() / ".cache" / "graph-memory-bench"


def agent_probes(core_facts: list, seed: int = 42) -> list:
    """Agent-style keyword queries over core facts (as in rerank_offline.py)."""
    rng = random.Random(seed)
    samples = rng.sample([f for f in core_facts if f["status"] == "active"], 8)
    out = []
    for i, f in enumerate(samples):
        words = f["text"].rstrip(".").split()
        q = "remember: " + " ".join(w for w in words if w[:1].isupper() or "-" in w)
        if len(q.split()) < 3:
            q = "what do we know about " + words[0]
        out.append({"id": f"a{i:02d}", "type": "agent", "q": q, "gold": [f["id"]]})
    return out


def cached_vectors(enc, texts: list, kind: str, tag: str) -> np.ndarray:
    key = hashlib.sha256(("\n".join(texts) + kind + tag).encode()).hexdigest()[:12]
    path = CACHE / f"s1_{key}.npy"
    if path.exists():
        return np.load(path).astype(np.float32)
    vecs = enc(texts, kind)
    CACHE.mkdir(parents=True, exist_ok=True)
    np.save(path, vecs.astype(np.float32))
    return vecs


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--noise", type=int, nargs="*", default=[0, 1000, 10000])
    ap.add_argument("--model", default="intfloat/multilingual-e5-base")
    ap.add_argument("--embedder", choices=("repo", "st"), default="repo")
    ap.add_argument("--reranker", default=None)
    ap.add_argument("--reranker-onnx-file", default=None)
    ap.add_argument("--rerank-top-k", type=int, default=10)
    ap.add_argument("--rerank-strategy", default="rrf")
    ap.add_argument("--rerank-weight", type=float, default=1.0)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--out", default=None, help="write per-query MRR JSON here")
    add_variant_args(ap)
    a = ap.parse_args()
    base_systems = systems_from(a.variants)

    data = build()
    typo, ident, ident_facts = probe_sets(data["core"]["facts"])
    groups = {
        "S1": list(data["questions"]),
        "typo": typo,
        "ident": ident,
        "agent": agent_probes(data["core"]["facts"]),
    }
    base = [f for f in data["core"]["facts"] + ident_facts if f["status"] == "active"]
    enc = make_embedder(a.model, "query: ", "passage: ", a.embedder, 128)
    tag = f"{a.model}|{a.embedder}"
    all_facts = base + data["noise"]["facts"][: max(a.noise)]
    all_vecs = cached_vectors(enc, [f["text"] for f in all_facts], "passage", tag)
    queries = [q for qs in groups.values() for q in qs]
    qvecs = dict(
        zip(
            [q["id"] for q in queries],
            cached_vectors(enc, [q["q"] for q in queries], "query", tag),
        )
    )
    systems = base_systems + (["embedding+rerank", "auto+rerank"] if a.reranker else [])
    s = settings_from(a)
    dump: dict = {}
    for noise in a.noise:
        n = len(base) + noise
        corpus = Corpus(
            ids=[f["id"] for f in all_facts[:n]],
            texts=[f["text"] for f in all_facts[:n]],
            vectors=all_vecs[:n],
        )
        timings: list = []
        res = {g: {name: {"MRR": [], "R@5": []} for name in systems} for g in groups}
        for g, qs in groups.items():
            for q in qs:
                gold = set(q["gold"])
                ranked = {}
                for name in base_systems:
                    ranked[name], _ = run_system(
                        name, corpus, qvecs[q["id"]], q["q"], s
                    )
                if a.reranker:
                    for b in ("embedding", "auto"):
                        ranked[f"{b}+rerank"] = apply_rerank(
                            ranked[b],
                            corpus,
                            q["q"],
                            model=a.reranker,
                            onnx_file=a.reranker_onnx_file,
                            top_k=a.rerank_top_k,
                            strategy=a.rerank_strategy,
                            threads=a.threads,
                            timings=timings,
                            ce_weight=a.rerank_weight,
                        )
                for name, rk in ranked.items():
                    res[g][name]["MRR"].append(mrr(rk, gold))
                    res[g][name]["R@5"].append(recall_at(rk, gold, 5))
        dump[str(noise)] = {
            g: {name: v["MRR"] for name, v in per.items()} for g, per in res.items()
        }
        print(f"\n### noise {noise} ({n} facts)")
        for g in groups:
            print(f"\n{g} (n={len(groups[g])})")
            print(table(res[g], ("MRR", "R@5"), baseline=a.baseline, ci_metric="MRR"))
        if timings:
            print(
                f"\nrerank latency (top {a.rerank_top_k}): median {np.median(timings):.0f} ms, "
                f"p95 {np.percentile(timings, 95):.0f} ms"
            )
    if a.out:
        import json

        Path(a.out).write_text(json.dumps(dump) + "\n")


if __name__ == "__main__":
    main()
