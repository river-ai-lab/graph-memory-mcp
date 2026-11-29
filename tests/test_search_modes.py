"""search_mode: exact, fuzzy, bm25, hybrid on both stores; lexical index unit tests."""

from __future__ import annotations

import uuid

import pytest

from graph_memory_mcp.graph_memory.lexical_search import (
    LexicalIndex,
    normalize_hybrid_modes,
    normalize_search_mode,
    rrf_fuse,
)
from graph_memory_mcp.graph_memory.mcp_handlers_nodes import create_node
from graph_memory_mcp.graph_memory.mcp_handlers_search import search

ROWS = [
    [
        "a",
        "Fact",
        "Deploy job RUN_20250301T101500Z failed on node gpu-7",
        None,
        1,
        "{}",
        0.0,
    ],
    ["b", "Fact", "The billing service moved to PostgreSQL 16", None, 1, "{}", 0.0],
    [
        "c",
        "Fact",
        "Kubernetes cluster autoscaler limits set to 48Gi",
        None,
        1,
        "{}",
        0.0,
    ],
    ["d", "Fact", "Alice prefers dark roast coffee", None, 1, "{}", 0.0],
]


def _ids(hits):
    return [row[0] for row, _ in hits]


@pytest.mark.nodb
def test_bm25_ranks_keyword_match_first():
    idx = LexicalIndex.build(ROWS)
    assert _ids(idx.search("billing postgresql", "bm25", 10))[0] == "b"
    assert idx.search("nothing matches here", "bm25", 10) == []


@pytest.mark.nodb
def test_fuzzy_tolerates_typos_bm25_does_not():
    idx = LexicalIndex.build(ROWS)
    assert idx.search("kubernetis autoscaller", "bm25", 10) == []
    assert _ids(idx.search("kubernetis autoscaller", "fuzzy", 10))[0] == "c"


@pytest.mark.nodb
def test_exact_requires_phrase():
    idx = LexicalIndex.build(ROWS)
    assert _ids(idx.search("dark roast", "exact", 10)) == ["d"]
    assert idx.search("roast dark", "exact", 10) == []
    assert _ids(idx.search('"gpu-7" "deploy job"', "exact", 10)) == ["a"]


@pytest.mark.nodb
def test_mode_parsing_and_rrf():
    assert normalize_search_mode(None) == "embedding"
    assert normalize_search_mode("vector") == "embedding"
    assert normalize_search_mode("BM25") == "bm25"
    with pytest.raises(ValueError):
        normalize_search_mode("magic")
    assert normalize_hybrid_modes(None) == ("embedding", "bm25")
    with pytest.raises(ValueError):
        normalize_hybrid_modes(["hybrid"])
    fused = rrf_fuse([["x", "y"], ["y", "z"]])
    assert max(fused, key=fused.get) == "y"


def test_search_modes_on_store(memory_backend):
    cfg, db = memory_backend.config, memory_backend.db
    owner = f"pytest_modes_{uuid.uuid4().hex[:8]}"
    texts = [r[2] for r in ROWS]
    ids = {}
    for t in texts:
        r = create_node(db, cfg, text=t, owner_id=owner, auto_link=False)
        ids[t] = r["node"]["node_id"]
    try:
        default = search(
            db, cfg, query="which coffee does alice prefer", owner_id=owner
        )
        assert default["route"] == "typo"  # "prefer" is not in the vocabulary
        assert default["results"][0]["node_id"] == ids[texts[3]]
        default = search(db, cfg, query="alice coffee", owner_id=owner)
        assert default["route"] == "natural"
        assert default["results"][0]["node_id"] == ids[texts[3]]
        explicit = search(
            db, cfg, query="coffee preferences", owner_id=owner, search_mode="embedding"
        )
        assert "route" not in explicit
        assert explicit["results"][0]["node_id"] == ids[texts[3]]

        r = search(db, cfg, query="what failed on gpu-7", owner_id=owner)
        assert r["route"] == "identifier"
        assert r["results"][0]["node_id"] == ids[texts[0]]
        assert "exact" in r["results"][0]["match"]

        r = search(db, cfg, query="kubernetis autoscaller limits", owner_id=owner)
        assert r["route"] == "typo"
        assert r["results"][0]["node_id"] == ids[texts[2]]

        r = search(
            db, cfg, query="RUN_20250301T101500Z", owner_id=owner, search_mode="exact"
        )
        assert [x["node_id"] for x in r["results"]] == [ids[texts[0]]]
        assert r["results"][0]["match"] == "exact"

        r = search(
            db, cfg, query="postgres billing", owner_id=owner, search_mode="bm25"
        )
        assert r["results"][0]["node_id"] == ids[texts[1]]

        r = search(
            db, cfg, query="kubernetis autoscaller", owner_id=owner, search_mode="fuzzy"
        )
        assert r["results"][0]["node_id"] == ids[texts[2]]

        r = search(
            db, cfg, query="billing database", owner_id=owner, search_mode="hybrid"
        )
        assert r["results"][0]["node_id"] == ids[texts[1]]
        assert "score" in r["results"][0]

        # A write must be visible to the cached lexical index.
        new = create_node(
            db, cfg, text="Zebra migration finished", owner_id=owner, auto_link=False
        )
        r = search(db, cfg, query="zebra", owner_id=owner, search_mode="bm25")
        assert [x["node_id"] for x in r["results"]] == [new["node"]["node_id"]]

        bad = search(db, cfg, query="x", owner_id=owner, search_mode="nope")
        assert bad["success"] is False
    finally:
        db.delete_owner_graph(owner)


@pytest.mark.nodb
def test_reranker_orders_relevant_first():
    """Cross-encoder puts the on-topic text first (skips if the model is unavailable)."""
    from graph_memory_mcp.graph_memory import reranker

    try:
        reranker.load_reranker(None)
    except Exception as exc:  # offline CI, no cached model
        pytest.skip(f"reranker model unavailable: {exc}")
    results = [
        {"node_id": "a", "text": "The cafeteria serves lunch at noon."},
        {"node_id": "b", "text": "Postgres was upgraded to version 16 in March."},
    ]
    out = reranker.rerank(
        "which postgres version do we run",
        results,
        model_name=None,
        top_k=10,
        strategy="replace",
    )
    assert out[0]["node_id"] == "b"
    assert "rerank_score" in out[0]


@pytest.mark.nodb
def test_rerank_strategies_without_model():
    """RRF/protect fuse first-stage order with CE scores; no ONNX load."""
    from graph_memory_mcp.graph_memory.reranker import (
        apply_strategy,
        normalize_rerank_strategy,
        rerank,
    )

    assert normalize_rerank_strategy(None) == "rrf"
    assert normalize_rerank_strategy("replace") == "replace"
    with pytest.raises(ValueError):
        normalize_rerank_strategy("magic")

    # First-stage order prefers a; CE prefers b.
    head = [
        {"node_id": "a", "text": "Ticket OPS-48200 was closed after a cache fix."},
        {"node_id": "b", "text": "The cafeteria serves lunch at noon."},
        {"node_id": "c", "text": "Unrelated note about weather."},
    ]
    # CE wants b first, then c, then a (would demote the ticket).
    scores = [-5.0, 9.0, 1.0]
    replaced = apply_strategy("OPS-48200 cache", head, scores, strategy="replace")
    assert [r["node_id"] for r in replaced] == ["b", "c", "a"]

    # Clear CE margin (>= 2.0): gated follows CE.
    gated_clear = apply_strategy(
        "OPS-48200 cache", head, scores, strategy="gated", gate_margin=2.0
    )
    assert [r["node_id"] for r in gated_clear] == ["b", "c", "a"]
    assert gated_clear[0]["rerank_gated"] is True

    # Flat CE scores: gated keeps first-stage order.
    flat = [0.1, 0.2, 0.15]
    gated_flat = apply_strategy(
        "OPS-48200 cache", head, flat, strategy="gated", gate_margin=2.0
    )
    assert [r["node_id"] for r in gated_flat] == ["a", "b", "c"]
    assert gated_flat[0]["rerank_gated"] is False

    rrfd = apply_strategy("OPS-48200 cache", head, scores, strategy="rrf")
    # a keeps first-stage credit so it should not fall to last.
    assert rrfd[0]["node_id"] in ("a", "b")
    assert "rerank_fuse" in rrfd[0]

    protected = apply_strategy("OPS-48200 cache", head, scores, strategy="protect")
    assert protected[0]["node_id"] == "a"

    # Public API accepts injected scores (unit-test path).
    out = rerank(
        "OPS-48200 cache",
        head,
        model_name=None,
        top_k=10,
        strategy="protect",
        scores=scores,
    )
    assert out[0]["node_id"] == "a"
    assert out[0]["rerank_score"] == -5.0


@pytest.mark.nodb
def test_rerank_strategy_config_default():
    from graph_memory_mcp.config import MCPServerConfig

    cfg = MCPServerConfig()
    assert cfg.search_reranker_enabled is False
    assert cfg.search_rerank_strategy == "rrf"
    assert cfg.search_rerank_gate_margin is None
    assert cfg.default_search_mode == "auto"


@pytest.mark.nodb
def test_rerank_skip_and_small_pool_keep_tail():
    from graph_memory_mcp.graph_memory.reranker import rerank, should_skip

    rows = [
        {"node_id": n, "text": n, "similarity": s}
        for n, s in [("a", 0.90), ("b", 0.80), ("c", 0.79), ("d", 0.70)]
    ]
    assert should_skip(rows, 0.05)
    assert not should_skip(rows, 0.0)
    assert not should_skip([{"node_id": "x"}, {"node_id": "y"}], 0.05)
    # Skip returns the same list without loading the model.
    assert (
        rerank("q", rows, model_name="no/such-model", top_k=2, skip_sim_gap=0.05)
        is rows
    )
    # Small pool reorders only the head; tail kept in order, nothing dropped.
    out = rerank(
        "q", rows, model_name=None, top_k=2, strategy="replace", scores=[0.0, 5.0]
    )
    assert [r["node_id"] for r in out] == ["b", "a", "c", "d"]


@pytest.mark.nodb
def test_rerank_speed_config_defaults():
    from graph_memory_mcp.config import MCPServerConfig

    cfg = MCPServerConfig()
    assert cfg.search_reranker_threads == 2
    assert cfg.search_rerank_skip_sim_gap == 0.0
    assert cfg.search_rerank_top_k == 10


@pytest.mark.nodb
def test_rerank_top10_keeps_tail_with_large_limit():
    """With 25 candidates and top_k=10, only the head is reordered."""
    from graph_memory_mcp.graph_memory.reranker import rerank

    rows = [{"node_id": f"n{i:02d}", "text": f"t{i}"} for i in range(25)]
    scores = [float(i) for i in range(10)]  # CE prefers the 10th head item
    out = rerank("q", rows, model_name=None, top_k=10, strategy="rrf", scores=scores)
    assert len(out) == 25
    assert sorted(r["node_id"] for r in out[:10]) == [f"n{i:02d}" for i in range(10)]
    assert [r["node_id"] for r in out[10:]] == [f"n{i:02d}" for i in range(10, 25)]
    assert all("rerank_score" not in r for r in out[10:])


@pytest.mark.nodb
def test_query_routing_is_language_agnostic():
    from graph_memory_mcp.graph_memory.hybrid_search import (
        classify_query,
        exact_query,
        plan_auto,
    )

    vocab = {"alice", "prefers", "coffee", "budget", "project", "orion", "бюджет"}
    assert classify_query("OPS-48200", vocab) == "identifier"
    assert classify_query("задача OPS-48217", vocab) == "identifier"
    assert classify_query("файл отчёт-2024.xlsx", vocab) == "identifier"
    assert classify_query('notes about "dark roast"', vocab) == "identifier"
    assert classify_query("what does alice prefer", vocab) == "typo"
    assert classify_query("alice coffee", vocab) == "natural"
    assert classify_query("бюджет", vocab) == "natural"
    assert classify_query("бюджэт", vocab) == "typo"
    assert classify_query("to be or not", vocab) == "natural"  # < 4 letters / no OOV
    assert exact_query("what happened with OPS-48200 today") == '"OPS-48200"'

    plan = plan_auto("alice coffee", vocab)
    assert plan.kind == "natural"
    assert plan.weights == {"embedding": 1.0, "bm25": 0.3}
    assert plan_auto("alise cofee", vocab).modes == ("embedding", "fuzzy")
    assert set(plan_auto("OPS-48200", vocab).modes) == {"embedding", "exact", "bm25"}


@pytest.mark.nodb
def test_query_terms_drop_over_common_tokens_statistically():
    from graph_memory_mcp.graph_memory.lexical_search import IndexStats

    def row(i, text):
        return [f"n{i}", "Fact", text, None, 1, "{}", 0.0]

    rows = [row(i, f"the report number{i} шаблон") for i in range(60)]
    rows += [row(100 + i, f"alpha beta{i} report") for i in range(40)]
    stats = IndexStats([LexicalIndex.build(rows)])
    assert stats.n_docs == 100 and stats.df("the") == 60 and "шаблон" in stats
    kw = dict(max_df_ratio=0.3, min_docs=50)
    # "the" (60%) and "report" (100%) are dropped, the rare term is kept
    assert stats.query_terms("the report number7", **kw) == ["number7"]
    assert stats.query_terms("отчёт шаблон", **kw) == ["отчёт"]  # unseen term kept
    # nothing is left: keep everything
    assert stats.query_terms("the report", **kw) == ["the", "report"]
    # disabled: ratio 1.0, or a corpus below min_docs
    assert stats.query_terms("the report number7", max_df_ratio=1.0, min_docs=50) == [
        "the",
        "report",
        "number7",
    ]
    assert stats.query_terms("the report number7", max_df_ratio=0.3, min_docs=500) == [
        "the",
        "report",
        "number7",
    ]
    small = IndexStats([LexicalIndex.build(rows[:10])])
    assert small.query_terms("the report", **kw) == ["the", "report"]


@pytest.mark.nodb
def test_search_scored_confidence():
    index = LexicalIndex.build(ROWS)
    hits, strong = index.search_scored("kubernetes autoscaler limits", "bm25", 5)
    assert _ids(hits)[0] == "c"
    hits, weak = index.search_scored("kubernetes zebra unicorn giraffe", "bm25", 5)
    assert _ids(hits)[0] == "c" and 0 < weak < strong <= 1.0
    assert index.search_scored("zebra", "bm25", 5) == ([], 0.0)
    assert index.search_scored('"gpu-7"', "exact", 5)[1] == 1.0


@pytest.mark.nodb
def test_prefer_recent_is_an_explicit_parameter():
    import inspect

    from graph_memory_mcp.config import MCPServerConfig
    from graph_memory_mcp.graph_memory import hybrid_search

    assert not hasattr(hybrid_search, "wants_recency")
    assert "prefer_recent" in inspect.signature(search).parameters
    fields = MCPServerConfig.model_fields  # defaults, independent of a local .env
    assert fields["search_recency_weight"].default == 0.0
    assert fields["search_recency_intent_weight"].default > 0
    assert fields["search_lexical_min_confidence"].default == 0.5


@pytest.mark.nodb
def test_weighted_rrf_keeps_strong_embedding_hit():
    from graph_memory_mcp.graph_memory.hybrid_search import fused_order, weighted_rrf

    lists = {"embedding": ["a", "b"], "bm25": ["z", "y"]}
    scores = weighted_rrf(lists, {"embedding": 1.0, "bm25": 0.3}, k=60)
    assert scores["a"] == pytest.approx(1 / 61)
    assert scores["z"] == pytest.approx(0.3 / 61)
    # A lexical-only hit cannot outrank the embedding top hits at weight 0.3.
    order = [i for i, _ in fused_order(lists, {"embedding": 1.0, "bm25": 0.3})]
    assert order[:2] == ["a", "b"]
    equal = [i for i, _ in fused_order(lists, {"embedding": 1.0, "bm25": 1.0})]
    assert equal[:2] == ["a", "z"]
    assert weighted_rrf({"x": ["a"]}, {"x": 0.0}) == {}
    # Ties go to the larger tie-break value (recency), then id.
    tie = fused_order(
        {"e": ["a"], "f": ["b"]}, {"e": 1.0, "f": 1.0}, tie_break={"b": 1.0}
    )
    assert [i for i, _ in tie] == ["b", "a"]


@pytest.mark.nodb
def test_gate_margin_is_model_specific():
    from graph_memory_mcp.graph_memory.reranker import (
        apply_strategy,
        default_gate_margin,
    )

    assert default_gate_margin(None) == 2.0
    assert default_gate_margin("Xenova/ms-marco-MiniLM-L-6-v2") == 2.0
    assert default_gate_margin("onnx-community/bge-reranker-v2-m3-ONNX") is None
    head = [{"node_id": n, "text": n} for n in ("a", "b", "c")]
    scores = [-5.0, 9.0, 1.0]
    # gated without a calibrated margin behaves as rrf
    no_margin = apply_strategy("q", head, scores, strategy="gated", gate_margin=None)
    rrf = apply_strategy("q", head, scores, strategy="rrf")
    assert [r["node_id"] for r in no_margin] == [r["node_id"] for r in rrf]
    # a low CE weight keeps the first-stage order
    light = apply_strategy("q", head, scores, strategy="rrf", ce_weight=0.1)
    assert [r["node_id"] for r in light][0] == "a"


@pytest.mark.nodb
def test_recency_breaks_ties_without_weight():
    from graph_memory_mcp.graph_memory.search_rank import rerank_results

    rows = [
        {"node_id": "old", "text": "x", "similarity": 0.8, "created_at": 0},
        {"node_id": "new", "text": "x", "similarity": 0.8, "created_at": 10**12},
    ]
    out = rerank_results(
        rows,
        query="x",
        now_ms=10**12,
        lexical_weight=0.0,
        recency_weight=0.0,
        half_life_days=14,
    )
    assert [r["node_id"] for r in out] == ["new", "old"]
    assert out[0]["score"] == out[1]["score"]
