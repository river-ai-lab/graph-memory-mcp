# Search algorithm

This page describes the `search` tool exactly as implemented
(`graph_memory_mcp/graph_memory/mcp_handlers_search.py`, `hybrid_search.py`,
`lexical_search.py`, `search_rank.py`, `reranker.py`). The offline benchmarks in
`tests/benchmarks/search_modes/` call the same pure functions.

**Design rule: nothing is language-specific.** There is no stemming,
lemmatization, stop-word list, script check or language detection. Words are
Unicode `\w+` tokens, lower-cased. Everything language-dependent is delegated
to the embedding model (use a multilingual one, e.g. `multilingual-e5-base`),
and the lexical side only uses statistics of the owner's own documents.

## 1. Inputs

| Parameter | Default | Meaning |
|---|---|---|
| `query` | — | Text, any language. |
| `owner_id` | `default` | Search runs inside one owner's data. |
| `limit` | `DEFAULT_SEARCH_LIMIT` (10) | Clamped to `1..MAX_SEARCH_LIMIT` (100). |
| `node_types` | `["Fact","Entity"]` | Subset of `Fact`, `Entity`. |
| `status`, `include_outdated`, `include_ttl`, `metadata_filter` | off / none | Filters (section 8). |
| `similarity_threshold` | `SEMANTIC_SIMILARITY_THRESHOLD` (0.55) | Embedding list only. |
| `search_type` | `SEARCH_TYPE` (`pre_filter`) | Vector query strategy, embedding list only. |
| `search_mode` | `SEARCH_MODE` (`auto`) | `auto`, `embedding`, `bm25`, `fuzzy`, `exact`, `hybrid`. |
| `hybrid_modes` | `["embedding","bm25"]` | Only for `search_mode=hybrid`. |
| `prefer_recent` | `false` | Caller says "the newest facts matter" (section 7). |
| `rerank`, `rerank_strategy` | `SEARCH_RERANKER` (false), `SEARCH_RERANK_STRATEGY` (`rrf`) | Optional cross-encoder (section 9). |
| `compact` | `false` | Output shaping only (snippets, token budget). |

Pool sizes derived from `limit`:

* `candidate_limit = min(MAX_SEARCH_LIMIT, max(5 * limit, limit))`, i.e. `min(100, 5 * limit)`.
  With the reranker on: `max(candidate_limit, min(SEARCH_RERANK_TOP_K, 1000))`.
* `lexical_limit = min(candidate_limit, SEARCH_FUSION_LEXICAL_CANDIDATES)` (30) when several
  lists are fused; `candidate_limit` when one lexical mode runs alone.

## 2. Tokens and per-owner statistics

* `tokenize(text) = re.findall(r"\w+", text.lower())` (Unicode).
* For every owner, node type, and filter combination the server builds an in-process
  lexical index over the same candidate rows the vector search would see: per-document term
  frequencies, document frequency `df(term)`, document lengths, a trigram vocabulary.
  It is cached (up to 32 indexes) and discarded after any write (cache generation).
* `IndexStats` is the union view over the Fact and Entity indexes of the request:
  `n_docs` (sum), `df(term)` (sum), `term in stats` (term occurs in any document).
  This is the owner's "vocabulary".

## 3. Query terms: statistical stop-word cutoff

Used for every BM25 / fuzzy query (explicit or inside `auto`/`hybrid`), not for `exact`:

1. `terms = tokenize(query)`.
2. If `SEARCH_QUERY_TERM_MAX_DF >= 1`, or `n_docs < SEARCH_QUERY_TERM_MIN_DOCS` (50), or
   there are no terms: keep all terms.
3. Otherwise drop every term with `df(term) > SEARCH_QUERY_TERM_MAX_DF * n_docs` (0.3), i.e.
   words found in more than 30% of the owner's documents.
4. If that would drop everything, keep all terms.

Unseen terms (`df = 0`) are kept. So "the", "что", "de" are dropped automatically once the
corpus is large enough, in whatever language the owner writes, and a tiny corpus is left alone.

## 4. Retrievers

All lexical retrievers run inside one index per node type; hits from the Fact and Entity
indexes are merged by `(-score, node_id)` and cut to the list limit.

* **embedding.** Query embedding (`kind="query"`), vector search per node type with
  `max_distance = 1 - similarity_threshold` and `candidate_limit` per type, same filters. Rows
  are re-scored with `rerank_results` (section 7) and sorted by
  `(-score, -similarity, -recency, node_id)`. A missing query vector is an error
  (`memory_embedding_error`); the search is not silently degraded.
* **bm25.** Okapi BM25 over the query terms (section 3), `k1 = 1.2`, `b = 0.75`,
  `idf = ln(1 + (N - df + 0.5) / (df + 0.5))`, per-term contribution
  `count_in_query * idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * len / avgdl))`.
  Raw tokens only: inflected forms do not match each other.
* **fuzzy.** Each query term is expanded to the vocabulary terms whose character-trigram
  Jaccard similarity (with `"  " + term + " "` padding) is at least 0.45; for terms of 4+
  letters, `edit_similarity - 0.2` (Damerau/OSA) is also tried. Up to 8 expansions per term;
  the term itself, if present, always joins with weight 1. Then BM25 where each
  expansion's contribution is multiplied by its similarity (an exact hit still beats a
  near-miss). Terms of 3 letters or fewer that exist in the vocabulary are not expanded.
* **exact.** Case/whitespace-insensitive substring match. Phrases are the `"quoted"` parts of
  the query, or the whole query. A document must contain every phrase; score is
  `1 + BM25(query terms)` (the `1` lets a match without token overlap rank).

Each lexical search also returns a **confidence**:
`best_score / bound`, where `bound = sum(weight * idf * (k1 + 1))` over the query terms
(or fuzzy expansions) is the highest score any document could reach. 1.0 means the best document
contains every query term at saturated frequency; low values mean partial evidence
(one generic word out of many, mostly unmatched words). For several indexes the best
confidence is used. `exact` reports 1.0 if it found anything.

## 5. `search_mode=auto` (default): routing

Let `vocab` be the owner's vocabulary (section 2).

1. **identifier**, if the query contains any of:
   * a quoted phrase `"..."`;
   * a `hard_tokens` match (`search_rank.py`): `s3://...` URL, run id `RUN_20250301T101500Z` /
     `20250301T101500Z`, snake_case symbol `[_]Letter[A-Za-z0-9]*_[A-Za-z0-9_]+`, size
     `48Gi/Mi/Ti/cpu`, `epoch N`, or an ASCII alphanumeric token of 4+ chars mixing letters and digits;
   * an identifier-like token in any script: one token containing a letter, a digit and a
     separator `- _ . /` (`OPS-48200`, `gpu-7`, `v2.3.1`, `отчёт-2024.xlsx`).
2. else **typo / out-of-vocabulary**, if some query token has 4 or more characters, consists
   only of letters (Unicode), and is not in `vocab`. It covers typos, other word forms and words the
   owner never used.
3. else **natural**.

| Route | Lists | Weights (embedding / others) |
|---|---|---|
| identifier | embedding + exact + bm25 | 1 / `SEARCH_FUSION_EXACT_WEIGHT` 1.0, `SEARCH_FUSION_IDENTIFIER_BM25_WEIGHT` 1.0 |
| typo | embedding + fuzzy | 1 / `SEARCH_FUSION_FUZZY_WEIGHT` 0.3 |
| natural | embedding + bm25 | 1 / `SEARCH_FUSION_BM25_WEIGHT` 0.3 |

`exact` in the identifier route uses the quoted-phrase query as given; otherwise the
longest detected identifier, quoted (exact ANDs phrases, so a second looser token must not veto a hit).

**Confidence gate** (language-neutral replacement for per-script weighting). For `typo` and
`natural` routes, after the lexical list is computed: if its confidence is below
`SEARCH_LEXICAL_MIN_CONFIDENCE` (0.5), the list is left out of the fusion. When no lexical list
survives, the result is exactly the embedding ranking. The identifier route is never gated.
Set the variable to `0` to always fuse.

## 6. Fusion

Weighted Reciprocal Rank Fusion over the surviving lists:

```
score(d) = sum over lists i of  w_i / (SEARCH_FUSION_RRF_K + rank_i(d))      (rank from 1, k = 60)
```

Documents are ordered by `score`, then by `recency` (higher first; from the embedding row,
0 for lexical-only hits), then `node_id`. The first `candidate_limit` documents are kept.
RRF uses ranks only, so cosine and BM25 scales do not matter; the weights stop a noisy
keyword list from outvoting a good embedding ranking. `hybrid` uses the same weights
(`embedding` 1, `bm25` 0.3, `fuzzy` 0.3, `exact` 1) over `hybrid_modes`, with the same
term cutoff and list cap but without routing or the confidence gate. A single explicit
mode (`embedding`, `bm25`, `fuzzy`, `exact`) returns that list unfused.

## 7. Recency

* Recency factor of a node: `0.5 ** (age_days / SEARCH_RECENCY_HALF_LIFE_DAYS)` (14).
* Embedding score: `(1 - lex_w - rec_w) * cosine + lex_w * lexical + rec_w * recency`, where
  `lexical` is the share of `hard_tokens` of the query found in the text (`lex_w =
  SEARCH_LEXICAL_WEIGHT` 0.35, only when the query has such tokens) and
  `rec_w = SEARCH_RECENCY_WEIGHT` (default **0**).
* With weight 0 recency still **breaks ties** (equal score → newer first).
* `prefer_recent=true` uses `SEARCH_RECENCY_INTENT_WEIGHT` (0.10) instead. The caller
  decides (any language); the server no longer guesses "latest / current" from words.

## 8. Filters and ownership

`owner_id`, `node_types`, `status`, `include_outdated`, `include_ttl` and `metadata_filter`
(`project` / `created_by` / `type` / `tags` / `confidence_min`) apply identically to the vector
queries and to the rows used for the lexical indexes. `similarity_threshold` and `search_type`
apply to the embedding list only. Results are cached by all parameters (`CACHE_SEARCH_*`).

## 9. Reranker (optional, off by default)

When `rerank=true` / `SEARCH_RERANKER=true`: the first `SEARCH_RERANK_TOP_K` (10) fused
results are scored by an ONNX cross-encoder (`SEARCH_RERANKER_MODEL`, default English
`Xenova/ms-marco-MiniLM-L-6-v2`; multilingual `onnx-community/bge-reranker-v2-m3-ONNX` with
`SEARCH_RERANKER_ONNX_FILE=onnx/model_int8.onnx`). The tail keeps its order. Strategies
(`SEARCH_RERANK_STRATEGY`): `rrf` (default; weighted RRF of first-stage order with weight 1
and cross-encoder order with weight `SEARCH_RERANK_WEIGHT` 1.0, `k = SEARCH_RERANK_RRF_K` 60),
`gated` (cross-encoder order only when the top-1 vs top-2 logit gap is at least the model's
margin, `SEARCH_RERANK_GATE_MARGIN`, 2.0 for ms-marco MiniLM; unknown models fall back to
`rrf`), `replace`, `protect`. `SEARCH_RERANK_SKIP_SIM_GAP` skips the model when the embedding
top-1 vs top-2 similarity gap is large enough (0 = off). Rows get `rerank_score`.

## 10. Output

`results` (at most `limit`), `facts`, `entities`, `contradiction_pairs`, and in `auto` mode
`route` (`identifier` | `typo` | `natural`). Embedding rows carry `similarity`, `lexical`,
`recency`, `score`; lexical rows carry `score` and `match` (the mode); fused rows keep the
first-seen row with `score` = RRF score and `match` such as `embedding+bm25`.

## 11. Configuration

| Variable | Default | Role |
|---|---|---|
| `SEARCH_MODE` | `auto` | Default mode. |
| `SEARCH_FUSION_BM25_WEIGHT` | 0.3 | bm25 weight, natural route and `hybrid`. |
| `SEARCH_FUSION_FUZZY_WEIGHT` | 0.3 | fuzzy weight, typo route. |
| `SEARCH_FUSION_EXACT_WEIGHT` | 1.0 | exact weight, identifier route. |
| `SEARCH_FUSION_IDENTIFIER_BM25_WEIGHT` | 1.0 | bm25 weight, identifier route. |
| `SEARCH_FUSION_LEXICAL_CANDIDATES` | 30 | Cap of each lexical list when fusing. |
| `SEARCH_FUSION_RRF_K` | 60 | RRF `k`. |
| `SEARCH_QUERY_TERM_MAX_DF` | 0.3 | Drop query terms in more than this share of documents (>= 1 disables). |
| `SEARCH_QUERY_TERM_MIN_DOCS` | 50 | Smaller corpora keep all query terms. |
| `SEARCH_LEXICAL_MIN_CONFIDENCE` | 0.5 | auto: drop weak bm25/fuzzy lists (0 disables). |
| `SEARCH_LEXICAL_WEIGHT` | 0.35 | Hard-token share inside the embedding score. |
| `SEARCH_RECENCY_WEIGHT` | 0 | Recency weight on every query. |
| `SEARCH_RECENCY_INTENT_WEIGHT` | 0.10 | Recency weight with `prefer_recent=true`. |
| `SEARCH_RECENCY_HALF_LIFE_DAYS` | 14 | Recency half-life. |
| `SEMANTIC_SIMILARITY_THRESHOLD` | 0.55 | Embedding cut-off. |
| `SEARCH_RERANKER`, `SEARCH_RERANKER_MODEL`, `SEARCH_RERANKER_ONNX_FILE`, `SEARCH_RERANK_TOP_K`, `SEARCH_RERANK_STRATEGY`, `SEARCH_RERANK_WEIGHT`, `SEARCH_RERANK_RRF_K`, `SEARCH_RERANK_GATE_MARGIN`, `SEARCH_RERANKER_THREADS`, `SEARCH_RERANK_SKIP_SIM_GAP` | off, MiniLM, `onnx/model.onnx`, 10, `rrf`, 1.0, 60, model default, 2, 0 | Reranker (section 9). |

## 12. Known limits

* Keyword lists match tokens, not word forms. A query in another inflection (`заказа` vs `заказов`)
  or paraphrase is found through the embedding only (fuzzy partly covers close forms on the typo route).
  Quality on non-English text therefore depends on the embedding model.
* The `typo` route fires for any unseen word of 4+ letters, not only for real typos; it
  only swaps the 0.3-weight BM25 list for a fuzzy one.
* The confidence gate makes `auto` follow the embedding ranking for most natural-language
  queries; the keyword lists matter for identifiers, quoted phrases and rare literal terms.
* "Latest / current" intent has to be passed as `prefer_recent`.

Benchmarks and numbers: `tests/benchmarks/search_modes/REPORT.md`.
