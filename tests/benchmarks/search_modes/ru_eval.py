#!/usr/bin/env python3
"""Small Russian / cross-lingual retrieval probe (offline, no graph DB).

Agents store facts in their own language, so this set mixes Russian facts,
English facts and Russian queries. Hand-written gold facts compete with
template distractors on the same topics. Query groups:

* ``ru_para`` — Russian paraphrases with different word forms (cases).
* ``ru_typo`` — one-letter typos in Russian content words.
* ``ru_ident`` — identifiers inside Russian text.
* ``ru_recency`` — "what is it now": an old and a newer fact compete; gold is
  the newer one (``created_at`` 90 vs 2 days ago).
* ``cross`` — Russian query to an English fact and English query to a Russian
  fact.

* ``ru_morph`` / ``ru_syn`` — 36 + 36 more paraphrase queries over facts that
  each have a same-topic sibling fact (see ``ru_para_data.py``).

* ``ru_rare`` — 12 queries naming an invented rare proper name in another case.

* ``ru_latin`` — 6 Russian questions around one rare Latin tool name.

Small by design (n per group 6-36): read deltas together with the CIs.

  uv run python tests/benchmarks/search_modes/ru_eval.py
"""

from __future__ import annotations

import argparse
import random
import sys
import time
from pathlib import Path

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
from s1_eval import cached_vectors  # noqa: E402

DAY = 86_400_000

# id -> (text, age_days)
FACTS = {
    "r01": ("Марина Ковалёва отвечает за миграцию биллинга на PostgreSQL 16.", 10),
    "r02": ("Сервис уведомлений падает, когда очередь RabbitMQ переполняется.", 12),
    "r03": ("Алексей предпочитает созвоны после обеда, утром он не отвечает.", 20),
    "r04": ("Бэкапы базы заказов хранятся в бакете s3://shop-backups/orders.", 15),
    "r05": (
        "Решили отказаться от Kafka в пользу Redis Streams для событий корзины.",
        30,
    ),
    "r06": ("Тимур Галиев ведёт онбординг новых разработчиков в команде платформы.", 8),
    "r07": ("Ночные сборки мобильного приложения запускаются в 02:00 по Москве.", 25),
    "r08": ("Лимит памяти для воркера поиска поднят до 48Gi после инцидента.", 6),
    "r09": ("Ольга не ест глютен, на корпоративе ей нужен отдельный заказ.", 40),
    "r10": ("Документацию по API публикуем через MkDocs на внутреннем портале.", 18),
    "r11": ("Тесты интеграции с банком гоняются только на стенде staging-2.", 9),
    "r12": (
        "Клиент «Ромашка» просил выгрузку отчётов в формате XLSX каждую пятницу.",
        14,
    ),
    "r13": ("Задача OPS-48217 закрыта: починили кеш авторизации в auth-gw.", 3),
    "r14": ("Пароли сервисных аккаунтов ротируются раз в 90 дней через Vault.", 50),
    "r15": ("Фронтенд собирается Vite, вебпак убрали в прошлом квартале.", 35),
    "r16": ("Денис в отпуске до конца месяца, его задачи забрала Света.", 4),
    "r17": (
        "Для распознавания чеков используем модель Tesseract с русским словарём.",
        22,
    ),
    "r18": ("Конфиг rate limiter лежит в файле deploy/limits/api_gateway.yaml.", 11),
    # recency pairs: old (90 days) and new (2 days) value of the same thing
    "v1o": ("Текущая версия мобильного приложения 3.4.", 90),
    "v1n": ("Текущая версия мобильного приложения 3.7.", 2),
    "v2o": ("Дежурным по проду назначен Игорь.", 90),
    "v2n": ("Дежурным по проду назначена Катя.", 2),
    "v3o": ("Бюджет проекта «Орион» составляет 2 миллиона рублей.", 90),
    "v3n": ("Бюджет проекта «Орион» увеличили до 3 миллионов рублей.", 2),
    "v4o": ("Основной регион развёртывания eu-central-1.", 90),
    "v4n": ("Основной регион развёртывания перенесли в eu-north-1.", 2),
    # English facts for cross-lingual queries
    "e01": (
        "The payment gateway retries failed webhooks three times with backoff.",
        16,
    ),
    "e02": (
        "Grafana dashboards for the checkout service live in folder Checkout-Prod.",
        21,
    ),
    "e03": ("Nina prefers written status updates over daily standups.", 27),
    "e04": ("The data warehouse refresh runs every six hours from Airflow.", 13),
}

QUERIES = [
    # ru_para
    ("ru_para", "кто занимается переносом биллинга на постгрес", ["r01"]),
    ("ru_para", "почему падают уведомления", ["r02"]),
    ("ru_para", "когда лучше звонить Алексею", ["r03"]),
    ("ru_para", "где лежат резервные копии заказов", ["r04"]),
    ("ru_para", "что выбрали вместо кафки для корзины", ["r05"]),
    ("ru_para", "кто помогает новичкам освоиться в платформенной команде", ["r06"]),
    ("ru_para", "во сколько стартуют ночные сборки мобилки", ["r07"]),
    ("ru_para", "сколько памяти у поискового воркера", ["r08"]),
    ("ru_para", "какие ограничения в еде у Ольги", ["r09"]),
    ("ru_para", "чем публикуется документация API", ["r10"]),
    ("ru_para", "на каком стенде проверяют интеграцию с банком", ["r11"]),
    ("ru_para", "что хотел клиент Ромашка по отчётам", ["r12"]),
    ("ru_para", "как часто меняются пароли сервисных учёток", ["r14"]),
    ("ru_para", "каким сборщиком собираем фронт", ["r15"]),
    ("ru_para", "кто подменяет Дениса", ["r16"]),
    ("ru_para", "чем распознаём чеки", ["r17"]),
    # ru_typo
    ("ru_typo", "миграция билинга постргес", ["r01"]),
    ("ru_typo", "очередь RabbitMQ перепонляется", ["r02"]),
    ("ru_typo", "бэкапы заказв в бакете", ["r04"]),
    ("ru_typo", "Тимур Галеев онбординг", ["r06"]),
    ("ru_typo", "ротацыя паролей через Vault", ["r14"]),
    ("ru_typo", "распознование чеков Tesseract", ["r17"]),
    # ru_ident
    ("ru_ident", "OPS-48217", ["r13"]),
    ("ru_ident", "что было с задачей OPS-48217", ["r13"]),
    ("ru_ident", "s3://shop-backups/orders", ["r04"]),
    ("ru_ident", "где конфиг api_gateway.yaml", ["r18"]),
    ("ru_ident", "лимит 48Gi", ["r08"]),
    ("ru_ident", "стенд staging-2", ["r11"]),
    # ru_recency
    ("ru_recency", "какая сейчас версия мобильного приложения", ["v1n"]),
    ("ru_recency", "кто сейчас дежурный по проду", ["v2n"]),
    ("ru_recency", "какой текущий бюджет проекта Орион", ["v3n"]),
    ("ru_recency", "какой сейчас основной регион развёртывания", ["v4n"]),
    ("ru_recency", "what is the current mobile app version", ["v1n"]),
    ("ru_recency", "latest budget of project Orion", ["v3n"]),
    # cross
    ("cross", "сколько раз платёжный шлюз повторяет вебхуки", ["e01"]),
    ("cross", "где дашборды графаны для чекаута", ["e02"]),
    ("cross", "как Нина любит получать статус", ["e03"]),
    ("cross", "как часто обновляется хранилище данных", ["e04"]),
    ("cross", "who migrates billing to PostgreSQL", ["r01"]),
    ("cross", "when do nightly mobile builds start", ["r07"]),
    ("cross", "what does Olga not eat", ["r09"]),
    ("cross", "which tool builds the frontend", ["r15"]),
]

NAMES = [
    "Марина",
    "Алексей",
    "Тимур",
    "Ольга",
    "Денис",
    "Света",
    "Игорь",
    "Катя",
    "Нина",
    "Павел",
    "Роман",
    "Юлия",
    "Сергей",
    "Анна",
    "Глеб",
    "Вера",
]
SERVICES = [
    "биллинг",
    "поиск",
    "уведомления",
    "корзина",
    "каталог",
    "авторизация",
    "отчёты",
    "аналитика",
    "доставка",
    "склад",
    "чат поддержки",
    "рекомендации",
]
TEMPLATES = [
    "{n} отвечает за сервис «{s}» в этом квартале.",
    "Сервис «{s}» переехал на новый кластер, ответственный {n}.",
    "{n} попросил(а) добавить метрики для сервиса «{s}».",
    "Инцидент в сервисе «{s}» разбирал(а) {n}.",
    "{n} предпочитает обсуждать «{s}» в чате, а не на созвонах.",
    "Релиз сервиса «{s}» перенесли на следующую неделю по просьбе {n}.",
    "Тесты сервиса «{s}» стали нестабильными, {n} разбирается.",
    "{n} настраивает алерты для сервиса «{s}».",
    "Версия сервиса «{s}» обновлена, changelog написал(а) {n}.",
    "Бэкапы сервиса «{s}» проверяет {n} раз в неделю.",
]


def para_facts_and_queries() -> tuple:
    """Gold + sibling facts and the morph/synonym queries from ``ru_para_data``."""
    from ru_para_data import MIXED, PARA, RARE

    facts, queries = {}, []
    for i, (gold, sibling, query) in enumerate(RARE, start=1):
        facts[f"n{i:02d}"] = (gold, 20)
        facts[f"m{i:02d}"] = (sibling, 20)
        queries.append(("ru_rare", query, [f"n{i:02d}"]))
    for i, (gold, sibling, query) in enumerate(MIXED, start=1):
        facts[f"x{i:02d}"] = (gold, 20)
        facts[f"y{i:02d}"] = (sibling, 20)
        queries.append(("ru_latin", query, [f"x{i:02d}"]))
    for i, (gold, sibling, morph, syn) in enumerate(PARA, start=1):
        facts[f"p{i:02d}"] = (gold, 20)
        facts[f"q{i:02d}"] = (sibling, 20)
        queries.append(("ru_morph", morph, [f"p{i:02d}"]))
        queries.append(("ru_syn", syn, [f"p{i:02d}"]))
    return facts, queries


def distractors(count: int, seed: int = 11) -> list:
    rng = random.Random(seed)
    out, seen = [], set()
    while len(out) < count:
        t = rng.choice(TEMPLATES).format(n=rng.choice(NAMES), s=rng.choice(SERVICES))
        if t not in seen:
            seen.add(t)
            out.append((f"d{len(out):04d}", t, rng.randint(1, 120)))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--distractors", type=int, default=600)
    ap.add_argument("--model", default="intfloat/multilingual-e5-base")
    ap.add_argument("--embedder", choices=("repo", "st"), default="repo")
    ap.add_argument("--reranker", default=None)
    ap.add_argument("--reranker-onnx-file", default=None)
    ap.add_argument("--rerank-top-k", type=int, default=10)
    ap.add_argument("--rerank-strategy", default="rrf")
    ap.add_argument("--rerank-weight", type=float, default=1.0)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--out", default=None, help="write per-query MRR JSON here")
    ap.add_argument(
        "--recency-oracle",
        action="store_true",
        help="call search with prefer_recent=true for the ru_recency queries",
    )
    add_variant_args(ap)
    a = ap.parse_args()
    base_systems = systems_from(a.variants)

    now = int(time.time() * 1000)
    pf, pq = para_facts_and_queries()
    QUERIES.extend(pq)
    facts = [(k, t, age) for k, (t, age) in {**FACTS, **pf}.items()] + distractors(
        a.distractors
    )
    enc = make_embedder(a.model, "query: ", "passage: ", a.embedder, 128)
    tag = f"{a.model}|{a.embedder}"
    vecs = cached_vectors(enc, [t for _, t, _ in facts], "passage", tag)
    qvecs = cached_vectors(enc, [q for _, q, _ in QUERIES], "query", tag)
    corpus = Corpus(
        ids=[k for k, _, _ in facts],
        texts=[t for _, t, _ in facts],
        vectors=vecs,
        created_at=[now - age * DAY for _, _, age in facts],
    )
    systems = base_systems + (["embedding+rerank", "auto+rerank"] if a.reranker else [])
    groups = sorted({g for g, _, _ in QUERIES})
    res = {g: {n: {"MRR": [], "R@1": []} for n in systems} for g in ["all", *groups]}
    s = settings_from(a)
    timings: list = []
    for (g, q, gold), qv in zip(QUERIES, qvecs):
        ranked = {}
        for name in base_systems:
            ranked[name], _ = run_system(
                name, corpus, qv, q, s, now, a.recency_oracle and g == "ru_recency"
            )
        if a.reranker:
            for b in ("embedding", "auto"):
                ranked[f"{b}+rerank"] = apply_rerank(
                    ranked[b],
                    corpus,
                    q,
                    model=a.reranker,
                    onnx_file=a.reranker_onnx_file,
                    top_k=a.rerank_top_k,
                    strategy=a.rerank_strategy,
                    threads=a.threads,
                    timings=timings,
                    ce_weight=a.rerank_weight,
                )
        for name, rk in ranked.items():
            for key in ("all", g):
                res[key][name]["MRR"].append(mrr(rk, set(gold)))
                res[key][name]["R@1"].append(recall_at(rk, set(gold), 1))
    print(f"Russian / cross-lingual probe: {len(QUERIES)} queries, {len(facts)} facts")
    for g in ["all", *groups]:
        print(f"\n{g} (n={len(res[g]['embedding']['MRR'])})")
        print(table(res[g], ("MRR", "R@1"), baseline=a.baseline, ci_metric="MRR"))
    if timings:
        import numpy as np

        print(
            f"\nrerank latency (top {a.rerank_top_k}): median {np.median(timings):.0f} ms, "
            f"p95 {np.percentile(timings, 95):.0f} ms"
        )
    if a.out:
        import json

        dump = {g: {n: v["MRR"] for n, v in per.items()} for g, per in res.items()}
        Path(a.out).write_text(json.dumps(dump) + "\n")


if __name__ == "__main__":
    main()
