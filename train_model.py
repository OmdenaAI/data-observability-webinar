"""
train_model.py
--------------
Day 2 of the churn-observability demo.

Reads the `customer_features` table that dbt built in DuckDB, trains a simple
logistic-regression churn model, and prints baseline accuracy and ROC AUC.

It then saves two artifacts that the later observability checks rely on:
  - models/churn_model.joblib  : the fitted sklearn pipeline (the model itself)
  - models/reference_data.parquet : a snapshot of the *healthy* feature table,
    used later by Evidently as the reference to measure distribution drift against.

Run it directly:  python train_model.py
Or via Make:      make train

Run this on HEALTHY data (right after `make run`). The reference snapshot it
saves is the "this is what good looks like" baseline; the drift check on Day 3
compares fresh data against it, so it must be captured before any failure is
injected.
"""

import os

import duckdb
import joblib
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, roc_auc_score
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

# Same seed everywhere -> a reproducible split and a stable model between runs.
SEED = 42

MODEL_DIR = "models"
MODEL_PATH = os.path.join(MODEL_DIR, "churn_model.joblib")
REFERENCE_PATH = os.path.join(MODEL_DIR, "reference_data.parquet")

TARGET = "churned"
NUMERIC_FEATURES = [
    "tenure_days",
    "monthly_charges",
    "num_logins_30d",
    "num_support_tickets_30d",
    "avg_session_minutes",
    "support_sentiment",
]
CATEGORICAL_FEATURES = ["plan_type"]
FEATURES = NUMERIC_FEATURES + CATEGORICAL_FEATURES


def load_features() -> pd.DataFrame:
    """Read the customer_features table dbt built."""
    path = os.environ.get("DUCKDB_PATH", "data/churn.duckdb")
    con = duckdb.connect(path, read_only=True)
    df = con.execute("SELECT * FROM customer_features").fetchdf()
    con.close()
    print(f"Loaded {len(df):,} feature rows from {path}")
    return df


def build_pipeline() -> Pipeline:
    """Logistic regression on top of scaled numerics + one-hot plan_type."""
    preprocess = ColumnTransformer(
        transformers=[
            ("num", StandardScaler(), NUMERIC_FEATURES),
            ("cat", OneHotEncoder(handle_unknown="ignore"), CATEGORICAL_FEATURES),
        ]
    )
    return Pipeline(
        steps=[
            ("preprocess", preprocess),
            ("model", LogisticRegression(max_iter=1000, random_state=SEED)),
        ]
    )


def main():
    df = load_features()

    X = df[FEATURES]
    y = df[TARGET]

    # Stratify on the label so train/test keep the same churn rate.
    X_train, X_test, y_train, y_test = train_test_split(
        X, y, test_size=0.25, random_state=SEED, stratify=y
    )

    pipeline = build_pipeline()
    pipeline.fit(X_train, y_train)

    preds = pipeline.predict(X_test)
    proba = pipeline.predict_proba(X_test)[:, 1]
    accuracy = accuracy_score(y_test, preds)
    roc_auc = roc_auc_score(y_test, proba)

    print("\nBaseline churn model")
    print("--------------------")
    print(f"  Train rows : {len(X_train):,}")
    print(f"  Test rows  : {len(X_test):,}")
    print(f"  Churn rate : {y.mean():.1%}")
    print(f"  Accuracy   : {accuracy:.3f}")
    print(f"  ROC AUC    : {roc_auc:.3f}")

    os.makedirs(MODEL_DIR, exist_ok=True)

    joblib.dump(pipeline, MODEL_PATH)
    print(f"\nSaved model            -> {MODEL_PATH}")

    # The reference snapshot is the full healthy feature table. Evidently
    # compares future (possibly broken) data against this to detect drift.
    df.to_parquet(REFERENCE_PATH, index=False)
    print(f"Saved reference snapshot -> {REFERENCE_PATH}  ({len(df):,} rows)")


if __name__ == "__main__":
    main()
