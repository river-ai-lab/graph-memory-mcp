# Search modes benchmark

## Search v2: language-agnostic `auto` routing and weighted fusion (current defaults)

The algorithm is described step by step in [docs/search.md](../../../docs/search.md).
Offline harness, no graph DB and no chat LLM: `evalkit.py` mirrors the
`search` handler on in-memory vectors (same lexical index, query-term cutoff,
routing, confidence gate, weighted RRF, recency rule and reranker strategies).
Systems:

- `embedding@old` / `hybrid@old`: previous defaults (global recency weight 0.10,
  equal-weight RRF, no query-term cutoff, uncapped lexical lists).
- `embedding`: vector path with the new recency rule (weight 0, tie-break;
  0.10 only with `prefer_recent`).
- `hybrid`: embedding + BM25, BM25 weight 0.3, over-common query terms dropped
  (document-frequency cutoff), lexical list cap 30; no routing, no gate.
- `auto` (default): per-query route (identifier / typo / natural, see docs/search.md)
  with the confidence gate for the typo and natural routes.

Embedder `intfloat/multilingual-e5-base` with `query: ` / `passage: ` prefixes.
CIs are paired bootstrap 95% (5 000 resamples); `*` = interval excludes 0.
`compare_runs.py old.json new.json --system auto` compares two `--out` runs
query by query.

Defaults: `SEARCH_MODE=auto`, `SEARCH_FUSION_BM25_WEIGHT=0.3`,
`SEARCH_FUSION_FUZZY_WEIGHT=0.3`, `SEARCH_FUSION_EXACT_WEIGHT=1`,
`SEARCH_FUSION_IDENTIFIER_BM25_WEIGHT=1`, `SEARCH_FUSION_LEXICAL_CANDIDATES=30`,
`SEARCH_FUSION_RRF_K=60`, `SEARCH_QUERY_TERM_MAX_DF=0.3`,
`SEARCH_QUERY_TERM_MIN_DOCS=50`, `SEARCH_LEXICAL_MIN_CONFIDENCE=0.5`,
`SEARCH_RECENCY_WEIGHT=0`, `SEARCH_RECENCY_INTENT_WEIGHT=0.10`,
`SEARCH_RERANKER=false`, `SEARCH_RERANK_STRATEGY=rrf`.

### What changed vs the earlier revision (Russian/English morphology, stop-word lists, Cyrillic scale)

Stemming (Snowball, pymorphy3), the English/Russian stop-word lists, the
Cyrillic weight scale and the English/Russian "latest / current" regex were
removed so that search has no per-language code. Replacements and their effect
on `auto` (paired, same queries, earlier revision = commit 90414e6):

| set | earlier revision | now | Δ now − earlier (95% CI) |
|---|---|---|---|
| LongMemEval held-out (90 q) NDCG@10 | 0.964 | 0.970 | +0.006 [−0.011, +0.026] |
| LongMemEval tune (60 q) NDCG@10 | 0.964 | 0.936 | −0.027 [−0.064, +0.002] |
| S1, noise 0 / 1k, all groups | 0.988 / 1.0 | same | 0 |
| S1 10k, S1 (40) MRR | 0.988 | 0.949 | −0.038 [−0.093, 0.000] |
| S1 10k, agent (8) | 0.906 | 0.917 | +0.010 [0.000, +0.031] |
| S1 typo / ident (all noise) | 1.000 | 1.000 | 0 |
| Russian 132 MRR, recency flag passed | 0.890 | 0.886 | −0.004 [−0.011, 0.000] |
| Russian 132 MRR, no recency flag | 0.890 | 0.871 | −0.019 [−0.038, −0.004]* |
| Russian `ru_recency` (6), no recency flag | 1.000 | 0.667 | −0.333 [−0.500, −0.167]* |

* No significant loss anywhere once the caller passes the recency flag
  (`--recency-oracle` in `ru_eval.py` = `prefer_recent=true` for the 6 recency
  queries). Without the flag, "latest / current" Russian questions lose their
  boost: that is the cost of dropping the word regex.
* LongMemEval `embedding` itself rose from 0.953 to 0.970 on the held-out set
  because the old English regex gave a recency boost to questions where it
  hurt; `auto` and `embedding` are now equal (0.970).
* Query-term cutoff (`SEARCH_QUERY_TERM_MAX_DF`) grid on `auto`
  (0.05 / 0.1 / 0.2 / 0.3 / 0.5 / off): every difference vs 0.3 is inside the noise
  (LongMemEval held-out −0.001…+0.007, tune −0.006…+0.021, Russian −0.000…+0.007; S1
  agent at 10k −0.010 for ≤ 0.2). The statistical cutoff replaces the stop-word lists
  with no measurable loss; 0.3 was kept.
* Replacing the Cyrillic scale. The scale existed because fusing a BM25 list
  (rank-only RRF) pulled wrong documents up for pure-Russian questions (inflected
  words match only partly). Without it Russian `auto` falls to 0.847 (vs 0.886
  embedding-only): −0.042 [−0.073, −0.017]* vs the earlier revision, mostly
  `ru_syn` and `ru_para`. Language-neutral gates tried (Russian-all MRR with the
  recency flag; LongMemEval tune / S1 10k MRR are for `auto`, vs no gate 0.847 /
  0.957 / 0.988):

  | gate on the bm25/fuzzy list | Russian all | LME tune | S1 10k |
  |---|---|---|---|
  | none | 0.847 | 0.957 | 0.988 |
  | drop if confidence < 0.2 / 0.3 | 0.878 / 0.879 | – / 0.934 | – / 0.954 |
  | **drop if confidence < 0.5 (chosen)** | **0.886** | 0.936 | 0.949 |
  | drop if confidence < 0.6 | 0.886 | 0.936 | 0.949 |
  | scale weight by confidence / 0.5 (soft) | 0.867 | – | – |
  | keep only if the top hit matches a rare query term | no effect | −0.006…−0.024 | no effect |

  `confidence` = best BM25 score / its upper bound (see docs/search.md section 4).
  The 0.5 gate restores Russian to the embedding level without looking at the
  script, and held-out LongMemEval does not lose (0.970), but it also gives up the small
  keyword gain on natural queries (LongMemEval tune −0.021 vs no gate, S1 10k
  −0.038, both CIs include 0). No simple language-neutral rule beat the gate; the
  gate is configurable (`SEARCH_LEXICAL_MIN_CONFIDENCE=0` disables it).

### LongMemEval-S retrieval (session-level, no LLM)

Data (not committed, ~265 MB):

```bash
mkdir -p ~/.cache/graph-memory-bench
curl -L -o ~/.cache/graph-memory-bench/longmemeval_s_cleaned.json \
  https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/resolve/main/longmemeval_s_cleaned.json
uv run --extra torch python tests/benchmarks/search_modes/lme_eval.py \
  --per-type 10 --seed 42                                   # tune set (60 q)
uv run --extra torch python tests/benchmarks/search_modes/lme_eval.py \
  --per-type 15 --seed 2026 --exclude-per-type 10 --exclude-seed 42   # held-out (90 q)
```

Each haystack turn is one fact (`created_at` = session date); the gold label is
the evidence session, scored by the best rank of any of its turns. Abstention
questions are excluded. Encoding 44k turns on CPU takes ~25 min; vectors are cached.

Held-out, 90 questions (15 per type), 44 474 turns; auto routes 66 natural / 23 typo / 1 identifier:

| system | NDCG@10 | R@1 | R@5 | MRR | ΔNDCG@10 vs embedding@old |
|---|---|---|---|---|---|
| embedding@old | 0.899 | 0.844 | 0.989 | 0.908 | — |
| embedding | 0.970 | 0.967 | 1.000 | 0.983 | +0.071 [+0.043, +0.103]* |
| hybrid@old | 0.947 | 0.933 | 0.989 | 0.957 | +0.048 [+0.014, +0.082]* |
| hybrid | 0.967 | 0.956 | 1.000 | 0.975 | +0.068 [+0.035, +0.104]* |
| **auto** | **0.970** | **0.967** | **1.000** | **0.983** | +0.071 [+0.043, +0.103]* |

Tune set, 60 questions: embedding@old 0.885, embedding 0.936, hybrid@old 0.934,
hybrid 0.958, auto 0.936.

Most of the gain over `embedding@old` comes from dropping the global recency
boost (LongMemEval haystacks put distractor sessions on later dates). In the
final configuration `auto` follows the embedding ranking on these natural-language
questions (the keyword list is gated out); plain `hybrid` is marginally better on
the tune set (+0.022 vs embedding, CI includes 0) and equal on held-out.

### Scenario 1 regression (`s1_eval.py`, MRR)

| noise | set | embedding@old | hybrid@old | hybrid | auto |
|---|---|---|---|---|---|
| 0 | S1 (40) | 0.988 | 0.938 | 0.988 | 0.988 |
| 0 | typo (16) | 1.000 | 0.688 | 0.927 | 1.000 |
| 0 | ident (12) / agent (8) | 1.000 / 1.000 | 1.000 / 1.000 | 1.000 / 1.000 | 1.000 / 1.000 |
| 1k | S1 / typo | 0.988 / 1.000 | 0.983 / 0.906 | 0.988 / 1.000 | 0.988 / 1.000 |
| 10k | S1 (40) | 0.949 | 0.988 | 0.988 | 0.949 |
| 10k | typo (16) / ident (12) | 1.000 / 1.000 | 0.969 / 1.000 | 1.000 / 1.000 | 1.000 / 1.000 |
| 10k | agent (8) | 0.891 | 0.938 | 0.917 | 0.917 |

`auto` never loses to `embedding@old`; ident/typo stay at 1.0. At 10k noise the
keyword list would lift S1 from 0.949 to 0.988 (`hybrid`, CI includes 0), which the
gate gives up.

### Russian / cross-lingual probe (`ru_eval.py`, MRR)

132 queries over 738 facts: 30 handwritten facts (Russian, 4 English, recency
pairs) and templated distractors, plus 36 gold facts that each have a
same-topic sibling fact (`ru_para_data.py`): `ru_morph` (36 queries, other word
forms), `ru_syn` (36, synonyms), `ru_rare` (12, invented rare names in another
case), `ru_latin` (6, Russian question around a Latin tool name), and the
earlier `ru_para` (16), `ru_typo` (6), `ru_ident` (6), `ru_recency` (6),
`cross` (8). multilingual-e5-base, final defaults, recency flag passed for `ru_recency`.

| group | n | embedding@old | embedding | hybrid | **auto (default)** |
|---|---|---|---|---|---|
| all | 132 | 0.645 | 0.886 | 0.844 | **0.886** |
| ru_morph | 36 | 0.762 | 0.976 | 0.933 | 0.976 |
| ru_syn | 36 | 0.479 | 0.836 | 0.769 | 0.836 |
| ru_para | 16 | 0.537 | 0.804 | 0.707 | 0.804 |
| ru_rare | 12 | 0.771 | 1.000 | 0.958 | 1.000 |
| ru_latin | 6 | 0.625 | 0.917 | 1.000 | 0.917 |
| ru_typo / ru_ident / ru_recency | 6 each | 0.778 / 1 / 1 | 1 / 1 / 1 | 1 / 1 / 1 | 1 / 1 / 1 |
| cross (RU↔EN) | 8 | 0.278 | 0.419 | 0.419 | 0.419 |

Here `auto` equals `embedding`: the multilingual embedder already handles word
forms and synonyms, and plain keyword fusion lowers pure-Russian MRR (hybrid −0.042
vs embedding). The earlier revision tried Snowball and pymorphy3 stemming
for the keyword lists; inside fused search it changed quality by ±0.005, and it
helped only standalone `bm25`/`fuzzy` (Russian all 0.487 → 0.63–0.66). Standalone keyword
modes therefore match exact tokens only now; see docs/search.md section 12.

### Reranker (optional, off by default)

`SEARCH_RERANK_STRATEGY=rrf` fuses cross-encoder order with the first-stage order.
Multilingual `onnx-community/bge-reranker-v2-m3-ONNX` (`onnx/model_int8.onnx`,
~570 MB) loads via `SEARCH_RERANKER_ONNX_FILE`.

- Russian probe: auto+rerank 0.715 vs auto 0.813 (CE weight 1); 0.774 with CE
  weight 0.5. It flips recency pairs (CE ignores dates).
- S1 noise 1k: auto+rerank 0.892 vs 0.988 (significant); identifier twins drop.
- Latency, top 10 short facts, 4 threads: median 158–191 ms, p95 238–291 ms
  (vs ~30 ms first stage).
- LongMemEval held-out (long English chat turns): auto+rerank NDCG@10 0.978 vs
  auto 0.964 (R@1 0.978 vs 0.944; vs embedding +0.025 [+0.009, +0.043]* compared
  with +0.012 for auto). Latency median 838 ms, p95 1586 ms per query (top 10, 4 threads).

Conclusion: keep rerank off by default. It helps on long English conversational
turns but lowers quality on short agent-style facts and Russian (it ignores
dates and identifier twins) and costs 5-25× the first-stage latency. Enable it
per call (`rerank=true`) or per deployment when the memory looks like LongMemEval.

Harness: `evalkit.py` (shared systems, metrics, paired bootstrap),
`lme_eval.py`, `s1_eval.py`, `ru_eval.py`. Every script accepts
`--reranker MODEL --reranker-onnx-file FILE --rerank-strategy rrf --rerank-weight W`.

---

## Earlier results (Scenario 1 data, `run.py`, previous defaults)

Generated by `run.py` (no chat LLM). `search(limit=100, node_types=["Fact"])` per system.
Question sets: **S1** = 40 Scenario 1 questions (chain2/chain3/aggregate/current/control); **typo** = 16 core facts queried with one character transposition in every capitalised word; **ident** = 12 bare ticket ids (`OPS-48200`) with a one-digit-apart twin fact in the graph.
Metrics: MRR of first gold fact, R@5 = share of gold in top 5, rec@1k = share of gold within 1000 tokens (regex token proxy), tok = median tokens until all gold seen, lat = median ms per call (warm index; includes the shared post-processing DB queries).

## falkordb, noise 0

| system | S1 MRR | S1 R@5 | S1 rec@1k | S1 tok | typo MRR | ident MRR | lat ms | first call ms |
|---|---|---|---|---|---|---|---|---|
| embedding | 0.988 | 0.792 | 1.0 | 29.0 | 1.0 | 1.0 | 34.5 | 47.3 |
| exact | 0.0 | 0.0 | 0.0 | None | 0.0 | 1.0 | 0.1 | 3.5 |
| fuzzy | 0.875 | 0.767 | 0.942 | 18 | 1.0 | 1.0 | 8.8 | 1.7 |
| bm25 | 0.875 | 0.767 | 0.933 | 12.5 | 0.423 | 1.0 | 8.8 | 0.1 |
| hybrid(emb+bm25) | 0.938 | 0.775 | 1.0 | 21.0 | 0.668 | 1.0 | 20.3 | 19.0 |
| hybrid(emb+bm25+fuzzy) | 0.875 | 0.767 | 1.0 | 21.0 | 0.828 | 1.0 | 20.2 | 18.7 |
| embedding+rerank | 1.0 | 0.783 | 1.0 | 21.0 | 0.641 | 1.0 | 263.3 | 693.7 |
| hybrid(emb+bm25)+rerank | 1.0 | 0.783 | 1.0 | 21.0 | 0.641 | 1.0 | 278.5 | 185.6 |

## falkordb, noise 1000

| system | S1 MRR | S1 R@5 | S1 rec@1k | S1 tok | typo MRR | ident MRR | lat ms | first call ms |
|---|---|---|---|---|---|---|---|---|
| embedding | 0.988 | 0.767 | 0.867 | 7 | 1.0 | 1.0 | 40.0 | 40.7 |
| exact | 0.0 | 0.0 | 0.0 | None | 0.0 | 1.0 | 0.4 | 20.5 |
| fuzzy | 0.821 | 0.767 | 0.775 | 7.0 | 1.0 | 1.0 | 35.2 | 3.4 |
| bm25 | 0.808 | 0.767 | 0.767 | 7.0 | 0.378 | 1.0 | 34.2 | 0.2 |
| hybrid(emb+bm25) | 0.933 | 0.767 | 0.825 | 7 | 0.721 | 1.0 | 41.7 | 37.6 |
| hybrid(emb+bm25+fuzzy) | 0.896 | 0.767 | 0.783 | 7.0 | 0.852 | 1.0 | 42.1 | 50.7 |
| embedding+rerank | 1.0 | 0.767 | 0.867 | 7 | 0.41 | 1.0 | 257.1 | 317.9 |
| hybrid(emb+bm25)+rerank | 1.0 | 0.767 | 0.825 | 7 | 0.408 | 1.0 | 273.7 | 223.1 |

## falkordb, noise 10000

| system | S1 MRR | S1 R@5 | S1 rec@1k | S1 tok | typo MRR | ident MRR | lat ms | first call ms |
|---|---|---|---|---|---|---|---|---|
| embedding | 0.949 | 0.758 | 0.767 | 7.0 | 1.0 | 1.0 | 94.7 | 133.6 |
| exact | 0.0 | 0.0 | 0.0 | None | 0.0 | 1.0 | 3.2 | 177.3 |
| fuzzy | 0.796 | 0.758 | 0.767 | 7.0 | 1.0 | 1.0 | 83.2 | 16.1 |
| bm25 | 0.779 | 0.758 | 0.767 | 7.0 | 0.378 | 1.0 | 77.8 | 0.2 |
| hybrid(emb+bm25) | 0.963 | 0.767 | 0.767 | 7.0 | 0.812 | 1.0 | 107.2 | 115.7 |
| hybrid(emb+bm25+fuzzy) | 0.925 | 0.767 | 0.767 | 7.0 | 0.969 | 1.0 | 104.5 | 94.7 |
| embedding+rerank | 0.988 | 0.767 | 0.767 | 7.0 | 0.322 | 1.0 | 326.4 | 333.6 |
| hybrid(emb+bm25)+rerank | 0.988 | 0.767 | 0.767 | 7.0 | 0.348 | 1.0 | 333.4 | 292.8 |

## arcadedb, noise 0

| system | S1 MRR | S1 R@5 | S1 rec@1k | S1 tok | typo MRR | ident MRR | lat ms | first call ms |
|---|---|---|---|---|---|---|---|---|
| embedding | 0.988 | 0.792 | 1.0 | 29.0 | 1.0 | 1.0 | 261.8 | 550.6 |
| exact | 0.0 | 0.0 | 0.0 | None | 0.0 | 1.0 | 1.0 | 7.6 |
| fuzzy | 0.912 | 0.767 | 0.942 | 18 | 1.0 | 1.0 | 83.9 | 8.9 |
| bm25 | 0.912 | 0.767 | 0.933 | 12.5 | 0.468 | 1.0 | 85.0 | 1.2 |
| hybrid(emb+bm25) | 0.95 | 0.783 | 1.0 | 21.0 | 0.728 | 1.0 | 436.2 | 250.5 |
| hybrid(emb+bm25+fuzzy) | 0.912 | 0.767 | 1.0 | 21.0 | 0.823 | 1.0 | 262.0 | 264.9 |
| embedding+rerank | 1.0 | 0.783 | 1.0 | 21.0 | 0.641 | 1.0 | 517.8 | 12345.1 |
| hybrid(emb+bm25)+rerank | 1.0 | 0.783 | 1.0 | 21.0 | 0.641 | 1.0 | 456.4 | 387.3 |

## arcadedb, noise 1000

| system | S1 MRR | S1 R@5 | S1 rec@1k | S1 tok | typo MRR | ident MRR | lat ms | first call ms |
|---|---|---|---|---|---|---|---|---|
| embedding | 0.988 | 0.767 | 0.867 | 7 | 1.0 | 1.0 | 383.7 | 361.3 |
| exact | 0.0 | 0.0 | 0.0 | None | 0.0 | 1.0 | 1.4 | 19.2 |
| fuzzy | 0.85 | 0.767 | 0.775 | 7.0 | 1.0 | 1.0 | 164.0 | 10.1 |
| bm25 | 0.838 | 0.767 | 0.767 | 7.0 | 0.457 | 1.0 | 159.2 | 1.0 |
| hybrid(emb+bm25) | 0.938 | 0.767 | 0.825 | 7 | 0.794 | 1.0 | 228.1 | 356.7 |
| hybrid(emb+bm25+fuzzy) | 0.896 | 0.767 | 0.783 | 7.0 | 0.906 | 1.0 | 234.8 | 226.6 |
| embedding+rerank | 1.0 | 0.767 | 0.867 | 7 | 0.41 | 1.0 | 470.2 | 475.9 |
| hybrid(emb+bm25)+rerank | 1.0 | 0.767 | 0.825 | 7 | 0.409 | 1.0 | 508.6 | 572.1 |

## arcadedb, noise 10000

| system | S1 MRR | S1 R@5 | S1 rec@1k | S1 tok | typo MRR | ident MRR | lat ms | first call ms |
|---|---|---|---|---|---|---|---|---|
| embedding | 0.949 | 0.758 | 0.767 | 7.0 | 1.0 | 1.0 | 326.5 | 380.6 |
| exact | 0.0 | 0.0 | 0.0 | None | 0.0 | 1.0 | 4.6 | 141.0 |
| fuzzy | 0.813 | 0.767 | 0.767 | 7.0 | 1.0 | 1.0 | 159.0 | 8.7 |
| bm25 | 0.797 | 0.767 | 0.767 | 7.0 | 0.457 | 1.0 | 155.9 | 1.2 |
| hybrid(emb+bm25) | 0.95 | 0.767 | 0.767 | 7.0 | 0.969 | 1.0 | 345.7 | 298.3 |
| hybrid(emb+bm25+fuzzy) | 0.938 | 0.767 | 0.767 | 7.0 | 1.0 | 1.0 | 333.9 | 353.2 |
| embedding+rerank | 0.988 | 0.767 | 0.767 | 7.0 | 0.322 | 1.0 | 540.3 | 572.3 |
| hybrid(emb+bm25)+rerank | 0.988 | 0.767 | 0.767 | 7.0 | 0.335 | 1.0 | 1931.9 | 1531.7 |

## Reading

- Embedding stays the best single mode on natural-language questions; BM25/fuzzy lose ~0.1-0.17 MRR as noise grows.
- Fuzzy fixes typos (typo MRR 1.0 vs BM25 ~0.4) at the same S1 quality as BM25.
- `hybrid(emb+bm25)` is close to embedding on S1 (equal or better at 10k on FalkorDB) and much better than BM25 on typos; adding fuzzy to the fusion makes typo MRR ~0.97-1.0 for a small S1 cost.
- `exact` returns nothing for questions (they are not substrings of facts) and is meant for identifiers/quoted phrases; it is perfect on ident.
- The ident probe is saturated: every mode gets MRR 1.0, so it does not separate modes here.
- The reranker with pure CE order (`replace`; what these DB tables measured) lifts S1 MRR to 1.0/0.988 but **hurts typo queries** (0.64→0.32 as noise grows) and adds ~200-250 ms (FalkorDB) per call; recall@budget and R@5 are unchanged because it only reorders top 30.
- Embedding latency on this box (CPU, e5-base) dominates; lexical scoring itself is <5 ms at 10k, the rest is shared post-processing queries.
- See **Offline reranker strategies** below for `gated` / `rrf` / `protect` comparisons (no DB). Recommended opt-in strategy is `gated`; production defaults stay embedding + rerank off.

## Offline reranker strategies (no graph DB)

Label: **offline evaluation** — candidate retrieval uses the local embedding
model and in-memory BM25 over fact texts only (core + 1000 noise + ident
facts = 1116 passages). Not a FalkorDB/ArcadeDB run; latency is therefore
not comparable to the tables above (no shared post-processing DB queries).

Script: `rerank_offline.py`. Model: `Xenova/ms-marco-MiniLM-L-6-v2` (~90 MB
ONNX, English). Cross-encoder reorders top 30. Held-out = odd Scenario 1
question ids (20); tune/even ids used only for informal checks. Agent =
8 paraphrases over core facts; ru = 4 Russian probes (`что известно про
{Name}`) — secondary, English CE not expected to help.

| system | S1 MRR | S1 R@5 | holdout MRR | typo MRR | agent MRR | ru MRR | lat ms |
|---|---|---|---|---|---|---|---|
| embedding | 0.988 | 0.767 | 0.975 | 1.0 | 1.0 | 0.296 | 59.2 |
| embedding+replace | 1.0 | 0.767 | 1.0 | 0.438 | 1.0 | 0.150 | 189.4 |
| embedding+rrf | 0.988 | 0.767 | 0.975 | 0.753 | 1.0 | 0.299 | 184.6 |
| embedding+protect | 0.988 | 0.767 | 0.975 | 0.753 | 1.0 | 0.299 | 202.5 |
| embedding+gated | 1.0 | 0.767 | 1.0 | 1.0 | 1.0 | 0.296 | 184.5 |
| hybrid(emb+bm25) | 0.983 | 0.767 | 0.967 | 0.906 | 1.0 | 0.352 | 76.1 |
| hybrid+replace | 1.0 | 0.767 | 1.0 | 0.453 | 1.0 | 0.161 | 233.7 |
| hybrid+rrf | 0.988 | 0.767 | 0.975 | 0.728 | 1.0 | 0.335 | 233.6 |
| hybrid+protect | 0.988 | 0.767 | 0.975 | 0.728 | 1.0 | 0.335 | 232.6 |
| hybrid+gated | 1.0 | 0.767 | 1.0 | 0.906 | 1.0 | 0.352 | 199.4 |

### Strategy reading

- **Primary criterion** = ordinary / agent-generated queries (S1 + holdout +
  agent). Typos are secondary.
- `replace` (pure CE) lifts S1/holdout MRR to 1.0 but collapses typo MRR
  (~0.44), matching the earlier DB finding.
- `rrf` / `protect` soften the typo hit but do **not** improve S1 over the
  first-stage baseline on this set.
- `gated` (default when reranking): apply CE order only when top-1 vs top-2
  CE logits differ by ≥ `SEARCH_RERANK_GATE_MARGIN` (2.0); else keep the
  first-stage order. On embedding candidates it matches `replace` on S1
  (1.0) while keeping typo MRR 1.0. On hybrid candidates S1 reaches 1.0 and
  typo stays at the hybrid baseline (0.906).
- R@5 is unchanged for all strategies (reorder within top 30).
- Russian probes stay weak (~0.3): the CE is English MS MARCO. Practical
  multilingual CE ONNX weights (bge-reranker-base / v2-m3) are hundreds of
  MB to >1 GB and were **not** downloaded. Prefer the multilingual e5
  embedding first-stage for RU/EN; gated does not make RU worse than the
  baseline.
- Margin 2.0 was selected on this corpus (also checked on first/second half
  S1 splits and weighted-RRF/blend sweeps). Treat as a starting point, not
  a guarantee on other workloads.
- **Defaults unchanged for production path:** `SEARCH_MODE=embedding`,
  `SEARCH_RERANKER=false`. When opting into rerank, `SEARCH_RERANK_STRATEGY`
  defaults to `gated`. Confirm on a live store when Docker is available;
  previous DB tables used pure CE (`replace` behaviour).

### Model / size tradeoffs

| option | size | notes |
|---|---|---|
| Xenova/ms-marco-MiniLM-L-6-v2 (kept) | ~90 MB fp32 ONNX | English; used above |
| Xenova/ms-marco-MiniLM-L-12-v2 | ~134 MB | not measured; larger latency |
| Xenova/bge-reranker-base | ~1.1 GB fp32 | skipped (too large) |
| onnx-community/bge-reranker-v2-m3 | ~0.6–1.1 GB quantized/fp | skipped (too large) |

## Rerank speed experiments (offline, no graph DB)

Box: 8 vCPU, CPU only, shared with other agents (load average 7–17 during the
latency run, so absolute numbers are noisy). Model `Xenova/ms-marco-MiniLM-L-6-v2`
ONNX fp32; embedding `intfloat/multilingual-e5-base`. Corpus: 107 core + 24
ident + 1000 noise facts. Not comparable to the DB tables above.
Scripts: `rerank_profile.py`, `rerank_sweep.py`, `rerank_latency.py`.

Note: `gated` decides *after* CE scoring, so it does not save inference. Savings
come from a smaller pool (`SEARCH_RERANK_TOP_K`) or the new pre-inference skip.

### CE-only cost (40 S1 queries × 3, warm, median / p95 ms)

Cold model load ~1.0 s, first inference ~93 ms. Query+fact pairs are ~31
tokens, so `_MAX_LEN=256` truncation is not a cost factor (no change made).

| pool K | 2 threads | 4 threads | 8 threads |
|---|---|---|---|
| 5 | 10.3 / 13.0 | 6.7 / 8.4 | 6.0 / 11.3 |
| 10 | 17.2 / 23.6 | 11.7 / 13.7 | 10.1 / 16.6 |
| 20 | 31.3 / 40.7 | 19.1 / 25.9 | 17.3 / 27.9 |
| 30 | 51.4 / 66.6 | 29.5 / 35.2 | 23.7 / 33.9 |

### End-to-end (query embedding + top-100 + rerank; 40 queries × 3 warm, n=120)

| config | median ms | p95 ms |
|---|---|---|
| rerank off | 56.1 | 96.0 |
| gated K=30, 2 threads (previous) | 153.2 | 185.9 |
| gated K=10, 2 threads | 112.1 | 157.1 |
| gated K=10, 4 threads | 124.8 | 161.2 |
| gated K=10, 2 threads, skip gap 0.02 | 94.1 | 148.0 |
| gated K=10, 4 threads, skip gap 0.02 | 110.2 | 164.7 |

Under the concurrent load, 4 threads were not faster end to end even though
CE-only timing was; default stays 2 (`SEARCH_RERANKER_THREADS`).

### Quality (MRR; embedding first stage, gated margin 2.0)

Sets: S1 40, holdout 20 (odd ids), agent 12, typo 16, ident 12, ru 8.
Baseline (no rerank): S1 0.988, holdout 0.975, agent 1.0, typo 1.0, ident 1.0, ru 0.597.
Every K in {5,10,20,30} and skip gap in {off, 0.02, 0.04}: S1 1.0, holdout 1.0,
agent 1.0, typo 1.0, ident 1.0, ru 0.597. Skip 0.02 avoided CE on 58/108 queries,
0.04 on 15/108.

**Limitation:** this set is saturated, so it cannot separate K=10 from K=30 or show
the risk of skipping. Distractors are template facts with shared names/teams
(the hardest available here); there are no real-world agent queries. The gold fact
is almost always already in the embedding top 5, which favours small K.

### Recommendation

- New options, defaults unchanged: `SEARCH_RERANKER_THREADS=2`,
  `SEARCH_RERANK_SKIP_SIM_GAP=0` (off). `SEARCH_RERANK_TOP_K` stayed 30 at that point (changed to 10 below).
- If rerank is enabled, try `SEARCH_RERANK_TOP_K=10` (~27% lower median here, no
  quality loss measured). `SEARCH_RERANK_SKIP_SIM_GAP=0.02` cut the median by
  another ~16%, but it is a heuristic tuned on this corpus; enable it only after
  a check on real data.
- Smaller pools reorder only the head; the remaining candidates keep their order
  and are never dropped (unit tested). Skip applies only when results carry
  embedding `similarity` (embedding mode; hybrid/lexical never skip).

## Selected rerank config: top 10 (offline, no graph DB)

Chosen after the speed experiments: when rerank is enabled, defaults are
`SEARCH_RERANK_TOP_K=10`, `SEARCH_RERANK_STRATEGY=gated`, `SEARCH_RERANKER_THREADS=2`,
`SEARCH_RERANK_SKIP_SIM_GAP=0`. Global defaults unchanged: `SEARCH_RERANKER=false`,
`SEARCH_MODE=embedding`. The rerank pool no longer grows with `limit`
(previously `max(limit, top_k)`); results beyond the first 10 keep first-stage order.

Script `rerank_top10.py`; same corpus as above (1131 facts); embedding top 100;
2 warm passes × 88 queries = 176 timed calls; box load average ~14 on 8 vCPU.

| config | S1 MRR / R@5 | holdout MRR / R@5 | typo MRR | ident MRR | median ms | p95 ms | tail preserved |
|---|---|---|---|---|---|---|---|
| rerank off | 0.988 / 0.767 | 0.975 / 0.767 | 1.0 | 1.0 | 32.0 | 60.0 | n/a |
| gated top 10 | 1.0 / 0.767 | 1.0 / 0.767 | 1.0 | 1.0 | 114.4 | 150.6 | yes |
| gated top 30 | 1.0 / 0.767 | 1.0 / 0.767 | 1.0 | 1.0 | 143.9 | 174.8 | yes |

Top 10 matched top 30 quality on this (saturated, synthetic) set at ~20% lower
median latency. Not yet verified on FalkorDB/ArcadeDB (Docker unavailable).
