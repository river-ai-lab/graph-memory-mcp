#!/usr/bin/env python3
"""LongMemEval-S retrieval-only benchmark (no graph DB, no chat LLM).

Each question has its own haystack of chat sessions. Every turn is one
searchable item (``created_at`` = session date, "now" = question date); a
ranking is scored at session level: a session is relevant when it is one of
the question's ``answer_session_ids``. Abstention questions (``_abs``) have
no answer session and are skipped.

Data (not committed, ~265 MB):

  mkdir -p ~/.cache/graph-memory-bench
  curl -L -o ~/.cache/graph-memory-bench/longmemeval_s_cleaned.json \\
    https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/resolve/main/longmemeval_s_cleaned.json

Run (subset sampled per question type with a fixed seed; embeddings cached):

  uv run python tests/benchmarks/search_modes/lme_eval.py --per-type 10
  uv run python tests/benchmarks/search_modes/lme_eval.py --per-type 15 --seed 2026 \\
      --exclude-seed 42 --exclude-per-type 10      # held-out questions

Embedding the ~30k turns of 60 questions (~44k for 90) takes ~15-25 min on
8 CPU cores with ``--embedder st --max-len 192`` (needs sentence-transformers,
``uv sync --extra torch``) and longer with the server's ONNX backend
(``--embedder repo``).
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import json
import random
import re
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
from evalkit import (  # noqa: E402
    Corpus,
    Settings,
    add_variant_args,
    apply_rerank,
    hit_at,
    make_embedder,
    mrr,
    ndcg_at,
    run_system,
    systems_from,
    table,
)

from graph_memory_mcp.graph_memory.hybrid_search import FusionWeights  # noqa: E402

CACHE = Path.home() / ".cache" / "graph-memory-bench"
_DATE = re.compile(r"(\d+)/(\d+)/(\d+)\D+(\d+):(\d+)")


def _ms(text: str) -> int:
    y, mo, d, h, mi = map(int, _DATE.search(text).groups())
    return int(dt.datetime(y, mo, d, h, mi, tzinfo=dt.timezone.utc).timestamp() * 1000)


def sample(data: list, per_type: int, seed: int) -> list:
    rng = random.Random(seed)
    groups = collections.defaultdict(list)
    for x in sorted(data, key=lambda x: x["question_id"]):
        if not x["question_id"].endswith("_abs"):
            groups[x["question_type"]].append(x)
    pick = []
    for t in sorted(groups):
        pick += rng.sample(groups[t], min(per_type, len(groups[t])))
    return sorted(pick, key=lambda x: x["question_id"])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(CACHE / "longmemeval_s_cleaned.json"))
    ap.add_argument("--per-type", type=int, default=10)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--exclude-per-type", type=int, default=0)
    ap.add_argument("--exclude-seed", type=int, default=42)
    ap.add_argument("--model", default="intfloat/multilingual-e5-base")
    ap.add_argument("--query-prefix", default="query: ")
    ap.add_argument("--passage-prefix", default="passage: ")
    ap.add_argument("--embedder", choices=("repo", "st"), default="st")
    ap.add_argument("--max-len", type=int, default=192)
    ap.add_argument("--cache-dir", default=str(CACHE))
    ap.add_argument("--reranker", default=None, help="enable rerank with this model")
    ap.add_argument("--reranker-onnx-file", default=None)
    ap.add_argument("--rerank-top-k", type=int, default=10)
    ap.add_argument("--rerank-strategy", default="rrf")
    ap.add_argument("--rerank-on", default="embedding,auto")
    ap.add_argument("--rerank-weight", type=float, default=1.0)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--out", default=None, help="write per-question JSON here")
    add_variant_args(ap)
    a = ap.parse_args()
    base_systems = systems_from(a.variants)

    data = json.loads(Path(a.data).read_text())
    questions = sample(data, a.per_type, a.seed)
    if a.exclude_per_type:
        skip = {
            x["question_id"] for x in sample(data, a.exclude_per_type, a.exclude_seed)
        }
        pool = [x for x in data if x["question_id"] not in skip]
        questions = sample(pool, a.per_type, a.seed)
    ids = ",".join(x["question_id"] for x in questions)
    tag = hashlib.sha256(
        f"{ids}|{a.model}|{a.query_prefix}|{a.passage_prefix}|{a.embedder}|{a.max_len}".encode()
    ).hexdigest()[:12]
    cache = Path(a.cache_dir)
    cache.mkdir(parents=True, exist_ok=True)
    qf, df = cache / f"lme_{tag}_q.npy", cache / f"lme_{tag}_d.npy"
    turns = [
        t["content"] for x in questions for sess in x["haystack_sessions"] for t in sess
    ]
    print(f"{len(questions)} questions, {len(turns)} turns, cache {tag}", flush=True)
    if qf.exists() and df.exists():
        Q, D = np.load(qf), np.load(df).astype(np.float32)
    else:
        enc = make_embedder(
            a.model, a.query_prefix, a.passage_prefix, a.embedder, a.max_len
        )
        Q = enc([x["question"] for x in questions], "query")
        D = enc(turns, "passage")
        np.save(qf, Q)
        np.save(df, D.astype(np.float16))
    assert len(D) == len(turns)

    s = Settings(weights=FusionWeights(cyrillic_scale=a.cyrillic_scale))
    rerank_on = [x for x in a.rerank_on.split(",") if x] if a.reranker else []
    systems = base_systems + [f"{x}+rerank" for x in rerank_on]
    metrics = ("NDCG@10", "R@1", "R@5", "MRR")
    res = {n: {m: [] for m in metrics} for n in systems}
    by_type = {n: collections.defaultdict(list) for n in systems}
    routes = collections.Counter()
    timings: list = []
    rows_out = []
    off = 0
    for qi, x in enumerate(questions):
        sid, created = [], []
        for s_id, date, sess in zip(
            x["haystack_session_ids"], x["haystack_dates"], x["haystack_sessions"]
        ):
            for _ in sess:
                sid.append(s_id)
                created.append(_ms(date))
        n = len(sid)
        texts = turns[off : off + n]
        corpus = Corpus(
            ids=[f"t{i}" for i in range(n)],
            texts=texts,
            vectors=D[off : off + n],
            created_at=created,
        )
        off += n
        to_sess = {f"t{i}": sid[i] for i in range(n)}
        gold = set(x["answer_session_ids"])
        now = _ms(x["question_date"])
        ranked = {}
        for name in base_systems:
            ranked[name], route = run_system(name, corpus, Q[qi], x["question"], s, now)
            if name == "auto":
                routes[route] += 1
        for base in rerank_on:
            ranked[f"{base}+rerank"] = apply_rerank(
                ranked[base],
                corpus,
                x["question"],
                model=a.reranker,
                onnx_file=a.reranker_onnx_file,
                top_k=a.rerank_top_k,
                strategy=a.rerank_strategy,
                threads=a.threads,
                timings=timings,
                ce_weight=a.rerank_weight,
            )
        row = {"id": x["question_id"], "type": x["question_type"]}
        for name, rk in ranked.items():
            sess = list(dict.fromkeys(to_sess[i] for i in rk))
            vals = {
                "NDCG@10": ndcg_at(sess, gold),
                "R@1": hit_at(sess, gold, 1),
                "R@5": hit_at(sess, gold, 5),
                "MRR": mrr(sess, gold),
            }
            for m, v in vals.items():
                res[name][m].append(v)
            by_type[name][x["question_type"]].append(vals["NDCG@10"])
            row[name] = vals["NDCG@10"]
        rows_out.append(row)

    print(f"\nLongMemEval-S retrieval, session level, {len(questions)} questions")
    print(
        f"model {a.model} ({a.embedder}, max_len {a.max_len}); auto routes {dict(routes)}"
    )
    print(table(res, metrics, baseline=a.baseline, ci_metric="NDCG@10"))
    print()
    print(table(res, metrics, baseline="embedding", ci_metric="NDCG@10"))
    types = sorted({x["question_type"] for x in questions})
    print("\nNDCG@10 by question type\n| system | " + " | ".join(types) + " |")
    print("|" + "---|" * (len(types) + 1))
    for name in systems:
        cells = [f"{np.mean(by_type[name][t]):.3f}" for t in types]
        print(f"| {name} | " + " | ".join(cells) + " |")
    if timings:
        print(
            f"\nrerank latency per query (top {a.rerank_top_k}, {a.threads} threads): "
            f"median {np.median(timings):.0f} ms, p95 {np.percentile(timings, 95):.0f} ms"
        )
    if a.out:
        Path(a.out).write_text(json.dumps(rows_out, indent=1) + "\n")


if __name__ == "__main__":
    main()
