"""Optional stemming / lemmatization for the in-process lexical index.

The index keeps every raw token and, next to it, one extra term per token with
the prefix ``~`` holding its normalized form (stem or lemma). Queries get the
same treatment, so a Russian question in one case matches a fact written in
another, while an exact word form still scores higher than a stem-only match
(it matches twice). ``~`` can never appear in a ``\\w+`` token, so the two
kinds of terms cannot collide.

Kinds (``SEARCH_LEXICAL_NORMALIZER``):

* ``none``: raw tokens only (no extra dependency).
* ``snowball``: Snowball stemmers for Russian (Cyrillic words) and English
  (Latin words). Needs ``PyStemmer`` or ``snowballstemmer``.
* ``snowball-ru``: Snowball for Cyrillic words only.
* ``lemma``: pymorphy3 lemmas for Cyrillic words, Latin words left alone.
* ``lemma+en``: pymorphy3 lemmas for Cyrillic words, English Snowball for
  Latin words. Needs ``pymorphy3`` and ``pymorphy3-dicts-ru``.

Tokens with digits or underscores (ids, versions, paths) are never normalized.
"""

from __future__ import annotations

import logging
import re
from functools import lru_cache
from typing import Callable, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

STEM_PREFIX = "~"
NORMALIZER_KINDS = ("none", "snowball", "snowball-ru", "lemma", "lemma+en")

_CYRILLIC = re.compile(r"^[а-яё]+$")
_LATIN = re.compile(r"^[a-z]+$")


def _snowball(language: str) -> Optional[Callable[[str], str]]:
    try:
        import Stemmer  # type: ignore[import-not-found]

        return Stemmer.Stemmer(language).stemWord
    except Exception:  # noqa: BLE001 - optional dependency
        pass
    try:
        import snowballstemmer  # type: ignore[import-not-found]

        return snowballstemmer.stemmer(language).stemWord
    except Exception:  # noqa: BLE001
        return None


def _pymorphy_lemma() -> Optional[Callable[[str], str]]:
    try:
        import pymorphy3  # type: ignore[import-not-found]

        analyzer = pymorphy3.MorphAnalyzer()
    except Exception:  # noqa: BLE001
        return None

    def lemma(word: str) -> str:
        return analyzer.parse(word)[0].normal_form

    return lemma


class TermNormalizer:
    """Maps a lower-case word token to its stem or lemma (or ``None``)."""

    def __init__(
        self,
        kind: str,
        *,
        stem_weight: float = 1.0,
        fuzzy_stems: bool = False,
        stem_vocab: bool = True,
        keep_raw: bool = True,
    ) -> None:
        if kind not in NORMALIZER_KINDS or kind == "none":
            raise ValueError(f"Unsupported normalizer kind {kind!r}")
        self.kind = kind
        self.stem_weight = stem_weight
        self.fuzzy_stems = fuzzy_stems
        self.stem_vocab = stem_vocab
        # keep_raw=False replaces words by their stems (no raw term, no ``~``).
        self.keep_raw = keep_raw
        cyr: Optional[Callable[[str], str]]
        lat: Optional[Callable[[str], str]] = None
        if kind.startswith("lemma"):
            cyr = _pymorphy_lemma()
            if cyr is None:
                logger.warning(
                    "pymorphy3 is not installed; Russian lemmatization is off "
                    "(pip install 'graph-memory-mcp[lexical]')"
                )
        else:
            cyr = _snowball("russian")
            if cyr is None:
                logger.warning(
                    "PyStemmer/snowballstemmer is not installed; stemming is off "
                    "(pip install 'graph-memory-mcp[lexical]')"
                )
        if kind in ("snowball", "lemma+en"):
            lat = _snowball("english")
        self._cyr, self._lat = cyr, lat
        self.available = cyr is not None or lat is not None
        self._cache: Dict[str, Optional[str]] = {}

    @property
    def name(self) -> str:
        return self.kind

    def stem(self, token: str) -> Optional[str]:
        """Normalized form of ``token`` or ``None`` when it is not normalized."""
        try:
            return self._cache[token]
        except KeyError:
            pass
        out: Optional[str] = None
        if self._cyr is not None and _CYRILLIC.match(token):
            out = self._cyr(token).replace("ё", "е")
        elif self._lat is not None and _LATIN.match(token):
            out = self._lat(token)
        if len(self._cache) > 200_000:
            self._cache.clear()
        self._cache[token] = out
        return out

    def replace(self, tokens: Iterable[str]) -> List[str]:
        """Tokens with every stemmable word replaced by its stem."""
        return [self.stem(t) or t for t in tokens]

    def terms(self, tokens: Iterable[str]) -> List[str]:
        """``~stem`` terms for the stemmable tokens (one per token, in order)."""
        out: List[str] = []
        for token in tokens:
            s = self.stem(token)
            if s:
                out.append(STEM_PREFIX + s)
        return out


@lru_cache(maxsize=16)
def _cached(
    kind: str,
    stem_weight: float,
    fuzzy_stems: bool,
    stem_vocab: bool,
    keep_raw: bool,
):
    return TermNormalizer(
        kind,
        stem_weight=stem_weight,
        fuzzy_stems=fuzzy_stems,
        stem_vocab=stem_vocab,
        keep_raw=keep_raw,
    )


def make_normalizer(
    kind: Optional[str],
    *,
    stem_weight: float = 1.0,
    fuzzy_stems: bool = False,
    stem_vocab: bool = True,
    keep_raw: bool = True,
) -> Optional[TermNormalizer]:
    """Shared normalizer for ``kind`` or ``None`` (``none``/empty/unavailable)."""
    k = (kind or "none").strip().lower().replace("_", "-")
    if k in ("", "none", "off", "false"):
        return None
    if k not in NORMALIZER_KINDS:
        raise ValueError(
            f"Invalid lexical normalizer {kind!r}; expected one of "
            f"{', '.join(NORMALIZER_KINDS)}"
        )
    norm = _cached(k, stem_weight, fuzzy_stems, stem_vocab, keep_raw)
    return norm if norm.available else None
