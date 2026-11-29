# Changelog

Format: [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

## [Unreleased]

- Search: Russian/English word forms for keyword search. `SEARCH_LEXICAL_NORMALIZER` (default `snowball`, via the new PyStemmer dependency; optional `lemma`/`lemma+en` with the `lemma` extra = pymorphy3) indexes every word raw plus a stem and applies the same stemming to queries; used by explicit `bm25`/`fuzzy`/`exact`. `auto`/`hybrid` keep raw terms by default (`SEARCH_FUSION_NORMALIZER=none`). `SEARCH_LEXICAL_FUZZY_STEMS` (true).
- Search: `auto` uses embeddings only for Cyrillic queries without a Latin word (`SEARCH_FUSION_CYRILLIC_SCALE=0`); keyword fusion lowered Russian MRR. Identifier and mixed-script queries are unchanged.
- Benchmarks: larger Russian set (morphology, synonym, rare-name and Latin-term probes) and normalizer variants in `evalkit`.
- Search: new default `SEARCH_MODE=auto` routes each query (identifier/quoted, unknown word, ordinary) and fuses embedding with exact/BM25/fuzzy lists by weighted RRF (`SEARCH_FUSION_*`, BM25 weight 0.3, lexical lists capped at 30). `search_mode=embedding` keeps the previous vector-only behaviour. Responses in `auto` include `route`.
- Search: BM25/fuzzy queries drop English and Russian stopwords (`SEARCH_BM25_STOPWORDS=true`). `hybrid` now uses the same weights instead of equal-weight RRF.
- Search: recency no longer shifts every query (`SEARCH_RECENCY_WEIGHT` default 0, was 0.10; newer facts still win ties); "latest / current / now" queries in English or Russian use `SEARCH_RECENCY_INTENT_WEIGHT` (0.10).
- Search: rerank default strategy is `rrf` (cross-encoder order fused with the first-stage order, `SEARCH_RERANK_WEIGHT`); the `gated` margin is model-specific (`SEARCH_RERANK_GATE_MARGIN` unset = 2.0 for ms-marco MiniLM, otherwise falls back to `rrf`). `SEARCH_RERANKER_ONNX_FILE` selects the ONNX file and fetches external `*.onnx_data`, so multilingual models such as `onnx-community/bge-reranker-v2-m3-ONNX` load. Reranker stays off by default.
- Benchmarks: offline LongMemEval-S retrieval, Scenario 1 and Russian probes with paired bootstrap CIs (`tests/benchmarks/search_modes/{lme,s1,ru}_eval.py`).
- Search: `SEARCH_RERANK_TOP_K` default 10 (was 30) and no longer grows with `limit`; only affects searches with rerank enabled.
- Search: rerank options `SEARCH_RERANKER_THREADS` and `SEARCH_RERANK_SKIP_SIM_GAP` (off by default).
- Search: optional ONNX cross-encoder rerank strategies (`gated` default when enabled, also `replace` / `rrf` / `protect`). Reranker remains off by default. See `tests/benchmarks/search_modes/REPORT.md`.

## [0.2.2] - 2026-10-28

- Security: where `/mcp` has no credential (`client`, `header` without `ADMIN_TOKEN`), a loopback `Host` from a non-loopback peer gets HTTP 421 instead of passing the Host allowlist.
- Security: `OWNER_SCOPE=client` refuses to start on a non-loopback bind (`0.0.0.0`, `::`, LAN IP), since `/mcp` has no authentication there. `ALLOW_INSECURE_CLIENT=1` warns and starts anyway. The Docker image binds `0.0.0.0` and does not set that opt-in; pass it at run time and publish the host port on loopback (`-p 127.0.0.1:8000:8000`), or use `OWNER_SCOPE=token`.
- Agent policy has one source, `docs/memory_policies_for_LLM.md`: `scripts/gen_policy.py` generates the server instructions, per-tool policy lines in tool descriptions, the cheat sheet rules, and the packaged copy. A test fails when they are stale.

## [0.2.1] - 2026-10-26

- `get_context` paging: `has_more` is true only when the next page has visible nodes. Hidden outdated neighbors no longer produce an empty next page. A last full page now reports `has_more` false. Default calls (no `page`, `offset=0`) are unchanged.
- `export_owner` paging: `has_more` is true only when another row exists. An exactly full last page now reports `has_more` false. Unpaged exports are unchanged.
- `export_owner` paging with `include_versions=false`: versions are filtered before `SKIP`/`LIMIT`, so pages no longer repeat rows or stall.
- Docs: ArcadeDB 26.10+ is required (compose pins `26.10.2`); `--auth` needs `ADMIN_TOKEN`; the `mcp>=2.3` Python client is `streamable_http_client`; `get_context` hides outdated neighbors unless `include_outdated=true`.
- MCP 2 (`mcp>=2.3`).
- `--auth` (`OWNER_SCOPE=token`): the API key picks the owner. Tool schemas omit `owner_id`.
