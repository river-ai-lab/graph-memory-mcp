"""Query routing and weighted rank fusion (no language-specific resources).

Agents write facts and queries in their own words and language, so no single
retriever is reliable. ``search_mode="auto"`` routes each query to a small,
weighted fusion of retrievers:

* ``identifier``: the query has a quoted phrase or an identifier-like token
  (ticket id, run id, path, symbol). Embedding + exact phrase + BM25.
* ``typo``: a word of 4+ letters is not in the owner's vocabulary. Embedding +
  down-weighted trigram-fuzzy BM25 (exact terms keep full weight inside it,
  near-misses such as typos or other word forms are added).
* ``natural``: everything else. Embedding + down-weighted BM25.

Fusion is weighted Reciprocal Rank Fusion: ``sum_i w_i / (k + rank_i)``. RRF
ignores score scales (cosine vs BM25), and the weights keep a noisy lexical
list from outvoting a strong embedding ranking. Over-common query terms are
removed per owner by document frequency (``IndexStats.query_terms``), not by
a word list, and a keyword list whose best hit matches too little of the query
(``confidence`` below ``SEARCH_LEXICAL_MIN_CONFIDENCE``) is left out of the
fusion on the ``typo`` and ``natural`` routes. See docs/search.md.

All functions here are pure, so the offline benchmarks call the same code as
the MCP ``search`` handler.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Container, Dict, List, Mapping, Optional, Sequence, Tuple

from graph_memory_mcp.graph_memory.lexical_search import tokenize
from graph_memory_mcp.graph_memory.search_rank import hard_tokens

QUERY_KINDS = ("identifier", "typo", "natural")

_QUOTED = re.compile(r'"([^"]+)"')
# Identifier-like tokens: OPS-48200, gpu-7, v2.3.1, a/b/c paths, snake_case, in
# any script (a letter, a digit and a separator inside one token).
_IDENT = re.compile(r"\b(?=[\w./-]*\d)(?=[\w./-]*[^\W\d_])[^\W_][\w./-]*[-_./][\w./-]*")
_ALPHA = re.compile(r"^[^\W\d_]+$", re.UNICODE)


def identifiers(query: Optional[str]) -> List[str]:
    """Quoted phrases and identifier-like tokens, de-duplicated, case kept."""
    q = query or ""
    found: List[str] = []
    seen = set()
    for raw in [*_QUOTED.findall(q), *hard_tokens(q), *_IDENT.findall(q)]:
        item = raw.strip().strip(".,;:!?")
        key = item.lower()
        if item and key not in seen:
            seen.add(key)
            found.append(item)
    return found


def exact_query(query: Optional[str]) -> str:
    """Exact-mode query: quoted phrases if any, else the identifiers quoted."""
    q = query or ""
    if _QUOTED.search(q):
        return q
    idents = identifiers(q)
    if not idents:
        return q
    # Longest identifier only: exact mode ANDs phrases, and agents often add
    # a second, looser token (``deploy-job``) that the fact may not contain.
    return f'"{max(idents, key=len)}"'


def oov_terms(query: Optional[str], vocab: Container[str]) -> List[str]:
    """Alphabetic query words of 4+ letters missing from ``vocab``.

    These are typos, but also other word forms and words the owner never used,
    so the ``typo`` route stays a low-weight fallback.
    """
    return [
        t for t in tokenize(query) if len(t) >= 4 and _ALPHA.match(t) and t not in vocab
    ]


def classify_query(query: Optional[str], vocab: Container[str]) -> str:
    """One of QUERY_KINDS (see module docstring)."""
    if identifiers(query):
        return "identifier"
    if oov_terms(query, vocab):
        return "typo"
    return "natural"


@dataclass(frozen=True)
class FusionWeights:
    """Per-retriever RRF weights. Embedding is the reference (1.0)."""

    embedding: float = 1.0
    bm25: float = 0.3
    fuzzy: float = 0.3
    exact: float = 1.0
    identifier_bm25: float = 1.0

    def for_modes(self, modes: Sequence[str]) -> Dict[str, float]:
        table = {
            "embedding": self.embedding,
            "bm25": self.bm25,
            "fuzzy": self.fuzzy,
            "exact": self.exact,
        }
        return {m: table[m] for m in modes}


@dataclass
class SearchPlan:
    kind: str
    weights: Dict[str, float]
    exact_query: str

    @property
    def modes(self) -> Tuple[str, ...]:
        return tuple(m for m, w in self.weights.items() if w > 0)


def plan_auto(
    query: Optional[str],
    vocab: Container[str],
    weights: FusionWeights = FusionWeights(),
) -> SearchPlan:
    """Routing for ``search_mode="auto"``."""
    kind = classify_query(query, vocab)
    if kind == "identifier":
        w = {
            "embedding": weights.embedding,
            "exact": weights.exact,
            "bm25": weights.identifier_bm25,
        }
    elif kind == "typo":
        # Fuzzy BM25 keeps exact-term hits at full weight, so it replaces BM25.
        w = {"embedding": weights.embedding, "fuzzy": weights.fuzzy}
    else:
        w = {"embedding": weights.embedding, "bm25": weights.bm25}
    return SearchPlan(
        kind=kind,
        weights=w,
        exact_query=exact_query(query),
    )


def weighted_rrf(
    rankings: Mapping[str, Sequence[str]],
    weights: Mapping[str, float],
    k: int = 60,
) -> Dict[str, float]:
    """Weighted reciprocal rank fusion over ranked id lists (rank from 1)."""
    scores: Dict[str, float] = defaultdict(float)
    for name, ranking in rankings.items():
        w = float(weights.get(name, 1.0))
        if w <= 0:
            continue
        for rank, node_id in enumerate(ranking, start=1):
            scores[node_id] += w / (k + rank)
    return dict(scores)


def fused_order(
    rankings: Mapping[str, Sequence[str]],
    weights: Mapping[str, float],
    k: int = 60,
    tie_break: Optional[Mapping[str, float]] = None,
) -> List[Tuple[str, float]]:
    """(id, score) sorted by fused score, then ``tie_break`` (higher first), then id."""
    scores = weighted_rrf(rankings, weights, k)
    tb = tie_break or {}
    return sorted(
        scores.items(), key=lambda kv: (-kv[1], -float(tb.get(kv[0], 0.0)), kv[0])
    )
