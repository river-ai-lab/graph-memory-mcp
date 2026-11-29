# Search modes benchmark

## Search v2: `auto` routing, weighted fusion, recency as tie-break (current defaults)

Offline harness, no graph DB and no chat LLM: `evalkit.py` mirrors the
`search` handler on in-memory vectors (same lexical index, stopwords, routing,
weighted RRF, recency rule and reranker strategies). Systems:

- `embedding@old` / `hybrid@old`: previous defaults (global recency weight 0.10,
  equal-weight RRF, no stopwords, uncapped lexical lists).
- `embedding`: vector path with the new recency rule (weight 0, tie-break;
  0.10 only for "latest / current / now" queries).
- `hybrid`: embedding + BM25, BM25 weight 0.3, stopwords dropped, lexical list cap 30.
- `auto` (new default): per-query route — identifier/quoted → embedding + exact
  + BM25 (weights 1/1/1); a content word not in the owner's vocabulary →
  embedding + fuzzy (1/0.3); otherwise embedding + BM25 (1/0.3).

Embedder `intfloat/multilingual-e5-base` with `query: ` / `passage: ` prefixes.
CIs are paired bootstrap 95% (5 000 resamples); `*` = interval excludes 0.

Defaults chosen: `SEARCH_MODE=auto`, `SEARCH_FUSION_BM25_WEIGHT=0.3`,
`SEARCH_FUSION_FUZZY_WEIGHT=0.3`, `SEARCH_FUSION_EXACT_WEIGHT=1`,
`SEARCH_FUSION_IDENTIFIER_BM25_WEIGHT=1`, `SEARCH_FUSION_LEXICAL_CANDIDATES=30`,
`SEARCH_FUSION_RRF_K=60`, `SEARCH_BM25_STOPWORDS=true`, `SEARCH_RECENCY_WEIGHT=0`,
`SEARCH_RECENCY_INTENT_WEIGHT=0.10`, `SEARCH_RERANKER=false`,
`SEARCH_RERANK_STRATEGY=rrf`. Weights were tuned on the LongMemEval mini set
and the S1/Russian probes; the LongMemEval held-out set below was run once
after the defaults were fixed.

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

| system | NDCG@10 | R@1 | R@5 | MRR | ΔNDCG@10 vs embedding@old | Δ vs embedding |
|---|---|---|---|---|---|---|
| embedding@old | 0.899 | 0.844 | 0.989 | 0.908 | — | |
| embedding | 0.953 | 0.933 | 0.989 | 0.963 | +0.054 [+0.030, +0.081]* | — |
| hybrid@old | 0.947 | 0.933 | 0.989 | 0.957 | +0.048 [+0.014, +0.082]* | −0.006 [−0.032, +0.017] |
| hybrid | 0.959 | 0.933 | 1.000 | 0.961 | +0.060 [+0.033, +0.089]* | +0.006 [−0.007, +0.021] |
| **auto** | **0.964** | **0.944** | **1.000** | **0.969** | +0.065 [+0.040, +0.095]* | +0.012 [+0.002, +0.024]* |

Tune set, 60 questions: embedding@old 0.885, embedding 0.925, hybrid@old 0.934,
hybrid 0.968, auto 0.964 (auto vs embedding@old +0.079 [+0.036, +0.127]*).

Most of the gain over `embedding@old` comes from dropping the global recency
boost (LongMemEval haystacks put distractor sessions on later dates); BM25/fuzzy
fusion adds a further small but significant gain on top.

### Scenario 1 regression (`s1_eval.py`, MRR)

| noise | set | embedding@old | hybrid@old | hybrid | auto |
|---|---|---|---|---|---|
| 0 | S1 (40) | 0.988 | 0.938 | 0.988 | 0.988 |
| 0 | typo (16) | 1.000 | 0.688 | 0.927 | 1.000 |
| 0 | ident (12) / agent (8) | 1.000 / 1.000 | 1.000 / 1.000 | 1.000 / 1.000 | 1.000 / 1.000 |
| 1k | S1 / typo | 0.988 / 1.000 | 0.983 / 0.906 | 0.988 / 1.000 | 0.988 / 1.000 |
| 10k | S1 | 0.949 | 0.988 | 0.988 | 0.988 (+0.038 [0, +0.093]) |
| 10k | agent (8) | 0.891 | 0.938 | 0.917 | 0.906 |

`auto` never loses to the old default here; ident/typo stay at 1.0.

### Russian / cross-lingual probe (`ru_eval.py`, MRR) and word forms

132 queries over 1 000+ facts: 30 handwritten facts (Russian, 4 English, recency
pairs) and 600 templated distractors, plus 36 gold facts that each have a
same-topic sibling fact (`ru_para_data.py`): `ru_morph` (36 queries, other word
forms), `ru_syn` (36, synonyms), `ru_rare` (12, invented rare names in another
case), `ru_latin` (6, Russian question around a Latin tool name), and the
earlier `ru_para` (16), `ru_typo` (6), `ru_ident` (6), `ru_recency` (6),
`cross` (8). multilingual-e5-base, final defaults.

| group | n | embedding@old | embedding | hybrid | **auto (default)** | auto, Cyrillic scale 1 |
|---|---|---|---|---|---|---|
| all | 132 | 0.645 | 0.886 | 0.843 | **0.890** (+0.004 [0.000, +0.011] vs embedding) | 0.841 (−0.045 [−0.077, −0.017]*) |
| ru_morph | 36 | 0.762 | 0.976 | 0.902 | 0.976 | 0.950 |
| ru_syn | 36 | 0.479 | 0.836 | 0.787 | 0.836 | 0.716 |
| ru_para | 16 | 0.537 | 0.804 | 0.738 | 0.804 | 0.728 |
| ru_rare | 12 | 0.771 | 1.000 | 0.944 | 1.000 | 1.000 |
| ru_latin | 6 | 0.625 | 0.917 | 1.000 | 1.000 | 1.000 |
| ru_typo / ru_ident / ru_recency | 6 each | 0.778 / 1 / 1 | 1 / 1 / 1 | 1 / 1 / 1 | 1 / 1 / 1 | 1 / 1 / 1 |
| cross (RU↔EN) | 8 | 0.278 | 0.419 | 0.419 | 0.419 | 0.419 |

### Word forms: stemming and lemmatization for keyword search

Every word is indexed raw and as a `~stem` term (queries likewise), so an
exact form still outranks a stem-only match. Variants (`evalkit.VARIANTS`):
`snowball` (Snowball ru+en via PyStemmer), `lemma+en` (pymorphy3 lemma for
Cyrillic words, Snowball English for Latin), `lemma` (Cyrillic only),
`.fz` (fuzzy also expands stems), `.only` (replace words by stems, no raw term:
the classic approach), `.w5` (stem terms at half weight).

**1. The keyword retriever alone gets much better** (Russian set, MRR, paired CI
vs the raw index):

| retriever | all (132) | ru_morph | ru_rare | ru_syn |
|---|---|---|---|---|
| bm25 raw | 0.487 | 0.530 | 0.431 | 0.313 |
| bm25 + snowball | 0.631 (+0.144 [+0.094, +0.199]*) | 0.779 (+0.249*) | 0.771 (+0.340*) | 0.366 (+0.052*) |
| bm25 + lemma+en | 0.655 (+0.168 [+0.116, +0.227]*) | 0.819 (+0.289*) | 0.896 (+0.465*) | 0.426 (+0.113*) |
| bm25 + snowball, replace (`.only`) | 0.626 (+0.139*) | 0.783 | 0.875 | 0.369 |
| fuzzy raw (trigram) | 0.679 | 0.819 | 0.854 | 0.459 |
| fuzzy + snowball | 0.690 (+0.012 [−0.001, +0.028]) | 0.838 | 0.917 | 0.462 |
| fuzzy + snowball + stem expansion (`.fz`) | 0.710 (+0.031 [+0.013, +0.052]*) | 0.861 (+0.042*) | 0.917 | 0.502 (+0.043*) |
| fuzzy + lemma+en `.fz` | 0.706 (+0.027*) | 0.856 | 0.958 | 0.487 |

English: LongMemEval held-out bm25 0.887 → 0.899 NDCG@10 with Snowball
(+0.012 [0.000, +0.026]); `fuzzy~snowball.fz` 0.900 → 0.901 (n.s.). S1 bm25/fuzzy
unchanged at noise 0/10k (MRR 0.875); typo probes unchanged (fuzzy 1.0, bm25 0.387).
Lemma beats Snowball on bm25 by about +0.02 MRR (CI not computed for that pair)
and clearly on rare names, but it needs 16 MB of dictionaries, gives odd lemmas for
unknown words (`деплой` → `деплый`) and is ~800× slower per uncached word (159 µs vs 0.2 µs).

**2. Inside the default `auto` fusion the effect is about zero.** `auto` with
Snowball or lemma stays within ±0.005 of raw `auto` on every set
(Russian all 0.890 vs 0.890 at Cyrillic scale 0; at scale 1 `snowball.fz` 0.850
vs 0.841, +0.009 n.s.; e5-small +0.012 [+0.001, +0.026]* only at scale 1;
LongMemEval held-out 0.964 → 0.962 [−0.013, +0.006]; tune set 0.964 → 0.959;
S1 unchanged, agent probe at 10k 0.906 → 0.938 n.s.). The replace-style `.only`
variant is worse: Russian −0.025 [−0.059, +0.004] / −0.029 [−0.062, −0.002]* (lemma),
LongMemEval −0.005 [−0.015, +0.005]. Hence the defaults: stemming on for the
explicit `bm25`/`fuzzy`/`exact` modes (`SEARCH_LEXICAL_NORMALIZER=snowball`), off
for the lists fused inside `auto`/`hybrid` (`SEARCH_FUSION_NORMALIZER=none`).

**Why the earlier stemming attempt did not help.** That attempt replaced words
by stems (no raw term) in the fused BM25 list; its scratch code was not kept, so
I re-ran that variant (`.only`, measured at Cyrillic scale 1 on the earlier
114-query set): it reproduces the direction (−0.03 on Russian, ≈ −0.005 on
LongMemEval). Replacing
words by stems conflates unrelated words and removes the "exact form wins"
signal, and, more importantly, the keyword list was never failing for recall in
fusion. Its problem is dilution: RRF scores by rank only, so any keyword hit
at rank 1 adds the same boost whether it matched a rare name or a common service
word; with the repeated names/words of the Russian distractors that pushes
non-gold neighbours above a gold document the embedding already ranked 1-3.
Morphology repairs the keyword list on its own (table above) but cannot repair
that, and e5 already handles Russian word forms.

**3. Lower keyword weight for Cyrillic queries.** Sweep on the Russian set
(MRR, all 132 queries, vs embedding): scale 0: +0.004 [0.000, +0.011]; 0.5:
−0.023 [−0.050, −0.002]*; 1: −0.045 [−0.077, −0.017]* (e5-small, 126 queries, earlier script
revision: 0 / −0.018 / −0.020, CIs include 0). Zeroing the weight for every Cyrillic query would also remove
the gain of keyword search on a rare Latin tool name inside a Russian question
(`ru_latin` 0.917 → 1.000, n=6), so the scale applies only to Cyrillic queries
without a Latin word; identifier and mixed-script queries keep the full weights.
Default `SEARCH_FUSION_CYRILLIC_SCALE=0`: pure Russian questions use embeddings
only (and skip building the lexical index). English results are unaffected.

**4. Cost.** 10 000 Russian facts, one core: raw index build 154 ms, Snowball 269 ms
(+75%, +30 MB for the extra terms), lemma+en 253 ms plus ~55 ms to load the
dictionaries (+60 MB RSS); `.fz` build time is within the run-to-run noise of Snowball (190–270 ms). Search latency per
query stays at 0.0–0.2 ms for BM25 and 2–4 ms for fuzzy. Dependencies: PyStemmer
wheel 0.75 MB (core dependency); pymorphy3 + pymorphy3-dicts-ru + dawg2-python
about 8.5 MB wheels / 16 MB installed (optional `lemma` extra). Because `auto`
does not stem by default, the default path pays none of this.

**5. e5 prompt prefixes.** The code default stays empty (documented setting).
A code default would silently change the query side of stores whose passages
were embedded without a prefix (vectors carry no record of it), and the
benchmarks show no gain from prefixes: Russian set embedding MRR prefixed/prefixed
0.884, plain/plain 0.892, query prefixed over plain stored 0.904, query plain
over prefixed stored 0.875; LongMemEval first 20 questions NDCG@10 0.914 prefixed,
0.943 plain, 0.925 / 0.924 mixed (n=20, noisy).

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
