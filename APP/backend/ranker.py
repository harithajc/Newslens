"""Score and sort articles using the trained headline importance model."""
from functools import lru_cache
from pathlib import Path
from typing import Dict, List

import joblib


MODEL_PATH = Path(__file__).with_name("headline_ranker.joblib")
HIGH_IMPACT_KEYWORDS = (
    "government",
    "policy",
    "court",
    "supreme",
    "rbi",
    "economy",
    "budget",
    "isro",
    "election",
    "minister",
    "arrested",
    "investigation",
    "crisis",
    "crash",
    "safety",
)
EVERGREEN_KEYWORDS = (
    "quote of the day",
    "horoscope",
    "zodiac",
    "box office",
    "trailer",
    "cast",
    "joins",
    "fashion",
    "recipe",
)


@lru_cache(maxsize=1)
def _load_ranker():
    if not MODEL_PATH.is_file():
        raise FileNotFoundError(
            f"Headline ranker model not found at {MODEL_PATH}; "
            "run train_ranker.py to create it"
        )
    return joblib.load(MODEL_PATH)


def rank_articles(articles: List[Dict[str, object]]) -> List[Dict[str, object]]:
    """Add a 0-100 importance score and sort articles from highest to lowest."""
    if not articles:
        return []

    texts = [
        f"{str(article.get('title') or '').strip()} "
        f"{str(article.get('summary') or '').strip()}".strip()
        for article in articles
    ]
    probabilities = _load_ranker().predict_proba(texts)[:, 1] * 100

    ranked_articles = []
    for article, text, probability in zip(articles, texts, probabilities):
        score = float(probability)
        if str(article.get("section") or "").casefold() == "top":
            score += 12

        normalized_text = text.casefold()
        if any(keyword in normalized_text for keyword in HIGH_IMPACT_KEYWORDS):
            score += 10
        if any(keyword in normalized_text for keyword in EVERGREEN_KEYWORDS):
            score -= 15

        ranked_articles.append(
            {
                **article,
                "importance_score": round(min(98.0, max(5.0, score)), 2),
            }
        )
    return sorted(
        ranked_articles,
        key=lambda article: article["importance_score"],
        reverse=True,
    )
