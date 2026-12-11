"""Train the headline importance ranker from labeled AI headline batches."""
import csv
from pathlib import Path
from typing import List, Tuple

import joblib
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import classification_report
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline


BACKEND_DIR = Path(__file__).resolve().parent
DATA_DIR = BACKEND_DIR.parent / "ml"
MODEL_PATH = BACKEND_DIR / "headline_ranker.joblib"
REQUIRED_COLUMNS = {"title", "summary", "label_ai"}


def load_training_data() -> Tuple[List[str], List[int]]:
    """Load labeled headlines from all labeled AI batches."""
    data_files = sorted(DATA_DIR.glob("labeled_ai_batch*.csv"))
    if not data_files:
        raise FileNotFoundError(f"No labeled AI batch CSV files found in {DATA_DIR}")

    texts: List[str] = []
    labels: List[int] = []
    for data_file in data_files:
        with data_file.open(encoding="utf-8-sig", newline="") as csv_file:
            reader = csv.DictReader(csv_file)
            columns = set(reader.fieldnames or [])
            missing_columns = REQUIRED_COLUMNS - columns
            if missing_columns:
                raise ValueError(
                    f"{data_file.name} is missing columns: "
                    f"{', '.join(sorted(missing_columns))}"
                )

            for row in reader:
                raw_label = (row["label_ai"] or "").strip()
                if raw_label not in {"0", "1"}:
                    raise ValueError(
                        f"Invalid label_ai value {raw_label!r} in {data_file.name}"
                    )
                title = (row["title"] or "").strip()
                summary = (row["summary"] or "").strip()
                texts.append(f"{title} {summary}".strip())
                labels.append(int(raw_label))

    if len(set(labels)) != 2:
        raise ValueError("Training data must contain both label_ai values 0 and 1")
    return texts, labels


def build_ranker() -> Pipeline:
    """Create the text vectorizer and balanced logistic regression model."""
    return Pipeline(
        [
            (
                "tfidf",
                TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True),
            ),
            ("classifier", LogisticRegression(class_weight="balanced")),
        ]
    )


def main() -> None:
    texts, labels = load_training_data()
    train_texts, test_texts, train_labels, test_labels = train_test_split(
        texts,
        labels,
        test_size=0.2,
        random_state=42,
        stratify=labels,
    )

    ranker = build_ranker()
    ranker.fit(train_texts, train_labels)
    predictions = ranker.predict(test_texts)
    print(
        classification_report(
            test_labels,
            predictions,
            labels=[0, 1],
            target_names=["not important", "important"],
            zero_division=0,
        )
    )

    ranker.fit(texts, labels)
    joblib.dump(ranker, MODEL_PATH)
    print(f"Saved headline ranker to {MODEL_PATH}")


if __name__ == "__main__":
    main()
