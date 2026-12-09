"""Phase 3: default-risk models for borrowers who first go 60+ days late.

Question: at the month a loan first goes 60+ days late, how likely is it to default within 24 months?

Models (simplest first):
  rule        non-AI points score (credit score, original loan-to-value, prior late payments, depth at entry).
              No fitting; the score -> default-rate lookup is read off the training years. Fixed before any results.
  rule_hpi    the same rule with loan-to-value marked to market using state house prices (added after the
              first results showed original LTV ranks badly; reported alongside, not instead).
  logit       logistic regression: median imputation + missing-value indicators, one-hot categories.
  lgbm_base   LightGBM on loan data only (no economic features) - shows what the economic data add.
  lgbm        LightGBM with economic features (see econ_features.py).

Evaluation is always on later years than training (never random):
  tuning      train on entries 1999-2012, choose settings on 2013-2016
  fixed       refit on 1999-2016, test on 2017-2019, 2020-2022, 2023+
  rolling     for each test era, refit on all entries up to 3 years before it starts (2017-19 <- 1999-2014,
              2020-22 <- 1999-2017, 2023+ <- 1999-2020): the 3-year gap means every training outcome
              (24 months of follow-up) was already known when the test era began. This is the main result.
Only loans with complete 24-month follow-up are used. Metrics are weighted to true loan counts.

Outputs (aggregates only, safe to commit):
  docs/risk_metrics.csv, docs/risk_results.md, figures/risk_models.png

Usage:
    python src/models_risk.py
"""

from __future__ import annotations

import sys
import warnings
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import lightgbm as lgb
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score
from sklearn.pipeline import Pipeline, make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

import econ_data
from cache_parquet import cache_dir
from econ_features import ECON_FEATURES, add_econ_features

REPO = Path(__file__).resolve().parents[1]
LABEL = "default_24"
SEED = 561

NUMERIC = [
    "classic_fico", "orig_ltv", "orig_cltv", "orig_dti", "mi_pct", "orig_upb", "orig_interest_rate",
    "orig_loan_term", "num_units", "num_borrowers", "entry_dq", "loan_age", "current_upb", "current_rate",
    "rate_change", "upb_paid_share", "remaining_months", "deferred_upb", "months_dq30_prior12",
    "max_dq_prior12", "months_observed_prior12",
]
NUMERIC_BASE = list(NUMERIC)
NUMERIC = NUMERIC_BASE + ECON_FEATURES
BOOLEAN = ["disaster_flag", "ever_dq30_before", "modified_before", "deferred_before", "plan_at_m_minus1", "relief_prior"]
CATEGORICAL = ["occupancy_status", "channel", "loan_purpose", "property_type", "first_time_homebuyer",
               "property_state", "harp_indicator", "super_conforming"]
# estimated_ltv is left out on purpose: it is only reported from 2017, so it is missing for every training loan.

SPLITS = {"train": (1999, 2012), "validate": (2013, 2016), "test": (2017, 2100)}
TEST_ERAS = {"2017-2019": (2017, 2019), "2020-2022": (2020, 2022), "2023+": (2023, 2100)}
LABEL_GAP_YEARS = 3  # rolling: train on entries up to (era start - 3)
MODEL_NAMES = {"rule": "Rule (non-AI)", "rule_hpi": "Rule + house prices (non-AI)", "logit": "Logistic regression",
               "lgbm_base": "LightGBM, loan data only", "lgbm": "LightGBM + economic data"}
# MIT Sloan house palette (matches the site): greys for the non-AI rules, blue simple model, red main model
MODEL_COLORS = {"rule": "#BDBDBD", "rule_hpi": "#6F7072", "logit": "#2F6DB5", "lgbm_base": "#E8A3AE", "lgbm": "#A31F34"}
INK, INK2, GRID, AXIS = "#191919", "#666666", "#e7e7e7", "#c2c2c2"


class RiskModelError(RuntimeError):
    """Raised when the cohort is missing, incomplete, or a split is empty.
    """


# ---------------------------------------------------------------- data
def load_cohort(path: Path | None = None) -> pd.DataFrame:
    """Load the cohort and prepare it for modelling.

    Keeps only loans with complete 24-month follow-up, turns boolean
    columns into 0/1 floats (missing = 0), fills missing categories
    with "missing", and adds the economic features.

    Args:
        path (Path | None): Cohort parquet file; None uses
            cohort.parquet in the cache directory.

    Returns:
        pd.DataFrame: One row per loan entry, ready for the models.

    Raises:
        RiskModelError: If the file or required columns are missing,
            or the economic series cannot be loaded.
    """
    path = path or cache_dir() / "cohort.parquet"
    if not path.exists():
        raise RiskModelError(f"{path} not found: run src/build_cohort.py first")
    c = pd.read_parquet(path)
    needed = set(NUMERIC_BASE + BOOLEAN + CATEGORICAL + [LABEL, "followup_complete", "entry_year", "sample_weight",
                                                        "entry_period", "first_payment_date"])
    missing = needed - set(c.columns)
    if missing:
        raise RiskModelError(f"cohort is missing columns {sorted(missing)}: rebuild it with src/build_cohort.py")
    c = c[c["followup_complete"]].copy()
    for col in BOOLEAN:
        c[col] = c[col].fillna(False).astype(float)
    for col in CATEGORICAL:
        c[col] = c[col].astype("string").fillna("missing")
    c[LABEL] = c[LABEL].astype(int)
    try:
        c = add_econ_features(c)
    except econ_data.EconDataError as exc:
        raise RiskModelError(f"{exc} (economic series are needed for the features)") from exc
    return c


def split(c: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Split the cohort by entry year into train, validate and test.

    Args:
        c (pd.DataFrame): Cohort from load_cohort.

    Returns:
        dict[str, pd.DataFrame]: Rows for each split in SPLITS, keyed
            "train", "validate" and "test".

    Raises:
        RiskModelError: If any split is empty or has only one
            outcome class.
    """
    parts = {k: c[c["entry_year"].between(lo, hi)] for k, (lo, hi) in SPLITS.items()}
    for k, d in parts.items():
        if d.empty or d[LABEL].nunique() < 2:
            raise RiskModelError(f"split '{k}' is empty or has only one outcome class ({len(d)} rows)")
    return parts


# ---------------------------------------------------------------- models
def rule_points(d: pd.DataFrame, mark_to_market: bool = False) -> pd.Series:
    """Compute a transparent points score a servicer could apply by hand.

    Points: credit score <620 = 2, 620-679 = 1; LTV (see below) high
    = 2, 80+ = 1; 3+ late months in the prior year = 1; 90+ days late
    at entry = 1. Missing score or LTV scores 1 (middle). Range 0-6.

    Args:
        d (pd.DataFrame): Loans with classic_fico, orig_ltv,
            months_dq30_prior12, entry_dq (and mtm_ltv if
            mark_to_market).
        mark_to_market (bool): Use today's LTV (balance vs house value
            updated by the state price index), falling back to the
            original LTV where no index exists; >100 (underwater)
            scores 2, 80-100 scores 1. Otherwise original LTV: >90
            scores 2, 80-90 scores 1.

    Returns:
        pd.Series: Points per loan (float), aligned to d's index.
    """
    # cast: nullable Int columns give NA-aware booleans that np.select rejects
    fico = d["classic_fico"].astype(float).to_numpy()
    pts = np.select([fico < 620, fico < 680, fico >= 680], [2, 1, 0], default=1)
    if mark_to_market:
        ltv = d["mtm_ltv"].astype(float).fillna(d["orig_ltv"].astype(float)).to_numpy()
        pts += np.select([ltv > 100, ltv > 80, ltv <= 80], [2, 1, 0], default=1)
    else:
        ltv = d["orig_ltv"].astype(float).to_numpy()
        pts += np.select([ltv > 90, ltv > 80, ltv <= 80], [2, 1, 0], default=1)
    pts += (d["months_dq30_prior12"].astype(float).to_numpy() >= 3).astype(int)
    pts += (d["entry_dq"].astype(float).to_numpy() >= 3).astype(int)
    return pd.Series(pts, index=d.index, dtype=float)


class RuleScore:
    """Map the points score to the observed default rate.

    Rates are sample-weighted and learned from the fitting data.
    """

    def __init__(self, mark_to_market: bool = False):
        """Store the LTV choice for the points score.

        Args:
            mark_to_market (bool): Score today's LTV instead of the
                original LTV (see rule_points).

        Returns:
            None.
        """
        self.mark_to_market = mark_to_market

    def fit(self, d: pd.DataFrame):
        """Learn the weighted default rate for each points value.

        Args:
            d (pd.DataFrame): Fitting loans with the rule inputs,
                LABEL and sample_weight.

        Returns:
            RuleScore: Self, with table_ (points -> default rate) and
                overall_ (overall weighted default rate) set.
        """
        s = rule_points(d, self.mark_to_market)
        w = d["sample_weight"]
        self.table_ = (d[LABEL] * w).groupby(s).sum() / w.groupby(s).sum()
        self.overall_ = float((d[LABEL] * w).sum() / w.sum())
        return self

    def predict(self, d: pd.DataFrame) -> np.ndarray:
        """Predict default probability from the fitted points lookup.

        Args:
            d (pd.DataFrame): Loans with the rule inputs.

        Returns:
            np.ndarray: Default rate for each loan's points value; the
                overall rate for points not seen in fitting.
        """
        return rule_points(d, self.mark_to_market).map(self.table_).fillna(self.overall_).to_numpy()


def logit_pipeline(C: float) -> Pipeline:
    """Build an unfitted logistic-regression pipeline.

    Numeric and boolean columns get median imputation with missing
    indicators and scaling; categories are one-hot encoded (levels
    under 50 rows pooled, unseen levels ignored).

    Args:
        C (float): Inverse regularisation strength.

    Returns:
        Pipeline: Preprocessing plus LogisticRegression; pass weights
            to fit as lr__sample_weight.
    """
    pre = ColumnTransformer([
        ("num", make_pipeline(SimpleImputer(strategy="median", add_indicator=True), StandardScaler()), NUMERIC + BOOLEAN),
        ("cat", OneHotEncoder(handle_unknown="ignore", min_frequency=50), CATEGORICAL),
    ])
    return Pipeline([("pre", pre), ("lr", LogisticRegression(C=C, max_iter=3000))])


def lgbm_frame(d: pd.DataFrame, categories: dict | None = None, numeric: list[str] | None = None
               ) -> tuple[pd.DataFrame, dict]:
    """Build the LightGBM feature frame with fixed category levels.

    Args:
        d (pd.DataFrame): Loans with the feature columns.
        categories (dict | None): Levels per categorical column, from
            the training frame; None (or empty) learns them from d.
            Values not in the levels become missing.
        numeric (list[str] | None): Numeric columns to use; None
            uses NUMERIC (loan plus economic features).

    Returns:
        tuple[pd.DataFrame, dict]: The feature frame, and the category
            levels used (to reuse on later frames).
    """
    X =d[(numeric or NUMERIC) + BOOLEAN + CATEGORICAL].copy()
    categories = categories or {c: sorted(X[c].unique()) for c in CATEGORICAL}
    for c in CATEGORICAL:
        X[c] = pd.Categorical(X[c], categories=categories[c])
    return X, categories


def norm_w(d: pd.DataFrame) -> np.ndarray:
    """Scale sample weights to mean 1 for model fitting.

    Args:
        d (pd.DataFrame): Loans with sample_weight.

    Returns:
        np.ndarray: sample_weight divided by its mean.
    """
    w =d["sample_weight"].to_numpy(float)
    return w / w.mean()


# ---------------------------------------------------------------- metrics
def capture_at(y, p, w, top: float) -> float:
    """Compute the share of defaults caught in the riskiest loans.

    Loans are sorted by score; those whose cumulative weight share is
    at most `top` count as caught (the loan crossing the cutoff is
    left out).

    Args:
        y (np.ndarray): 0/1 default outcomes.
        p (np.ndarray): Risk scores; higher = riskier.
        w (np.ndarray): Sample weights.
        top (float): Fraction of weighted loans to flag, 0-1.

    Returns:
        float: Weighted share of all defaults among flagged loans.
    """
    order = np.argsort(-p, kind="stable")
    y, w = y[order], w[order]
    cum = np.cumsum(w) / w.sum()
    inside = cum <= top
    return float((y[inside] * w[inside]).sum() / (y * w).sum())


def metrics(y, p, w) -> dict:
    """Compute weighted evaluation metrics for one set of scores.

    Args:
        y (np.ndarray): 0/1 default outcomes.
        p (np.ndarray): Predicted default probabilities.
        w (np.ndarray): Sample weights.

    Returns:
        dict: loans (unweighted count), default_rate, mean_pred,
            roc_auc, pr_auc, brier, capture_top10 and capture_top20.
    """
    return {
        "loans": len(y), "default_rate": float(np.average(y, weights=w)), "mean_pred": float(np.average(p, weights=w)),
        "roc_auc": roc_auc_score(y, p, sample_weight=w), "pr_auc": average_precision_score(y, p, sample_weight=w),
        "brier": brier_score_loss(y, p, sample_weight=w),
        "capture_top10": capture_at(y, p, w, 0.10), "capture_top20": capture_at(y, p, w, 0.20),
    }


# ---------------------------------------------------------------- fitting
def tune(parts):
    """Choose model settings by weighted ROC-AUC on the validate split.

    Tries logistic C in {0.01, 0.1, 1} and a LightGBM grid of leaves
    and minimum child sizes, with early stopping on validate.

    Args:
        parts (dict[str, pd.DataFrame]): Splits from split(); uses
            "train" and "validate".

    Returns:
        tuple[float, dict, pd.DataFrame]: Best logistic C; best
            LightGBM parameters (n_estimators set to the early-stopped
            tree count, at least 50); log of every setting tried with
            its validation ROC-AUC.
    """
    tr, va = parts["train"], parts["validate"]
    yv, wv = va[LABEL].to_numpy(), va["sample_weight"].to_numpy()
    log = []

    best_C, best_auc = None, -1
    for C in [0.01, 0.1, 1.0]:
        m = logit_pipeline(C).fit(tr, tr[LABEL], lr__sample_weight=norm_w(tr))
        auc = roc_auc_score(yv, m.predict_proba(va)[:, 1], sample_weight=wv)
        log.append({"model": "logit", "setting": f"C={C}", "val_roc_auc": auc})
        if auc > best_auc:
            best_C, best_auc = C, auc

    Xtr, cats = lgbm_frame(tr)
    Xva, _ = lgbm_frame(va, cats)
    best_lgb, best_auc = None, -1
    for leaves in [15, 31, 63]:
        for min_child in [50, 200]:
            params = dict(n_estimators=2000, learning_rate=0.03, num_leaves=leaves, min_child_samples=min_child,
                          subsample=0.8, subsample_freq=1, colsample_bytree=0.8, reg_lambda=1.0,
                          random_state=SEED, verbose=-1)
            m = lgb.LGBMClassifier(**params).fit(
                Xtr, tr[LABEL], sample_weight=norm_w(tr), eval_set=[(Xva, va[LABEL])], eval_sample_weight=[norm_w(va)],
                eval_metric="auc", callbacks=[lgb.early_stopping(100, verbose=False)])
            auc = roc_auc_score(yv, m.predict_proba(Xva)[:, 1], sample_weight=wv)
            log.append({"model": "lgbm", "setting": f"leaves={leaves}, min_child={min_child}, trees={m.best_iteration_}",
                        "val_roc_auc": auc})
            if auc > best_auc:
                best_auc = auc
                best_lgb = {**params, "n_estimators": max(m.best_iteration_, 50)}
    return best_C, best_lgb, pd.DataFrame(log)


def fit_final(fit_df, best_C, best_lgb):
    """Fit all five models on one training frame.

    Args:
        fit_df (pd.DataFrame): Training loans.
        best_C (float): Logistic regression C from tune.
        best_lgb (dict): LightGBM parameters from tune.

    Returns:
        tuple[dict, dict]: Fitted models keyed by MODEL_NAMES keys;
            category levels for lgbm_frame.
    """
    w =norm_w(fit_df)
    models = {"rule": RuleScore().fit(fit_df), "rule_hpi": RuleScore(mark_to_market=True).fit(fit_df),
              "logit": logit_pipeline(best_C).fit(fit_df, fit_df[LABEL], lr__sample_weight=w)}
    X, cats = lgbm_frame(fit_df)
    Xb, _ = lgbm_frame(fit_df, cats, NUMERIC_BASE)
    models["lgbm_base"] = lgb.LGBMClassifier(**best_lgb).fit(Xb, fit_df[LABEL], sample_weight=w)
    models["lgbm"] = lgb.LGBMClassifier(**best_lgb).fit(X, fit_df[LABEL], sample_weight=w)
    return models, cats


def predict(models, cats, d) -> dict[str, np.ndarray]:
    """Score loans with every fitted model.

    Args:
        models (dict): Fitted models from fit_final.
        cats (dict): Category levels from fit_final.
        d (pd.DataFrame): Loans to score.

    Returns:
        dict[str, np.ndarray]: Predicted default probability per loan,
            keyed by model name.
    """
    return {"rule": models["rule"].predict(d), "rule_hpi": models["rule_hpi"].predict(d),
            "logit": models["logit"].predict_proba(d)[:, 1],
            "lgbm_base": models["lgbm_base"].predict_proba(lgbm_frame(d, cats, NUMERIC_BASE)[0])[:, 1],
            "lgbm": models["lgbm"].predict_proba(lgbm_frame(d, cats)[0])[:, 1]}


def evaluate(test, preds, design) -> list[dict]:
    """Compute metrics for each model on all test loans and per era.

    Segments with under 500 loans or one outcome class are skipped
    (and a note is printed).

    Args:
        test (pd.DataFrame): Test loans, row-aligned with preds.
        preds (dict[str, np.ndarray]): Scores per model.
        design (str): Label for the rows, e.g. "fixed" or "rolling".

    Returns:
        list[dict]: One metrics row per segment and model, with
            design, segment and model columns.
    """
    rows = []
    segments = {"All test (2017+)": np.ones(len(test), bool)} | {
        e: test["entry_year"].between(lo, hi).to_numpy() for e, (lo, hi) in TEST_ERAS.items()}
    for seg, mask in segments.items():
        if mask.sum() < 500 or test.loc[mask, LABEL].nunique() < 2:
            print(f"[skip segment {seg}: {mask.sum()} loans]")
            continue
        y, w = test.loc[mask, LABEL].to_numpy(), test.loc[mask, "sample_weight"].to_numpy()
        for m, p in preds.items():
            rows.append({"design": design, "segment": seg, "model": m, **metrics(y, p[mask], w)})
    return rows


def rolling(c, best_C, best_lgb):
    """Refit and score each test era on entries well before it.

    Each era's models train on entries up to LABEL_GAP_YEARS before
    the era starts, so all training outcomes were known by then.
    Empty eras are skipped.

    Args:
        c (pd.DataFrame): Full cohort.
        best_C (float): Logistic regression C from tune.
        best_lgb (dict): LightGBM parameters from tune.

    Returns:
        tuple[pd.DataFrame, dict[str, np.ndarray], tuple | None]:
            Test loans of all eras stacked; predictions per model in
            the same row order; (models, cats, test) of the last era
            fitted, or None if no era had loans.
    """
    frames, preds, last = [], {m: [] for m in MODEL_NAMES}, None
    for era, (lo, hi) in TEST_ERAS.items():
        fit_df = c[c["entry_year"] <= lo - LABEL_GAP_YEARS]
        test = c[c["entry_year"].between(lo, hi)]
        if test.empty:
            continue
        models, cats = fit_final(fit_df, best_C, best_lgb)
        print(f"rolling {era}: trained on {len(fit_df):,} entries up to {lo - LABEL_GAP_YEARS}, tested on {len(test):,}")
        for m, p in predict(models, cats, test).items():
            preds[m].append(p)
        frames.append(test)
        last = (models, cats, test)
    return pd.concat(frames), {m: np.concatenate(v) for m, v in preds.items()}, last


def importance(model, X: pd.DataFrame, n: int = 12) -> pd.Series:
    """Rank features by mean absolute SHAP contribution.

    Uses LightGBM's built-in TreeSHAP on a random sample of up to
    20,000 rows; contributions are on the log-odds scale.

    Args:
        model (lgb.LGBMClassifier): Fitted LightGBM model.
        X (pd.DataFrame): Feature frame from lgbm_frame.
        n (int): Number of top features to keep.

    Returns:
        pd.Series: Mean |contribution| for the top n features,
            largest first.
    """
    sample = X.sample(min(len(X), 20000), random_state=SEED)
    contrib = model.predict_proba(sample, pred_contrib=True)[:, :-1]
    return pd.Series(np.abs(contrib).mean(axis=0), index=X.columns).sort_values(ascending=False).head(n)


# ---------------------------------------------------------------- figure
PRETTY = {
    "classic_fico": "Credit score at origination", "orig_ltv": "Loan-to-value at origination",
    "orig_cltv": "Combined LTV at origination", "orig_dti": "Debt-to-income at origination",
    "current_rate": "Interest rate at entry", "rate_change": "Rate change since origination",
    "loan_age": "Loan age at entry", "upb_paid_share": "Share of balance paid down",
    "months_dq30_prior12": "Months late in prior year", "max_dq_prior12": "Worst status in prior year",
    "months_observed_prior12": "Months observed before entry", "entry_dq": "How late at entry",
    "property_state": "State", "current_upb": "Balance at entry", "orig_upb": "Original balance",
    "orig_interest_rate": "Original interest rate", "remaining_months": "Months left on loan",
    "mi_pct": "Mortgage insurance %", "channel": "Origination channel", "loan_purpose": "Loan purpose",
    "occupancy_status": "Occupancy", "num_borrowers": "Number of borrowers", "ever_dq30_before": "Ever late before",
    "relief_prior": "Relief before entry", "modified_before": "Modified before", "harp_indicator": "HARP refinance",
    "first_time_homebuyer": "First-time buyer", "property_type": "Property type", "deferred_upb": "Deferred balance",
    "orig_loan_term": "Loan term", "plan_at_m_minus1": "In plan month before", "disaster_flag": "Disaster flag",
    "num_units": "Number of units", "deferred_before": "Deferral before", "super_conforming": "Super-conforming",
    "hpi_change_since_orig": "State house prices since origination", "mtm_ltv": "Loan-to-value today (house prices)",
    "hpi_change_12m": "State house prices, last 12 months", "unemp_rate": "State unemployment rate",
    "unemp_change_12m": "State unemployment change, 12 months", "rate_incentive": "Loan rate minus market rate",
}


def style(ax, title, sub):
    """Apply the house chart style with a title and subtitle.

    Args:
        ax (matplotlib.axes.Axes): Axes to style.
        title (str): Panel title.
        sub (str): Subtitle shown under the title.

    Returns:
        None. Modifies ax in place.
    """
    ax.set_title(title, loc="left", fontsize=10.5, fontweight="semibold", color=INK, pad=16)
    ax.text(0, 1.015, sub, transform=ax.transAxes, fontsize=8.5, color=INK2, va="bottom")
    ax.grid(axis="y", color=GRID, lw=0.8)
    ax.set_axisbelow(True)
    for s in ("top", "right", "left"):
        ax.spines[s].set_visible(False)
    ax.spines["bottom"].set_color(AXIS)
    ax.tick_params(length=0, colors=INK2)


def grouped_bars(ax, tab, col, fmt):
    """Draw labelled bars per era, one bar per model.

    Args:
        ax (matplotlib.axes.Axes): Axes to draw on.
        tab (pd.DataFrame): Metrics with segment and model columns;
            needs a row for every segment and model.
        col (str): Metric column to plot.
        fmt (Callable[[float], str]): Formats each bar's label.

    Returns:
        None. Draws on ax.
    """
    eras = list(tab["segment"].unique())
    x = np.arange(len(eras))
    n = len(MODEL_NAMES)
    width = 0.84 / n
    for i, m in enumerate(MODEL_NAMES):
        vals = [tab.loc[(tab["segment"] == e) & (tab["model"] == m), col].iloc[0] for e in eras]
        bars = ax.bar(x + (i - (n - 1) / 2) * width, vals, width=width - 0.02, color=MODEL_COLORS[m], label=MODEL_NAMES[m])
        for b, v in zip(bars, vals):
            ax.text(b.get_x() + b.get_width() / 2, v + 0.004, fmt(v), ha="center", va="bottom", fontsize=6.5, color=INK2)
    ax.set_xticks(x, eras)


def make_figure(tab, calib, imp, out):
    """Draw the four-panel risk model figure.

    Panels: ROC-AUC by era, defaults caught in the riskiest 20%,
    calibration of the main model, and its feature importance.

    Args:
        tab (pd.DataFrame): Rolling-design metrics per era and model.
        calib (pd.DataFrame): Calibration table from
            calibration_table.
        imp (pd.Series): Feature importance from importance.
        out (Path): Output image path.

    Returns:
        None. Writes the PNG to out.
    """
    plt.rcParams.update({"font.family": "Segoe UI", "font.size": 9, "text.color": INK})
    fig, axes = plt.subplots(2, 2, figsize=(12, 9.5), gridspec_kw={"hspace": 0.6, "wspace": 0.32})

    ax = axes[0, 0]
    grouped_bars(ax, tab, "roc_auc", lambda v: f"{v:.2f}")
    ax.set_ylim(0.4, 0.85)
    ax.axhline(0.5, color=AXIS, lw=1, ls="--")
    style(ax, "1. Ranking accuracy on later years (ROC-AUC)", "0.5 = coin flip (dashed), 1.0 = perfect")
    ax.legend(frameon=False, fontsize=8, ncol=3, loc="upper left", bbox_to_anchor=(0, -0.08))

    ax = axes[0, 1]
    grouped_bars(ax, tab.assign(capture_top20=100 * tab["capture_top20"]), "capture_top20", lambda v: f"{v:.0f}%")
    ax.set_ylim(0, 100)
    style(ax, "2. Defaults caught by contacting the riskiest 20%", "% of all eventual defaults in the top-scored fifth of borrowers")

    ax = axes[1, 0]
    era_colors = {"2017-2019": "#2F6DB5", "2020-2022": "#A31F34", "2023+": "#8A8B8C"}
    lim = max(calib["pred"].max(), calib["obs"].max()) * 100 * 1.08
    ax.plot([0, lim], [0, lim], color=AXIS, lw=1, ls="--")
    for e, d in calib.groupby("segment", sort=False):
        ax.plot(100 * d["pred"], 100 * d["obs"], marker="o", ms=6, lw=2, color=era_colors.get(e, INK2), label=e)
    ax.set_xlim(0, lim)
    ax.set_ylim(0, lim)
    ax.set_xlabel("Predicted default rate (%), LightGBM + economic data, by tenth of risk", color=INK2)
    ax.set_ylabel("Observed default rate (%)", color=INK2)
    style(ax, "3. Calibration: do predicted rates match reality?", "Points on the dashed line = well calibrated")
    ax.legend(frameon=False, fontsize=8, loc="upper left")

    ax = axes[1, 1]
    names = [PRETTY.get(f, f) for f in imp.index][::-1]
    ax.barh(names, imp.values[::-1], color="#A31F34", height=0.6)
    style(ax, "4. What drives the LightGBM score", "Mean absolute contribution to the log-odds of default (2023+ model)")
    ax.grid(axis="x", color=GRID, lw=0.8)
    ax.grid(axis="y", visible=False)

    fig.suptitle("Predicting default among borrowers who just went 60+ days late", x=0.07, ha="left",
                 fontsize=13, fontweight="semibold", y=0.995)
    fig.text(0.07, 0.957, "Each era is scored by models trained only on loans that entered distress at least 3 years "
             "earlier. Weighted to true loan counts.",
             fontsize=8.5, color=INK2)
    fig.savefig(out, dpi=150, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def calibration_table(test, p, n_bins=10):
    """Compare predicted and observed default rates by risk bin.

    Within each test era (skipped if under 1,000 loans), loans are cut
    into equal-count bins of predicted risk.

    Args:
        test (pd.DataFrame): Test loans, row-aligned with p.
        p (np.ndarray): Predicted default probabilities.
        n_bins (int): Number of risk bins per era.

    Returns:
        pd.DataFrame: Weighted mean predicted (pred) and observed
            (obs) default rate per bin, with a segment (era) column.
    """
    rows = []
    for e, (lo, hi) in TEST_ERAS.items():
        d = test["entry_year"].between(lo, hi).to_numpy()
        if d.sum() < 1000:
            continue
        sub = pd.DataFrame({"p": p[d], "y": test.loc[d, LABEL].to_numpy(), "w": test.loc[d, "sample_weight"].to_numpy()})
        sub["bin"] = pd.qcut(sub["p"].rank(method="first"), n_bins, labels=False)
        g = sub.groupby("bin").apply(lambda b: pd.Series({"pred": np.average(b["p"], weights=b["w"]),
                                                          "obs": np.average(b["y"], weights=b["w"])}), include_groups=False)
        rows.append(g.assign(segment=e))
    return pd.concat(rows)


# ---------------------------------------------------------------- main
def main() -> int:
    """Tune, fit and evaluate the risk models and write the outputs.

    Args:
        None.

    Returns:
        int: Exit code: 0 on success, 1 if the cohort cannot be
            loaded or split. Writes docs/risk_metrics.csv,
            docs/risk_results.md and figures/risk_models.png.
    """
    warnings.filterwarnings("ignore", category=UserWarning)
    warnings.filterwarnings("ignore", message=".*eval_set.*")
    try:
        c = load_cohort()
        parts = split(c)
    except RiskModelError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    for k, d in parts.items():
        print(f"{k}: {len(d):,} loans, default rate {np.average(d[LABEL], weights=d['sample_weight']):.1%}")

    best_C, best_lgb, tune_log = tune(parts)
    print(tune_log.to_string(index=False))

    fit_df = pd.concat([parts["train"], parts["validate"]])
    models, cats = fit_final(fit_df, best_C, best_lgb)
    rows = evaluate(parts["test"], predict(models, cats, parts["test"]), "fixed")

    roll_test, roll_preds, (last_models, last_cats, last_test) = rolling(c, best_C, best_lgb)
    rows += evaluate(roll_test, roll_preds, "rolling")
    tab = pd.DataFrame(rows)
    tab.round(4).to_csv(REPO / "docs" / "risk_metrics.csv", index=False)

    calib = calibration_table(roll_test, roll_preds["lgbm"])
    imp = importance(last_models["lgbm"], lgbm_frame(last_test, last_cats)[0])
    era_tab = tab[(tab["design"] == "rolling") & (tab["segment"] != "All test (2017+)")]
    make_figure(era_tab, calib, imp, REPO / "figures" / "risk_models.png")

    # ---- markdown report ----
    show = pd.concat([tab[tab["design"] == "rolling"], tab[tab["design"] == "fixed"]])
    show = show.assign(model=show["model"].map(MODEL_NAMES))
    for col in ["default_rate", "mean_pred", "capture_top10", "capture_top20"]:
        show[col] = (100 * show[col]).round(1)
    show = show.round({"roc_auc": 3, "pr_auc": 3, "brier": 4})
    rule_tab = pd.DataFrame({"rule": models["rule"].table_, "rule + house prices": models["rule_hpi"].table_})
    rule_tab.index.name = "rule points"
    lines = [
        "# Risk model results (generated by `src/models_risk.py`)", "",
        "Tuning: train on entries 1999-2012, choose settings on 2013-2016. **Rolling** design (main result): each test "
        "era is scored by models refit on entries up to 3 years before it starts. **Fixed** design: refit once on "
        "1999-2016, test on 2017 onward. Loans with complete 24-month follow-up only. All metrics weighted to true loan counts.", "",
        "| split | loans | weighted default rate |", "|---|---|---|",
        *[f"| {k} ({SPLITS[k][0]}-{min(SPLITS[k][1], 2026)}) | {len(d):,} | {np.average(d[LABEL], weights=d['sample_weight']):.1%} |"
          for k, d in parts.items()], "",
        "## Test metrics", "",
        "`default_rate`, `mean_pred` and `capture_*` are percentages. `capture_top20` = share of all defaults found "
        "among the 20% of borrowers with the highest score.", "",
        show.to_markdown(index=False), "",
        "## Tuning (validation ROC-AUC)", "", tune_log.round(4).to_markdown(index=False), "",
        f"Chosen: logistic regression C = {best_C}; LightGBM {best_lgb['num_leaves']} leaves, "
        f"min child {best_lgb['min_child_samples']}, {best_lgb['n_estimators']} trees.", "",
        "## Rule-based score lookup (fixed design, fitted on 1999-2016)", "",
        "Points: credit score <620 = 2, 620-679 = 1; original LTV >90 = 2, 80-90 = 1; 3+ late months in prior year = 1; "
        "90+ days late at entry = 1. Missing score or LTV = 1. The house-price version replaces original LTV with "
        "today's LTV: >100 (underwater) = 2, 80-100 = 1.", "", rule_tab.round(3).to_markdown(), "",
        "## LightGBM + economic data: feature importance (mean |SHAP|, 2023+ model on 2023+ loans)", "",
        imp.rename("mean |contribution|").round(4).to_frame().rename(index=PRETTY).to_markdown(), "",
    ]
    (REPO / "docs" / "risk_results.md").write_text("\n".join(lines), encoding="utf-8")
    print(show.to_string(index=False))
    print("wrote docs/risk_metrics.csv, docs/risk_results.md, figures/risk_models.png")
    return 0


if __name__ == "__main__":
    sys.exit(main())
