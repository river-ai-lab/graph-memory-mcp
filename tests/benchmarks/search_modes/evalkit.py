"""Shared offline retrieval harness (no graph DB, no chat LLM).

Each system mirrors ``mcp_handlers_search.search`` with in-memory stores:
the embedding list is cosine over normalized vectors followed by the server's
identifier/recency blend (``search_rank.rerank_results``), lexical lists come
from ``LexicalIndex`` and fusion/routing from ``hybrid_search``. Keep this in
sync with the handler when the handler changes.

Systems:

* ``embedding@old`` — pre-iteration default: embedding with recency weight
  0.10 on every query.
* ``embedding`` — embedding, recency only for latest/current queries.
* ``hybrid@old`` — pre-iteration hybrid: equal-weight RRF of embedding and raw
  BM25 (stopwords kept, BM25 list as long as the embedding list).
* ``hybrid`` — weighted RRF (BM25 0.3), stopword-free BM25, list cap 30.
* ``auto`` — routed fusion (identifier / typo / natural), the new default.
* ``<system>+rerank`` — optional cross-encoder over the top ``rerank_top_k``.
"""

from __future__ import annotations

import math
import random
import statistics
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence

import numpy as np

from graph_memory_mcp.graph_memory.hybrid_search import (
    FusionWeights,
    fused_order,
    plan_auto,
)
from graph_memory_mcp.graph_memory.lexical_search import IndexStats, LexicalIndex
from graph_memory_mcp.graph_memory.search_rank import rerank_results

BASE_SYSTEMS = ("embedding@old", "embedding", "hybrid@old", "hybrid", "auto")


def add_variant_args(ap) -> None:
    ap.add_argument(
        "--variants",
        default="",
        help="extra diagnostic systems, comma separated: bm25, fuzzy (keyword "
        "retriever alone)",
    )
    ap.add_argument("--baseline", default="embedding@old", help="CI reference system")
    ap.add_argument(
        "--max-df",
        type=float,
        default=None,
        help="query-term document-frequency cutoff (default SEARCH_QUERY_TERM_MAX_DF)",
    )
    ap.add_argument("--min-docs", type=int, default=None)
    ap.add_argument(
        "--min-confidence",
        type=float,
        default=0.5,
        help="drop the BM25/fuzzy list of non-identifier auto routes below this confidence",
    )


def systems_from(variants: str) -> List[str]:
    extra = [v.strip() for v in variants.split(",") if v.strip()]
    for v in extra:
        if v not in ("bm25", "fuzzy"):
            raise SystemExit(f"unknown system {v!r}")
    return list(BASE_SYSTEMS) + extra


def settings_from(a) -> "Settings":
    s = Settings()
    if a.max_df is not None:
        s.max_df_ratio = a.max_df
    if a.min_docs is not None:
        s.min_docs = a.min_docs
    s.min_confidence = a.min_confidence
    return s


@dataclass
class Settings:
    limit: int = 10
    similarity_threshold: float = 0.55
    lexical_weight: float = 0.35
    old_recency_weight: float = 0.10
    recency_weight: float = 0.0
    recency_intent_weight: float = 0.10
    half_life_days: float = 14.0
    weights: FusionWeights = field(default_factory=FusionWeights)
    rrf_k: int = 60
    lexical_candidates: int = 30
    max_df_ratio: float = 0.3
    min_docs: int = 50
    min_confidence: float = 0.5

    @property
    def candidate_limit(self) -> int:
        return max(self.limit * 5, self.limit)


@dataclass
class Corpus:
    """One searchable store: ids, texts, unit vectors, optional created_at (ms)."""

    ids: List[str]
    texts: List[str]
    vectors: np.ndarray
    created_at: Optional[List[int]] = None
    index: LexicalIndex = field(init=False)

    def __post_init__(self) -> None:
        self.index = LexicalIndex.build(
            [
                [i, "Fact", t, None, None, "{}", 0.0]
                for i, t in zip(self.ids, self.texts)
            ]
        )
        self.stats = IndexStats([self.index])
        self._pos = {i: n for n, i in enumerate(self.ids)}

    def text(self, node_id: str) -> str:
        return self.texts[self._pos[node_id]]


def _dense(
    corpus: Corpus,
    qvec: np.ndarray,
    query: str,
    s: Settings,
    recency_weight: float,
    now_ms: int,
) -> List[Dict]:
    sims = corpus.vectors @ qvec
    order = np.argsort(-sims)[: s.candidate_limit]
    rows = []
    for i in order:
        if sims[i] < s.similarity_threshold:
            break
        rows.append(
            {
                "node_id": corpus.ids[i],
                "text": corpus.texts[i],
                "similarity": float(sims[i]),
                "created_at": corpus.created_at[i] if corpus.created_at else None,
            }
        )
    return rerank_results(
        rows,
        query=query,
        now_ms=now_ms,
        lexical_weight=s.lexical_weight,
        recency_weight=recency_weight,
        half_life_days=s.half_life_days,
    )


def _lex(corpus: Corpus, query: str, mode: str, limit: int) -> List[str]:
    return [row[0] for row, _ in corpus.index.search(query, mode, limit)]


def lexical_query(corpus: Corpus, query: str, s: Settings) -> str:
    return " ".join(
        corpus.stats.query_terms(
            query, max_df_ratio=s.max_df_ratio, min_docs=s.min_docs
        )
    )


def run_system(
    name: str,
    corpus: Corpus,
    qvec: np.ndarray,
    query: str,
    s: Settings,
    now_ms: Optional[int] = None,
    prefer_recent: bool = False,
) -> tuple[List[str], str]:
    """Ranked node ids for one base system, plus the auto route (or '')."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    cand = s.candidate_limit
    if name in ("bm25", "fuzzy"):  # keyword retriever alone (diagnostic)
        return _lex(corpus, lexical_query(corpus, query, s), name, cand), ""
    if name == "embedding@old":
        rows = _dense(corpus, qvec, query, s, s.old_recency_weight, now_ms)
        return [r["node_id"] for r in rows], ""
    recency_w = s.recency_intent_weight if prefer_recent else s.recency_weight
    dense_rows = _dense(corpus, qvec, query, s, recency_w, now_ms)
    dense = [r["node_id"] for r in dense_rows]
    recency = {r["node_id"]: r["recency"] for r in dense_rows}
    if name == "embedding":
        return dense, ""
    if name == "hybrid@old":
        old_rows = _dense(corpus, qvec, query, s, s.old_recency_weight, now_ms)
        lists = {
            "embedding": [r["node_id"] for r in old_rows],
            "bm25": _lex(corpus, query, "bm25", cand),
        }
        order = fused_order(lists, {"embedding": 1.0, "bm25": 1.0}, k=60)
        return [i for i, _ in order[:cand]], ""
    lex_cap = min(cand, s.lexical_candidates)
    lq = lexical_query(corpus, query, s)
    lists: Dict[str, List[str]] = {"embedding": dense}
    if name == "hybrid":
        weights = s.weights.for_modes(("embedding", "bm25"))
        lists["bm25"] = _lex(corpus, lq, "bm25", lex_cap)
        route = ""
    elif name == "auto":
        plan = plan_auto(query, corpus.stats, s.weights)
        weights, route = dict(plan.weights), plan.kind
        for mode in plan.modes:
            if mode == "embedding":
                continue
            if mode == "exact":
                lists[mode] = _lex(corpus, plan.exact_query, mode, lex_cap)
                continue
            hits, conf = corpus.index.search_scored(lq, mode, lex_cap)
            lists[mode] = [row[0] for row, _ in hits]
            if route != "identifier" and conf < s.min_confidence:
                weights.pop(mode, None)
                lists.pop(mode)
    else:
        raise ValueError(name)
    order = fused_order(lists, weights, k=s.rrf_k, tie_break=recency)
    return [i for i, _ in order[:cand]], route


def apply_rerank(
    ranked: List[str],
    corpus: Corpus,
    query: str,
    *,
    model: Optional[str],
    onnx_file: Optional[str],
    top_k: int,
    strategy: str,
    threads: int,
    timings: List[float],
    ce_weight: float = 1.0,
) -> List[str]:
    from graph_memory_mcp.graph_memory.reranker import rerank

    rows = [{"node_id": i, "text": corpus.text(i)} for i in ranked]
    t = time.perf_counter()
    out = rerank(
        query,
        rows,
        model_name=model,
        top_k=top_k,
        strategy=strategy,
        threads=threads,
        onnx_file=onnx_file,
        ce_weight=ce_weight,
    )
    timings.append((time.perf_counter() - t) * 1000)
    return [r["node_id"] for r in out]


# ---------------------------------------------------------------- metrics


def mrr(ranked: Sequence[str], gold: set) -> float:
    for rank, item in enumerate(ranked, start=1):
        if item in gold:
            return 1.0 / rank
    return 0.0


def recall_at(ranked: Sequence[str], gold: set, k: int) -> float:
    return len(set(ranked[:k]) & gold) / len(gold) if gold else 0.0


def hit_at(ranked: Sequence[str], gold: set, k: int) -> float:
    return float(bool(set(ranked[:k]) & gold))


def ndcg_at(ranked: Sequence[str], gold: set, k: int = 10) -> float:
    dcg = sum(1 / math.log2(i + 2) for i, x in enumerate(ranked[:k]) if x in gold)
    idcg = sum(1 / math.log2(i + 2) for i in range(min(len(gold), k)))
    return dcg / idcg if idcg else 0.0


def paired_bootstrap(
    a: Sequence[float], b: Sequence[float], n: int = 5000, seed: int = 0
) -> tuple[float, float, float]:
    """Mean of (a - b) and its 95% percentile bootstrap interval."""
    diff = np.asarray(a, dtype=float) - np.asarray(b, dtype=float)
    if not len(diff):
        return 0.0, 0.0, 0.0
    rng = random.Random(seed)
    m = len(diff)
    means = sorted(
        float(diff[[rng.randrange(m) for _ in range(m)]].mean()) for _ in range(n)
    )
    return float(diff.mean()), means[int(0.025 * n)], means[int(0.975 * n) - 1]


def fmt_ci(delta: tuple[float, float, float]) -> str:
    d, lo, hi = delta
    star = "*" if lo > 0 or hi < 0 else " "
    return f"{d:+.3f} [{lo:+.3f}, {hi:+.3f}]{star}"


def table(
    per_system: Dict[str, Dict[str, List[float]]],
    metrics: Sequence[str],
    baseline: str,
    ci_metric: str,
) -> str:
    """Markdown table: mean per metric, plus paired CI of ``ci_metric`` vs baseline."""
    head = (
        "| system | n | "
        + " | ".join(metrics)
        + f" | Δ{ci_metric} vs {baseline} (95% CI) |"
    )
    lines = [head, "|" + "---|" * (len(metrics) + 3)]
    for name, vals in per_system.items():
        n = len(vals[metrics[0]])
        cells = [
            f"{statistics.fmean(vals[m]):.3f}" if vals[m] else "-" for m in metrics
        ]
        ci = (
            "—"
            if name == baseline
            else fmt_ci(
                paired_bootstrap(vals[ci_metric], per_system[baseline][ci_metric])
            )
        )
        lines.append(f"| {name} | {n} | " + " | ".join(cells) + f" | {ci} |")
    return "\n".join(lines)


def make_embedder(
    model: str, query_prefix: str, passage_prefix: str, backend: str, max_len: int
) -> Callable[[List[str], str], np.ndarray]:
    """Return encode(texts, kind) -> unit vectors.

    ``backend=repo`` uses the server's EmbeddingService (ONNX by default);
    ``backend=st`` uses sentence-transformers with ``max_len`` truncation
    (faster on long chat turns; needs the torch extra).
    """
    if backend == "st":
        from sentence_transformers import SentenceTransformer

        st = SentenceTransformer(model, device="cpu")
        st.max_seq_length = max_len

        def enc(texts: List[str], kind: str) -> np.ndarray:
            pre = query_prefix if kind == "query" else passage_prefix
            return np.asarray(
                st.encode(
                    [pre + t for t in texts], batch_size=32, normalize_embeddings=True
                ),
                dtype=np.float32,
            )

        return enc
    from graph_memory_mcp.graph_memory.embedding_service import EmbeddingService

    svc = EmbeddingService(
        model, query_prefix=query_prefix, passage_prefix=passage_prefix, backend="onnx"
    )

    def enc_repo(texts: List[str], kind: str) -> np.ndarray:
        out = []
        for start in range(0, len(texts), 64):
            out.extend(svc.get_embeddings_batch(texts[start : start + 64], kind=kind))
        mat = np.asarray(out, dtype=np.float32)
        return mat / np.clip(np.linalg.norm(mat, axis=1, keepdims=True), 1e-9, None)

    return enc_repo
