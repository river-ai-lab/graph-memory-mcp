"""Query routing, stopword-aware lexical queries and weighted rank fusion.

Agents write facts and queries in their own words and language, so no single
retriever is reliable. ``search_mode="auto"`` routes each query to a small,
weighted fusion of retrievers:

* ``identifier``: the query has a quoted phrase or a distinctive token
  (ticket id, run id, path, symbol). Embedding + exact phrase + BM25.
* ``typo``: a content word (4+ letters) is not in the owner's vocabulary.
  Embedding + down-weighted trigram-fuzzy BM25 (exact terms keep full
  weight inside it, near-misses such as typos or inflections are added).
* ``natural``: everything else. Embedding + down-weighted BM25.

Fusion is weighted Reciprocal Rank Fusion: ``sum_i w_i / (k + rank_i)``. RRF
ignores score scales (cosine vs BM25), and the weights keep a noisy lexical
list from outvoting a strong embedding ranking. BM25 queries drop English and
Russian stopwords, which otherwise dominate BM25 on conversational text.

All functions here are pure, so the offline benchmarks call the same code as
the MCP ``search`` handler.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field, replace
from typing import Container, Dict, List, Mapping, Optional, Sequence, Tuple

from graph_memory_mcp.graph_memory.lexical_search import tokenize
from graph_memory_mcp.graph_memory.search_rank import hard_tokens

QUERY_KINDS = ("identifier", "typo", "natural")

STOPWORDS_EN = frozenset(
    """
    a about above after again against all also am an and any are as at be
    because been before being below between both but by can could did do does
    doing done down during each else ever few for from further get got had has
    have having he her here hers herself him himself his how i if in into is it
    its itself just let like me more most much must my myself no nor not now of
    off on once only or other ought our ours ourselves out over own please same
    shall she should so some such than that the their theirs them themselves
    then there these they this those through to too under until up upon us very
    was we were what whatever when where whether which while who whom whose why
    will with within without would yet you your yours yourself yourselves s t d
    ll m re ve don doesn didn isn aren wasn weren won wouldn shouldn couldn
    tell know remember recall say said mention mentioned
    """.split()
)
# Note: words such as "now", "current" and "latest" are stopwords for BM25
# but still drive the recency intent detection below.
STOPWORDS_RU = frozenset(
    """
    сейчас теперь а без более бы был была были было быть в вам вас ведь весь во вот все всё
    всего всех вы где да даже для до его ее её ей ему если есть еще ещё же за
    здесь и из или им их к как какая какие какой каких ко когда кто ли либо мне
    может мы на над надо наш не него нее неё нет ни них но ну о об однако он она
    они оно от очень по под при про с со так также такой там те тем то того
    тоже той только том ты у уже хотя чего чей чем что чтобы чье чья эта эти
    это этого этой этом этот я мой моя мое моё мои меня мной нам нас нами себя
    свой своя свое своё свои который которая которое которые которых сколько
    почему зачем где куда откуда какое каким какую ли бы же вообще расскажи
    скажи напомни помнишь известно знаешь
    """.split()
)
STOPWORDS = STOPWORDS_EN | STOPWORDS_RU

_QUOTED = re.compile(r'"([^"]+)"')
# Identifier-like tokens: OPS-48200, gpu-7, v2.3.1, a/b/c paths, snake_case.
_IDENT = re.compile(
    r"(?i)\b(?=[\w./-]*\d)(?=[\w./-]*[a-z])[a-z0-9][\w./-]*[-_./][\w./-]*"
)
_ALPHA = re.compile(r"^[^\W\d_]+$", re.UNICODE)

_RECENCY_EN = re.compile(
    r"(?i)\b(latest|newest|most recent|recent(ly)?|current(ly)?|now|today|"
    r"nowadays|these days|at the moment|as of|still|anymore|any more|last)\b"
)
_RECENCY_RU = re.compile(
    r"(?i)(последн|текущ|сейчас|теперь|недавн|нынешн|актуальн|свеж|новейш|"
    r"на данный момент|в данный момент|до сих пор|всё ещё|все еще|всё еще|"
    r"больше не|сегодня)"
)


def content_terms(query: Optional[str], *, drop_stopwords: bool = True) -> List[str]:
    """Lower-cased query tokens without stopwords (all tokens if none are left)."""
    terms = tokenize(query)
    if not drop_stopwords:
        return terms
    kept = [t for t in terms if t not in STOPWORDS]
    return kept or terms


def lexical_query(query: Optional[str], *, drop_stopwords: bool = True) -> str:
    """BM25/fuzzy query string: content terms joined by spaces."""
    return " ".join(content_terms(query, drop_stopwords=drop_stopwords))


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
    """Alphabetic content terms of 4+ letters missing from ``vocab``.

    These are typos, but also inflected forms (Russian cases) and words the
    owner never used, so the ``typo`` route stays a low-weight fallback.
    """
    vocab_set = vocab
    return [
        t
        for t in content_terms(query)
        if len(t) >= 4 and _ALPHA.match(t) and t not in STOPWORDS and t not in vocab_set
    ]


def classify_query(query: Optional[str], vocab: Container[str]) -> str:
    """One of QUERY_KINDS (see module docstring)."""
    if identifiers(query):
        return "identifier"
    if oov_terms(query, vocab):
        return "typo"
    return "natural"


_CYR_LETTER = re.compile(r"[а-яёА-ЯЁ]")
_LATIN_WORD = re.compile(r"[a-zA-Z]{3,}")


def is_cyrillic(query: Optional[str]) -> bool:
    """True for Cyrillic queries without a Latin word (a rare Latin tool name
    inside a Russian question is exactly what keyword search is good at)."""
    q = query or ""
    return bool(_CYR_LETTER.search(q)) and not _LATIN_WORD.search(q)


def wants_recency(query: Optional[str]) -> bool:
    """True for 'latest / current / now'-style questions (English and Russian)."""
    q = query or ""
    return bool(_RECENCY_EN.search(q) or _RECENCY_RU.search(q))


@dataclass(frozen=True)
class FusionWeights:
    """Per-retriever RRF weights. Embedding is the reference (1.0)."""

    embedding: float = 1.0
    bm25: float = 0.3
    fuzzy: float = 0.3
    exact: float = 1.0
    identifier_bm25: float = 1.0
    # Multiplier for bm25/fuzzy when the query is mostly Cyrillic.
    cyrillic_scale: float = 0.0

    def for_query(self, query: Optional[str]) -> "FusionWeights":
        """Weights adjusted for the query script (see ``cyrillic_scale``)."""
        if self.cyrillic_scale == 1.0 or not is_cyrillic(query):
            return self
        return replace(
            self,
            bm25=self.bm25 * self.cyrillic_scale,
            fuzzy=self.fuzzy * self.cyrillic_scale,
        )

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
    lexical_query: str
    exact_query: str
    recency: bool = False
    notes: List[str] = field(default_factory=list)

    @property
    def modes(self) -> Tuple[str, ...]:
        return tuple(m for m, w in self.weights.items() if w > 0)


def plan_auto(
    query: Optional[str],
    vocab: Container[str],
    weights: FusionWeights = FusionWeights(),
    *,
    drop_stopwords: bool = True,
) -> SearchPlan:
    """Routing for ``search_mode="auto"``."""
    weights = weights.for_query(query)
    if not identifiers(query) and weights.bm25 <= 0 and weights.fuzzy <= 0:
        kind = "natural"  # no keyword retriever would run: skip the vocabulary
    else:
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
        lexical_query=lexical_query(query, drop_stopwords=drop_stopwords),
        exact_query=exact_query(query),
        recency=wants_recency(query),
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
