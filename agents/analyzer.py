"""Deterministic, structured news analysis for NovaPress AI.

This is the free/default analyzer: it needs no LLM or API key.  It produces
explainable category, keyword, entity, summary, score, claim, and review
metadata while preserving the original article fields for downstream stages.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import Counter
from datetime import timezone
from pathlib import Path
from typing import Any

import config
from agents.common import (
    atomic_write_json,
    canonical_category,
    clean_html_text,
    detect_language,
    iso_utc,
    normalize_title,
    parse_datetime,
    read_json,
    sha256_text,
    truncate_text,
    unique_preserving_order,
    utc_now,
    word_count,
)


ANALYZER_VERSION = "deterministic-analyzer-2.0"
PROMPT_VERSION = "not-applicable-deterministic-v1"
INPUT_FILE = config.NEWS_OUTPUT_FILE
OUTPUT_FILE = config.ANALYZED_OUTPUT_FILE
KEYWORDS_DIR = config.KEYWORDS_DIR

_KEYWORD_FILE_CATEGORIES = {
    "bangladesh": "Bangladesh",
    "international": "International",
    "sports": "Sports",
    "technology": "Technology",
    "beauty": "Women's Lifestyle",
    "health": "Women's Lifestyle",
    "women": "Women's Lifestyle",
}

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has", "have",
    "in", "is", "it", "of", "on", "or", "that", "the", "to", "was", "were", "will",
    "with", "after", "before", "over", "under", "new", "says", "said",
    "এবং", "করে", "হয়েছে", "হবে", "থেকে", "জন্য", "একটি", "এই", "ওই", "না",
}

_SENSITIVE_TERMS: dict[str, tuple[str, ...]] = {
    "allegations": ("allegation", "alleged", "accused", "অভিযোগ", "অভিযুক্ত"),
    "death": ("dead", "death", "killed", "died", "মৃত", "নিহত", "মারা গেছেন"),
    "disaster": ("earthquake", "flood", "cyclone", "fire", "explosion", "disaster", "ভূমিকম্প", "বন্যা", "ঘূর্ণিঝড়", "আগুন", "বিস্ফোরণ"),
    "health": ("vaccine", "disease", "hospital", "treatment", "medicine", "outbreak", "টিকা", "রোগ", "হাসপাতাল", "চিকিৎসা", "ওষুধ"),
    "minors": ("child", "children", "minor", "school student", "শিশু", "কিশোর", "শিক্ষার্থী"),
    "sexual_content": ("rape", "sexual assault", "ধর্ষণ", "যৌন নির্যাতন"),
    "elections": ("election", "vote", "voting", "নির্বাচন", "ভোট"),
    "financial": ("bank", "stock market", "inflation", "loan", "ব্যাংক", "শেয়ার বাজার", "মুদ্রাস্ফীতি", "ঋণ"),
    "crime": ("arrest", "murder", "crime", "police", "গ্রেপ্তার", "হত্যা", "অপরাধ", "পুলিশ"),
}

_IMPACT_TERMS = (
    "government", "parliament", "election", "hospital", "disaster", "economy",
    "bank", "court", "police", "university", "সরকার", "জাতীয় সংসদ", "নির্বাচন",
    "হাসপাতাল", "অর্থনীতি", "ব্যাংক", "আদালত", "পুলিশ", "বিশ্ববিদ্যালয়",
)
_URGENCY_TERMS = ("breaking", "urgent", "latest", "live", "ব্রেকিং", "সর্বশেষ", "জরুরি")
_EMOTION_TERMS = ("amazing", "shocking", "viral", "record", "first", "historic", "ভাইরাল", "রেকর্ড", "ঐতিহাসিক")
_CLICKBAIT_TERMS = ("you won't believe", "shocking truth", "must see", "secret revealed", "চমকে যাবেন")
_LOCATION_TERMS = (
    "Dhaka", "Chattogram", "Khulna", "Rajshahi", "Barishal", "Sylhet", "Rangpur",
    "Mymensingh", "Cumilla", "Bangladesh", "India", "China", "United States",
    "ঢাকা", "চট্টগ্রাম", "খুলনা", "রাজশাহী", "বরিশাল", "সিলেট", "রংপুর", "বাংলাদেশ",
)


_KEYWORD_CACHE: dict[tuple[str, float], dict[str, list[str]]] = {}


def load_keywords(keywords_dir: str | Path | None = None) -> dict[str, list[str]]:
    """Load keyword files and merge them into the five editorial categories."""

    directory = Path(keywords_dir or KEYWORDS_DIR)
    keyword_db: dict[str, list[str]] = {}
    if not directory.exists():
        return keyword_db
    try:
        cache_key = (str(directory.resolve()), max(path.stat().st_mtime for path in directory.glob("*.json")))
    except ValueError:
        cache_key = (str(directory), 0.0)
    if cache_key in _KEYWORD_CACHE:
        return {category: list(values) for category, values in _KEYWORD_CACHE[cache_key].items()}
    for path in sorted(directory.glob("*.json")):
        category = _KEYWORD_FILE_CATEGORIES.get(path.stem.casefold())
        if not category:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        raw = data.get("keywords", []) if isinstance(data, dict) else data
        if not isinstance(raw, list):
            continue
        cleaned = [str(item).strip().casefold() for item in raw if isinstance(item, str) and item.strip()]
        keyword_db.setdefault(category, []).extend(cleaned)
    result = {category: list(dict.fromkeys(values)) for category, values in keyword_db.items()}
    _KEYWORD_CACHE[cache_key] = {category: list(values) for category, values in result.items()}
    return result


def clean_text(text: Any) -> str:
    """Legacy-compatible lowercase text normalization for keyword matching."""

    value = clean_html_text(text).casefold()
    value = re.sub(r"https?://\S+|www\.\S+", " ", value)
    # Keep Unicode letters, combining marks (important for Bengali vowel
    # signs), and numbers; remove punctuation/symbols only.
    value = "".join(
        char if char.isspace() or char.isalnum() or unicodedata.category(char).startswith("M") else " "
        for char in value
    )
    return re.sub(r"\s+", " ", value).strip()


def _term_in_text(term: str, text: str) -> bool:
    term = term.strip().casefold()
    if not term or not text:
        return False
    if re.fullmatch(r"[a-z0-9][a-z0-9 .'-]*", term):
        pattern = r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])"
        return bool(re.search(pattern, text.casefold()))
    return term in text.casefold()


def keyword_matches(text: str, keywords: list[str]) -> list[str]:
    tokens = set(text.split())
    matches: list[str] = []
    for keyword in keywords:
        normalized = keyword.strip().casefold()
        if not normalized:
            continue
        # Fast path for the large keyword registries: single-token ASCII
        # keywords can be checked against the token set, and phrases only
        # need a regex check when their first token is present.
        if re.fullmatch(r"[a-z0-9]+", normalized):
            if normalized in tokens:
                matches.append(keyword)
            continue
        first_token = normalized.split()[0].strip(".'-")
        if re.fullmatch(r"[a-z0-9]+", first_token) and first_token not in tokens:
            continue
        if _term_in_text(keyword, text):
            matches.append(keyword)
    return list(dict.fromkeys(matches))


def calculate_category_score(title: str, summary: str, content: str, keywords: list[str]) -> dict[str, Any]:
    title_matches = keyword_matches(title, keywords)
    summary_matches = keyword_matches(summary, keywords)
    content_matches = keyword_matches(content, keywords)
    return {
        "score": len(title_matches) * 3 + len(summary_matches) * 2 + len(content_matches),
        "title_matches": title_matches,
        "summary_matches": summary_matches,
        "content_matches": content_matches,
        "all_matches": list(dict.fromkeys(title_matches + summary_matches + content_matches)),
    }


def _tokens(text: Any) -> set[str]:
    return {
        token
        for token in re.findall(r"[\w\u0980-\u09FF]+", clean_text(text), flags=re.UNICODE)
        if len(token) > 2 and token not in _STOPWORDS
    }


def article_similarity(left: dict[str, Any], right: dict[str, Any]) -> float:
    if left.get("canonical_url") and left.get("canonical_url") == right.get("canonical_url"):
        return 1.0
    if left.get("fingerprint") and left.get("fingerprint") == right.get("fingerprint"):
        return 1.0
    if left.get("story_fingerprint") and left.get("story_fingerprint") == right.get("story_fingerprint"):
        return 0.95
    left_title, right_title = _tokens(left.get("title")), _tokens(right.get("title"))
    left_all = left_title | _tokens(left.get("summary"))
    right_all = right_title | _tokens(right.get("summary"))
    title_similarity = len(left_title & right_title) / len(left_title | right_title) if left_title and right_title else 0.0
    all_similarity = len(left_all & right_all) / len(left_all | right_all) if left_all and right_all else 0.0
    return round(max(title_similarity, all_similarity), 4)


def _primary_rank(article: dict[str, Any]) -> tuple[float, float, int, str]:
    trust = {1: 100, 2: 75, 3: 35}.get(int(article.get("trust_tier") or 2), 50)
    completeness = float(article.get("completeness_score") or 0)
    return (trust, completeness, len(str(article.get("summary") or "")), str(article.get("published_at") or ""))


def cluster_articles(articles: list[dict[str, Any]], *, threshold: float = 0.38) -> list[dict[str, Any]]:
    """Group exact/near duplicates into event clusters.

    Every item is retained.  One primary item is selected per cluster and
    the remaining items are exposed as corroborating sources.
    """

    items = [dict(article) for article in articles if isinstance(article, dict)]
    parent = list(range(len(items)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    for left in range(len(items)):
        for right in range(left + 1, len(items)):
            if article_similarity(items[left], items[right]) >= threshold:
                union(left, right)

    groups: dict[int, list[int]] = {}
    for index in range(len(items)):
        groups.setdefault(find(index), []).append(index)

    for indexes in groups.values():
        primary_index = max(indexes, key=lambda idx: _primary_rank(items[idx]))
        primary = items[primary_index]
        cluster_id = "cluster-" + sha256_text(*sorted(str(items[idx].get("id") or idx) for idx in indexes))[:16]
        corroborating = [
            {
                "id": items[idx].get("id"),
                "source": items[idx].get("source"),
                "link": items[idx].get("canonical_url") or items[idx].get("link"),
                "title": items[idx].get("title"),
                "trust_tier": items[idx].get("trust_tier"),
            }
            for idx in indexes
            if idx != primary_index
        ]
        for idx in indexes:
            items[idx]["event_cluster_id"] = cluster_id
            items[idx]["cluster_size"] = len(indexes)
            items[idx]["is_primary"] = idx == primary_index
            items[idx]["primary_id"] = primary.get("id")
            items[idx]["duplicate_of"] = None if idx == primary_index else primary.get("id")
            items[idx]["corroborating_sources"] = corroborating if idx == primary_index else []
            items[idx]["corroborating_count"] = len(corroborating) if idx == primary_index else 0
    return items


def extract_entities(article: dict[str, Any], matched_keywords: list[str] | None = None) -> list[dict[str, Any]]:
    text = " ".join(str(article.get(key) or "") for key in ("title", "summary", "content"))
    entities: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def add(name: str, entity_type: str) -> None:
        cleaned = re.sub(r"\s+", " ", name).strip(" ,.;:()[]")
        key = (cleaned.casefold(), entity_type)
        if len(cleaned) < 2 or key in seen:
            return
        seen.add(key)
        start = text.casefold().find(cleaned.casefold())
        entities.append(
            {
                "name": cleaned,
                "type": entity_type,
                "source_span": {"start": start, "end": start + len(cleaned)} if start >= 0 else None,
                "confidence": 0.75 if entity_type != "keyword" else 0.65,
            }
        )

    for phrase in re.findall(r"\b(?:[A-Z][A-Za-z0-9&.'-]+)(?:\s+(?:[A-Z][A-Za-z0-9&.'-]+|of|the|and)){0,4}\b", text):
        lowered = phrase.casefold()
        if lowered in {"the", "a", "an"}:
            continue
        entity_type = "organization" if any(word in lowered for word in ("university", "bank", "commission", "ministry", "court", "council", "institute")) else "proper_name"
        add(phrase, entity_type)
    for acronym in re.findall(r"\b[A-Z]{2,8}\b", text):
        add(acronym, "organization_or_acronym")
    for location in _LOCATION_TERMS:
        if _term_in_text(location, text):
            add(location, "location")
    for date_text in re.findall(r"\b\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{4}\b", text):
        add(date_text, "date")
    for keyword in (matched_keywords or [])[:12]:
        add(keyword, "keyword")
    return entities[:40]


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"(?<=[.!?।])\s+", text or "") if part.strip()]


def _extract_claims(article: dict[str, Any], corroborating_count: int) -> list[dict[str, Any]]:
    claims: list[dict[str, Any]] = []
    for sentence in _sentences(str(article.get("summary") or ""))[:8]:
        if re.search(r"\d|alleg|accus|announc|said|according|ঘোষণা|জানিয়েছে|অভিযোগ", sentence, flags=re.I):
            claims.append(
                {
                    "claim": truncate_text(sentence, 300),
                    "status": "partially_corroborated" if corroborating_count else "unverified",
                    "evidence": [
                        {
                            "source": article.get("source"),
                            "link": article.get("canonical_url") or article.get("link"),
                        }
                    ],
                    "requires_human_review": corroborating_count == 0,
                }
            )
    return claims[:5]


def _recency_score(article: dict[str, Any]) -> float:
    published = parse_datetime(article.get("published_at") or article.get("published"))
    if not published:
        return 30.0
    age_hours = max(0.0, (utc_now() - published.astimezone(timezone.utc)).total_seconds() / 3600)
    if age_hours <= 2:
        return 100.0
    if age_hours <= 6:
        return 85.0
    if age_hours <= 24:
        return 65.0
    if age_hours <= 72:
        return 40.0
    return 20.0


def _clamp_score(value: float) -> int:
    return int(round(max(0.0, min(100.0, value))))


def analyze_news(
    news: dict[str, Any],
    keyword_db: dict[str, list[str]] | None = None,
    *,
    cluster_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Analyze one normalized article and return a merged structured record."""

    keyword_db = keyword_db if keyword_db is not None else load_keywords()
    title_clean = clean_text(news.get("title"))
    summary_clean = clean_text(news.get("summary"))
    content_clean = clean_text(news.get("content"))
    category_results = {
        category: calculate_category_score(title_clean, summary_clean, content_clean, keywords)
        for category, keywords in keyword_db.items()
    }
    source_category = canonical_category(news.get("source_category") or news.get("category"))

    def effective_score(item: tuple[str, dict[str, Any]]) -> int:
        category, result = item
        # The feed's editorial section is meaningful evidence; without this
        # a Dhaka technology story can be misread as general Bangladesh news
        # merely because place/institution keywords overlap.
        return int(result["score"]) + (8 if category == source_category else 0)

    ranked = sorted(category_results.items(), key=effective_score, reverse=True)
    best_category, best_result = ranked[0] if ranked else ("International", {"score": 0, "all_matches": [], "title_matches": [], "summary_matches": [], "content_matches": []})
    second_score = effective_score(ranked[1]) if len(ranked) > 1 else 0
    if best_result["score"] < 3:
        verified_category = source_category
        category_confidence = 0.55 if source_category else 0.35
        matched = category_results.get(verified_category, best_result)
    else:
        verified_category = best_category
        best_effective_score = effective_score((best_category, best_result))
        margin = max(0.0, (best_effective_score - second_score) / max(1, best_effective_score))
        category_confidence = round(min(0.97, 0.55 + margin * 0.25 + min(0.17, len(best_result["all_matches"]) * 0.03)), 3)
        if verified_category == source_category:
            category_confidence = round(min(0.99, category_confidence + 0.05), 3)
        matched = best_result

    full_text = " ".join(str(news.get(key) or "") for key in ("title", "summary", "content"))
    detected_language, detected_confidence = detect_language(full_text, fallback=str(news.get("language") or "en"))
    language = str(news.get("language") or detected_language)
    language_confidence = float(news.get("language_confidence") or detected_confidence or 0.5)
    if detected_confidence >= 0.8:
        language = detected_language
        language_confidence = max(language_confidence, detected_confidence)

    context = cluster_context or news
    corroborating_count = int(context.get("corroborating_count") or max(0, int(context.get("cluster_size") or 1) - 1))
    is_primary = bool(context.get("is_primary", True))
    trust_tier = int(news.get("trust_tier") or 2)
    authority = {1: 100.0, 2: 75.0, 3: 35.0}.get(trust_tier, 50.0)
    completeness = float(news.get("completeness_score") or 0)
    if not completeness:
        fields = [news.get("title"), news.get("link"), news.get("summary"), news.get("source"), news.get("published_at")]
        completeness = sum(1 for value in fields if value) / len(fields)
    recency = _recency_score(news)
    relevance = min(100.0, best_result["score"] * 8.0)
    corroboration = min(100.0, corroborating_count * 45.0 + (35.0 if trust_tier == 1 else 15.0))
    impact_hits = sum(1 for term in _IMPACT_TERMS if _term_in_text(term, full_text))
    urgency_hits = sum(1 for term in _URGENCY_TERMS if _term_in_text(term, full_text))
    emotion_hits = sum(1 for term in _EMOTION_TERMS if _term_in_text(term, full_text))
    summary_quality = min(100.0, word_count(news.get("summary")) * 3.0)
    attribution_quality = 100.0 if news.get("source") and (news.get("canonical_url") or news.get("link")) else 0.0

    score_components = {
        "recency": round(recency, 1),
        "source_authority": authority,
        "completeness": round(completeness * 100, 1),
        "corroboration": corroboration,
        "category_relevance": relevance,
        "public_impact_signals": min(100.0, impact_hits * 25.0),
        "urgency_signals": min(100.0, urgency_hits * 40.0),
        "emotion_novelty_signals": min(100.0, emotion_hits * 35.0),
        "summary_quality": summary_quality,
        "attribution": attribution_quality,
    }
    scores = {
        "trending": _clamp_score(recency * 0.35 + corroboration * 0.25 + relevance * 0.20 + score_components["urgency_signals"] * 0.20),
        "viral": _clamp_score(score_components["emotion_novelty_signals"] * 0.35 + recency * 0.25 + relevance * 0.20 + corroboration * 0.20),
        "importance": _clamp_score(score_components["public_impact_signals"] * 0.35 + authority * 0.25 + corroboration * 0.20 + relevance * 0.20),
        "quality": _clamp_score(authority * 0.25 + completeness * 25 + corroboration * 0.25 + summary_quality * 0.15 + attribution_quality * 0.10),
    }

    review_flags: list[str] = []
    for flag, terms in _SENSITIVE_TERMS.items():
        if any(_term_in_text(term, full_text) for term in terms):
            review_flags.append(f"sensitive:{flag}")
    if trust_tier >= 3:
        review_flags.append("source:tier_3_requires_corroboration")
    if corroborating_count == 0 and trust_tier > 1:
        review_flags.append("verification:single_source")
    if word_count(news.get("summary")) < 12:
        review_flags.append("quality:thin_summary")
    if any(_term_in_text(term, full_text) for term in _CLICKBAIT_TERMS):
        review_flags.append("quality:clickbait_language")
    if not news.get("source") or not (news.get("canonical_url") or news.get("link")):
        review_flags.append("quality:missing_attribution")
    if not is_primary:
        review_flags.append("duplicate:non_primary_cluster_item")

    sensitive = any(flag.startswith("sensitive:") for flag in review_flags)
    quality_hold = scores["quality"] < 35 or "quality:missing_attribution" in review_flags or not is_primary
    draft_eligible = is_primary and not quality_hold
    state = "quality_hold" if quality_hold else ("editor_review" if sensitive else "analyzed")
    priority = "HIGH" if scores["importance"] >= 70 else ("MEDIUM" if scores["importance"] >= 45 else "LOW")
    matched_keywords = matched.get("all_matches", [])
    entities = extract_entities(news, matched_keywords)
    summary_text = clean_html_text(news.get("summary") or news.get("content") or news.get("title"))
    card_summary = truncate_text(_sentences(summary_text)[0] if _sentences(summary_text) else summary_text, 220)
    editorial_brief = truncate_text(summary_text, 700)
    claims = _extract_claims(news, corroborating_count)
    fact_check_status = (
        "partially_corroborated"
        if corroborating_count
        else ("requires_human_review" if sensitive or trust_tier >= 3 else "unverified")
    )
    analysis = {
        "analyzer_version": ANALYZER_VERSION,
        "model_version": ANALYZER_VERSION,
        "prompt_version": PROMPT_VERSION,
        "input_id": news.get("id"),
        "analyzed_at": iso_utc(),
        "verified_category": verified_category,
        "category_confidence": category_confidence,
        "category_scores": {category: result["score"] for category, result in category_results.items()},
        "keywords": matched_keywords,
        "entities": entities,
        "summary": editorial_brief,
        "card_summary": card_summary,
        "editorial_brief": editorial_brief,
        "scores": scores,
        "score_components": score_components,
        "confidence": round((category_confidence + language_confidence + completeness) / 3, 3),
        "language": language,
        "language_confidence": round(language_confidence, 3),
        "review_flags": review_flags,
        "requires_human_review": sensitive or trust_tier >= 3,
        "fact_check_status": fact_check_status,
        "claims": claims,
        "event_cluster_id": context.get("event_cluster_id"),
        "cluster_size": int(context.get("cluster_size") or 1),
        "is_primary": is_primary,
        "corroborating_sources": context.get("corroborating_sources") or [],
        "validation_errors": [],
    }

    result = dict(news)
    result.update(
        {
            "category": verified_category,
            "verified_category": verified_category,
            "source_category": source_category,
            "language": language,
            "language_confidence": round(language_confidence, 3),
            "category_score": best_result["score"],
            "total_score": best_result["score"],
            "priority": priority,
            # Legacy field: this means eligible for drafting, never
            # publication approval.  Publication requires editorial review.
            "approved": draft_eligible,
            "draft_eligible": draft_eligible,
            "matched_keywords": matched_keywords,
            "title_matches": matched.get("title_matches", []),
            "summary_matches": matched.get("summary_matches", []),
            "content_matches": matched.get("content_matches", []),
            "keywords": matched_keywords,
            "entities": entities,
            "scores": scores,
            "review_flags": review_flags,
            "requires_human_review": analysis["requires_human_review"],
            "fact_check_status": fact_check_status,
            "claims": claims,
            "analysis": analysis,
            "state": state,
            "status": state,
        }
    )
    return result


def analyze_all_news(
    input_file: str | Path | None = None,
    output_file: str | Path | None = None,
    *,
    articles: list[dict[str, Any]] | None = None,
    keyword_db: dict[str, list[str]] | None = None,
    write_output: bool = True,
) -> list[dict[str, Any]]:
    """Cluster and analyze all collected articles; return the records."""

    if articles is None:
        data = read_json(Path(input_file or INPUT_FILE), default=[])
        articles = data if isinstance(data, list) else []
    keyword_db = keyword_db if keyword_db is not None else load_keywords()
    clustered = cluster_articles(articles)
    analyzed = [analyze_news(article, keyword_db, cluster_context=article) for article in clustered]
    analyzed.sort(
        key=lambda item: (
            bool(item.get("is_primary")),
            int(item.get("scores", {}).get("importance", 0)),
            str(item.get("published_at") or ""),
        ),
        reverse=True,
    )
    if write_output:
        atomic_write_json(Path(output_file or OUTPUT_FILE), analyzed)
    return analyzed


if __name__ == "__main__":
    results = analyze_all_news()
    counts = Counter(item.get("category", "unknown") for item in results)
    print(f"Analyzed {len(results)} articles: {dict(counts)}")
