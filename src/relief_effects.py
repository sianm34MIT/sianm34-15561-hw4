"""Phase 4: does relief reduce default, for whom, and would targeting it help?

Sample (same as relief_summary.py): loans that first went 60+ days late in 2014-2019, no earlier relief,
still active and not in default at month 3 (landmark), complete follow-up. Treatment = relief starting in
months 0-3. Outcomes over months 4-24: default, back on track (6 current months in a row), paid off early.
Features: only information known at entry (loan, payment history, economic context).

Steps
  1. Propensity: who gets relief? Logistic regression and LightGBM, 5-fold cross-fitted. Overlap check.
  2. Average effect: naive difference, regression adjustment, inverse-propensity weighting (IPW) and the
     doubly robust AIPW estimator (cross-fitted outcome and propensity models), for the treated (ATT) and
     for everyone (ATE). Standard errors from the AIPW influence function.
  3. Balance: standardized mean differences before and after IPW weighting.
  4. Heterogeneity: T-learner, X-learner and causal forest (econml), all predicted out of fold, checked
     against doubly robust scores by quintile of predicted benefit.
  5. Policy value: default rate if relief went to a given share of customers chosen at random, by risk
     score, or by predicted benefit (doubly robust policy evaluation).
  6. By relief type: forbearance, repayment plan, trial plan, each vs no relief (DR ATT).

All results are associations under "no unmeasured confounding given the features": servicers chose who got
relief, so differences not captured by the features would bias them. See Phase 5 checks.

Outputs (aggregates only): docs/relief_effects.md, docs/relief_effects.csv, figures/relief_effects.png

Usage:
    python src/relief_effects.py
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
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import StratifiedKFold

import models_risk as R
import relief_summary as S

REPO = Path(__file__).resolve().parents[1]
SEED = 561
FOLDS = 5
CLIP = (0.01, 0.99)
OUTCOMES = {"default_4_24": "Default", "cure6_4_24": "Back on track", "prepaid_24": "Paid off early"}
FEATURES_NUM = R.NUMERIC + [b for b in R.BOOLEAN if b not in ("relief_prior", "plan_at_m_minus1")]
FEATURES_CAT = R.CATEGORICAL
INK, INK2, GRID, AXIS = "#191919", "#666666", "#e7e7e7", "#c2c2c2"
BLUE, RED, GREY, LIGHT = "#2F6DB5", "#A31F34", "#8A8B8C", "#BDBDBD"


# ---------------------------------------------------------------- data
def load_sample() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Load the cohort and build the relief-analysis sample.

    The sample excludes 2017 hurricane cases and gains columns T
    (1 = relief starting in months 0-3), group (relief type: "F",
    "R", "T", "other" or "none") and float outcome columns.

    Args:
        None.

    Returns:
        tuple[pd.DataFrame, pd.DataFrame]: (sample, cohort):
            sample: landmark relief sample with a fresh 0..n-1 index.
            cohort: the full cohort as loaded.

    Raises:
        models_risk.RiskModelError: If the cohort file is missing or
            lacks needed columns such as treat_plan_type.
    """
    c = R.load_cohort()
    if "treat_plan_type" not in c.columns:
        raise R.RiskModelError("cohort has no treat_plan_type: rebuild it with src/build_cohort.py")
    s = S.relief_sample(c)
    s["T"] = s["treated"].astype(int)
    s["group"] = S.relief_group(s)
    for col in OUTCOMES:
        s[col] = s[col].astype(float)
    return s.reset_index(drop=True), c


def design(d: pd.DataFrame, medians: pd.Series | None = None) -> tuple[pd.DataFrame, pd.Series]:
    """Build the numeric feature matrix used by all learners.

    Numeric features are median-imputed; any with more than 2% missing
    in d also get a 0/1 "<name>_missing" flag. Categorical features
    become integer category codes (trees split on them; -1 = missing).

    Args:
        d (pd.DataFrame): Loans with FEATURES_NUM and FEATURES_CAT.
        medians (pd.Series | None): Imputation values per numeric
            feature; None computes them from d.

    Returns:
        tuple[pd.DataFrame, pd.Series]: (X, medians):
            X: float matrix, one row per row of d.
            medians: the imputation values used.
    """
    X = d[FEATURES_NUM].astype(float).copy()
    medians = X.median() if medians is None else medians
    for col in X.columns:
        if X[col].isna().mean() > 0.02:
            X[f"{col}_missing"] = X[col].isna().astype(float)
    X[FEATURES_NUM] = X[FEATURES_NUM].fillna(medians)
    for col in FEATURES_CAT:
        X[col] = d[col].astype("category").cat.codes.astype(float)
    return X, medians


def wmean(x, w) -> float:
    """Compute a weighted mean.

    Args:
        x (np.ndarray): Values.
        w (np.ndarray): Weights, same length as x.

    Returns:
        float: sum(w * x) / sum(w).
    """
    return float(np.sum(w * x) / np.sum(w))


def wse(psi, w) -> float:
    """Compute a standard error from influence-function values.

    Uses sqrt(sum(w^2 psi^2)) / sum(w), the standard error of a
    weighted mean whose centred influence values are psi.

    Args:
        psi (np.ndarray): Influence-function values, already centred.
        w (np.ndarray): Sample weights, same length as psi.

    Returns:
        float: The standard error, in the units of psi.
    """
    return float(np.sqrt(np.sum((w ** 2) * (psi ** 2))) / np.sum(w))


def clf(**kw) -> lgb.LGBMClassifier:
    """Create a LightGBM classifier with the project defaults.

    Args:
        **kw (Any): Parameters that override the defaults.

    Returns:
        lgb.LGBMClassifier: An unfitted classifier.
    """
    params = dict(n_estimators=250, learning_rate=0.03, num_leaves=15, min_child_samples=60, subsample=0.8,
                  subsample_freq=1, colsample_bytree=0.8, reg_lambda=1.0, random_state=SEED, verbose=-1)
    return lgb.LGBMClassifier(**(params | kw))


def reg(**kw) -> lgb.LGBMRegressor:
    """Create a LightGBM regressor with the project defaults.

    Args:
        **kw (Any): Parameters that override the defaults.

    Returns:
        lgb.LGBMRegressor: An unfitted regressor.
    """
    params = dict(n_estimators=250, learning_rate=0.03, num_leaves=15, min_child_samples=60, subsample=0.8,
                  subsample_freq=1, colsample_bytree=0.8, reg_lambda=1.0, random_state=SEED, verbose=-1)
    return lgb.LGBMRegressor(**(params | kw))


# ---------------------------------------------------------------- nuisance models (cross-fitted)
def crossfit(s: pd.DataFrame, X: pd.DataFrame):
    """Fit cross-fitted propensity and outcome models.

    In each of FOLDS stratified folds, models are fitted on the other
    folds with normalized sample weights and predict the held-out
    fold. Propensity e = P(T=1 | X) comes from logistic regression (on
    the raw columns of s) and LightGBM (on X). Outcome models mu0 and
    mu1 = P(Y=1 | X) are LightGBM classifiers fitted on control and
    treated loans separately, for each outcome in OUTCOMES.

    Args:
        s (pd.DataFrame): Sample with T, sample_weight, the outcome
            columns and the risk-model feature columns.
        X (pd.DataFrame): Feature matrix from design(s), row-aligned
            with s.

    Returns:
        tuple: (folds, e_log, e_gbm, mu):
            folds (list[tuple[np.ndarray, np.ndarray]]): (train,
                test) positional indices per fold.
            e_log (np.ndarray): Out-of-fold logistic propensities.
            e_gbm (np.ndarray): Out-of-fold LightGBM propensities.
            mu (dict[str, tuple[np.ndarray, np.ndarray]]): outcome
                -> (mu0, mu1), out-of-fold outcome probabilities
                without and with relief.
    """
    T = s["T"].to_numpy()
    w = R.norm_w(s)
    folds = list(StratifiedKFold(FOLDS, shuffle=True, random_state=SEED).split(X, T))
    e_log, e_gbm = np.zeros(len(s)), np.zeros(len(s))
    mu = {y: (np.zeros(len(s)), np.zeros(len(s))) for y in OUTCOMES}
    for tr, te in folds:
        lg = R.logit_pipeline(0.1).fit(s.iloc[tr], T[tr], lr__sample_weight=w[tr])
        e_log[te] = lg.predict_proba(s.iloc[te])[:, 1]
        e_gbm[te] = clf().fit(X.iloc[tr], T[tr], sample_weight=w[tr]).predict_proba(X.iloc[te])[:, 1]
        for y in OUTCOMES:
            Y = s[y].to_numpy()
            for arm in (0, 1):
                idx = tr[T[tr] == arm]
                m = clf().fit(X.iloc[idx], Y[idx], sample_weight=w[idx])
                mu[y][arm][te] = m.predict_proba(X.iloc[te])[:, 1]
    return folds, e_log, e_gbm, mu


# ---------------------------------------------------------------- estimators
def estimates(Y, T, e, mu0, mu1, w) -> list[dict]:
    """Estimate the effect of relief by several methods.

    Propensities are clipped to CLIP. For the ATT: naive weighted
    difference, regression adjustment (mean of Y - mu0 among
    treated), IPW (controls weighted by odds = e / (1 - e)) and doubly
    robust AIPW, sum(w (T (Y - mu0) - (1 - T) odds (Y - mu0))) /
    sum(w T). For the ATE: AIPW, the weighted mean of g1 - g0 (see
    aipw_scores). Only AIPW rows get standard errors, from the
    influence function via wse.

    Args:
        Y (np.ndarray): Binary outcome (0/1 floats).
        T (np.ndarray): Treatment indicator (1 = relief).
        e (np.ndarray): Propensity scores, 0-1.
        mu0 (np.ndarray): Predicted P(Y=1) without relief.
        mu1 (np.ndarray): Predicted P(Y=1) with relief.
        w (np.ndarray): Sample weights.

    Returns:
        list[dict]: One dict per estimator with keys estimand ("ATT"
            or "ATE"), method, est, se, lo, hi. Effects are
            differences in proportions (0-1); lo and hi bound a 95%
            interval; se, lo and hi are NaN where no SE is computed.
    """
    e = np.clip(e, *CLIP)
    rows = []
    t, c = T == 1, T == 0
    naive = wmean(Y[t], w[t]) - wmean(Y[c], w[c])
    rows.append({"estimand": "ATT", "method": "Naive difference", "est": naive, "se": np.nan})

    ra = wmean(Y[t] - mu0[t], w[t])
    rows.append({"estimand": "ATT", "method": "Regression adjustment", "est": ra, "se": np.nan})

    odds = e / (1 - e)
    ipw = wmean(Y[t], w[t]) - wmean(Y[c], (w * odds)[c])
    rows.append({"estimand": "ATT", "method": "Inverse-propensity weighting", "est": ipw, "se": np.nan})

    # doubly robust ATT (Moodie et al. / Chernozhukov et al. form)
    p = np.sum(w * T) / np.sum(w)
    num = T * (Y - mu0) - (1 - T) * odds * (Y - mu0)
    att = np.sum(w * num) / np.sum(w * T)
    psi = (num - T * att) / p
    rows.append({"estimand": "ATT", "method": "Doubly robust (AIPW)", "est": att, "se": wse(psi, w)})

    g1 = mu1 + T * (Y - mu1) / e
    g0 = mu0 + (1 - T) * (Y - mu0) / (1 - e)
    gamma = g1 - g0
    ate = wmean(gamma, w)
    rows.append({"estimand": "ATE", "method": "Doubly robust (AIPW)", "est": ate, "se": wse(gamma - ate, w)})
    for r in rows:
        r["lo"] = r["est"] - 1.96 * r["se"] if np.isfinite(r["se"]) else np.nan
        r["hi"] = r["est"] + 1.96 * r["se"] if np.isfinite(r["se"]) else np.nan
    return rows


def aipw_scores(Y, T, e, mu0, mu1):
    """Compute doubly robust (AIPW) potential-outcome scores per loan.

    g1 = mu1 + T (Y - mu1) / e and g0 = mu0 + (1 - T) (Y - mu0) /
    (1 - e), with e clipped to CLIP. Their weighted means estimate the
    outcome rate with and without relief; g1 - g0 is a per-loan
    effect score.

    Args:
        Y (np.ndarray): Binary outcome (0/1 floats).
        T (np.ndarray): Treatment indicator (1 = relief).
        e (np.ndarray): Propensity scores, 0-1.
        mu0 (np.ndarray): Predicted P(Y=1) without relief.
        mu1 (np.ndarray): Predicted P(Y=1) with relief.

    Returns:
        tuple[np.ndarray, np.ndarray]: (g0, g1), scores without and
            with relief.
    """
    e = np.clip(e, *CLIP)
    g1 = mu1 + T * (Y - mu1) / e
    g0 = mu0 + (1 - T) * (Y - mu0) / (1 - e)
    return g0, g1


def smd_table(s: pd.DataFrame, e: np.ndarray, cols: list[str]) -> pd.DataFrame:
    """Compute standardized mean differences, treated vs control.

    Means use sample_weight; "after" reweights controls by
    e / (1 - e) (ATT weights, e clipped to CLIP). The denominator is
    the unweighted pooled SD, sqrt((var_t + var_c) / 2). Non-finite
    values of each feature are skipped.

    Args:
        s (pd.DataFrame): Sample with T, sample_weight and cols.
        e (np.ndarray): Propensity scores, row-aligned with s.
        cols (list[str]): Features to compare.

    Returns:
        pd.DataFrame: Columns feature, smd_before, smd_after; one row
            per feature (NaN if the pooled SD is 0).
    """
    T = s["T"].to_numpy() == 1
    w = s["sample_weight"].to_numpy(float)
    e = np.clip(e, *CLIP)
    wc = w * e / (1 - e)
    rows = []
    for col in cols:
        x = s[col].astype(float).to_numpy()
        ok = np.isfinite(x)
        mt, mc = wmean(x[T & ok], w[T & ok]), wmean(x[~T & ok], w[~T & ok])
        mcw = wmean(x[~T & ok], wc[~T & ok])
        sd = np.sqrt((np.nanvar(x[T & ok]) + np.nanvar(x[~T & ok])) / 2) or np.nan
        rows.append({"feature": col, "smd_before": (mt - mc) / sd, "smd_after": (mt - mcw) / sd})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- heterogeneity
def cate_out_of_fold(s, X, folds, y: str) -> dict[str, np.ndarray]:
    """Predict the effect of relief on each loan, out of fold.

    Fits a T-learner, an X-learner and a causal forest (econml) on the
    training part of each fold and predicts the held-out part. Only
    the causal forest uses sample weights.

    Args:
        s (pd.DataFrame): Sample with T, sample_weight and column y.
        X (pd.DataFrame): Feature matrix, row-aligned with s.
        folds (list[tuple[np.ndarray, np.ndarray]]): (train, test)
            positional indices, e.g. from crossfit.
        y (str): Outcome column name.

    Returns:
        dict[str, np.ndarray]: Learner name ("T-learner", "X-learner",
            "Causal forest") -> predicted effect per loan (change in
            outcome probability, 0-1 scale; negative = relief lowers
            it).
    """
    from econml.dml import CausalForestDML
    from econml.metalearners import TLearner, XLearner

    Y, T = s[y].to_numpy(), s["T"].to_numpy()
    w = R.norm_w(s)
    out = {k: np.zeros(len(s)) for k in ("T-learner", "X-learner", "Causal forest")}
    for tr, te in folds:
        Xtr, Xte = X.iloc[tr].to_numpy(), X.iloc[te].to_numpy()
        tl = TLearner(models=reg()).fit(Y[tr], T[tr], X=Xtr)
        out["T-learner"][te] = tl.effect(Xte)
        xl = XLearner(models=reg(), propensity_model=clf()).fit(Y[tr], T[tr], X=Xtr)
        out["X-learner"][te] = xl.effect(Xte)
        cf = CausalForestDML(model_y=reg(), model_t=clf(), discrete_treatment=True, n_estimators=400,
                             min_samples_leaf=40, max_samples=0.4, cv=3, random_state=SEED)
        cf.fit(Y[tr], T[tr], X=Xtr, sample_weight=w[tr])
        out["Causal forest"][te] = cf.effect(Xte)
    return out


def by_quintile(pred_effect, gamma, w, n=5) -> pd.DataFrame:
    """Compare predicted effects with doubly robust effects by group.

    Loans are split into n equal-count groups by ascending predicted
    effect (ties broken by order), so group 1 has the most negative
    predicted effect: the largest predicted reduction when the
    outcome is default.

    Args:
        pred_effect (np.ndarray): Predicted effect per loan.
        gamma (np.ndarray): Doubly robust effect score per loan
            (g1 - g0).
        w (np.ndarray): Sample weights.
        n (int): Number of groups (5 = quintiles).

    Returns:
        pd.DataFrame: One row per group with quintile (1..n),
            predicted (weighted mean predicted effect), dr_effect
            (weighted mean of gamma) and se; proportions (0-1).
    """
    q = pd.qcut(pd.Series(pred_effect).rank(method="first"), n, labels=range(1, n + 1)).astype(int).to_numpy()
    rows = []
    for k in range(1, n + 1):
        m = q == k
        est = wmean(gamma[m], w[m])
        rows.append({"quintile": k, "predicted": wmean(pred_effect[m], w[m]), "dr_effect": est,
                     "se": wse(gamma[m] - est, w[m])})
    return pd.DataFrame(rows)


def policy_curve(g0, g1, w, score, shares) -> np.ndarray:
    """Estimate outcome rates when relief goes to the top scorers.

    For each share q, loans are ranked by descending score and those
    whose cumulative weight share is at most q are treated; the rate
    is the weighted mean of g0 + pi (g1 - g0).

    Args:
        g0 (np.ndarray): AIPW score without relief per loan.
        g1 (np.ndarray): AIPW score with relief per loan.
        w (np.ndarray): Sample weights.
        score (np.ndarray): Ranking score; higher is treated first.
        shares (Iterable[float]): Weighted shares treated, 0-1.

    Returns:
        np.ndarray: Estimated outcome rate (0-1) for each share.
    """
    order = np.argsort(-score, kind="stable")
    cumw = np.cumsum(w[order]) / w.sum()
    vals = []
    for q in shares:
        pi = np.zeros(len(w))
        pi[order[cumw <= q]] = 1
        vals.append(wmean(g0 + pi * (g1 - g0), w))
    return np.array(vals)


# ---------------------------------------------------------------- figure
def style(ax, title, sub):
    """Apply the house style, title and subtitle to an axis.

    Args:
        ax (matplotlib.axes.Axes): Axis to style.
        title (str): Bold title, left-aligned.
        sub (str): Grey subtitle drawn just above the plot area.

    Returns:
        None. Modifies ax in place.
    """
    ax.set_title(title, loc="left", fontsize=10.5, fontweight="semibold", color=INK, pad=16)
    ax.text(0, 1.015, sub, transform=ax.transAxes, fontsize=8.5, color=INK2, va="bottom")
    ax.grid(axis="y", color=GRID, lw=0.8)
    ax.set_axisbelow(True)
    for sp in ("top", "right", "left"):
        ax.spines[sp].set_visible(False)
    ax.spines["bottom"].set_color(AXIS)
    ax.tick_params(length=0, colors=INK2)


SHORT = {"Naive difference": "simple gap", "Regression adjustment": "outcome model",
         "Inverse-propensity weighting": "weighting", "Doubly robust (AIPW)": "doubly robust"}


def make_figure(s, e, est, quint, curves, shares, current_share, out):
    """Draw the four-panel relief-effects figure.

    Panels: propensity overlap, ATT by method for default and back on
    track, doubly robust effect by quintile of predicted benefit, and
    policy curves.

    Args:
        s (pd.DataFrame): Sample with T (used for counts and overlap).
        e (np.ndarray): Propensity scores, row-aligned with s.
        est (pd.DataFrame): Estimates with outcome, estimand, method,
            est, lo, hi (proportions) for "Any relief vs none".
        quint (pd.DataFrame): Output of by_quintile for default
            (5 rows).
        curves (dict[str, np.ndarray]): Policy curves keyed "Random",
            "Riskiest first", "Largest predicted benefit first".
        shares (np.ndarray): Shares offered relief (0-1) matching the
            curves.
        current_share (float): Actual weighted relief rate (0-1).
        out (Path): Output PNG path.

    Returns:
        None. Writes the figure to out.
    """
    plt.rcParams.update({"font.family": "Segoe UI", "font.size": 9, "text.color": INK})
    fig, axes = plt.subplots(2, 2, figsize=(12, 9.6), gridspec_kw={"hspace": 0.62, "wspace": 0.5})

    ax = axes[0, 0]
    bins = np.linspace(0, 1, 41)
    T = s["T"].to_numpy() == 1
    ax.hist(e[~T], bins=bins, density=True, color=LIGHT, label="No relief")
    ax.hist(e[T], bins=bins, density=True, color=BLUE, alpha=0.75, label="Relief")
    ax.set_xlabel("Predicted chance of getting relief (from information at entry)", color=INK2)
    style(ax, "1. Who gets relief? Overlap between the groups", "Both groups span the same range, so they can be compared")
    ax.legend(frameon=False, fontsize=8)

    ax = axes[0, 1]
    d = est[est["outcome"].isin(["Default", "Back on track"]) & (est["estimand"] == "ATT")]
    methods = ["Naive difference", "Regression adjustment", "Inverse-propensity weighting", "Doubly robust (AIPW)"]
    y = 0
    ticks, labels = [], []
    for oc, color in [("Default", RED), ("Back on track", BLUE)]:
        for mth in methods:
            r = d[(d["outcome"] == oc) & (d["method"] == mth)].iloc[0]
            ax.plot(100 * r["est"], y, "o", color=color, ms=7)
            if np.isfinite(r["lo"]):
                ax.plot([100 * r["lo"], 100 * r["hi"]], [y, y], color=color, lw=2)
            ticks.append(y)
            labels.append(f"{oc}: {SHORT[mth]}")
            y -= 1
        y -= 0.6
    ax.axvline(0, color=AXIS, lw=1, ls="--")
    ax.margins(x=0.1)
    ax.tick_params(axis="y", pad=10)
    ax.set_yticks(ticks, labels, fontsize=8)
    ax.set_xlabel("Difference with relief, percentage points (line = 95% range)", color=INK2)
    style(ax, "2. Effect of relief on customers who got it", "Each row adjusts more fully for who got relief")
    ax.grid(axis="x", color=GRID, lw=0.8)
    ax.grid(axis="y", visible=False)

    ax = axes[1, 0]
    x = np.arange(1, 6)
    ax.bar(x, -100 * quint["dr_effect"], color=[RED if v < 0 else LIGHT for v in quint["dr_effect"]], width=0.6)
    ax.errorbar(x, -100 * quint["dr_effect"], yerr=196 * quint["se"], fmt="none", ecolor=INK2, lw=1, capsize=3)
    ax.axhline(0, color=AXIS, lw=1)
    ax.set_xticks(x, ["1\nmost predicted\nbenefit", "2", "3", "4", "5\nleast"])
    ax.set_ylabel("Fewer defaults with relief (points)", color=INK2)
    style(ax, "3. Does the model find who benefits most?", "Measured reduction in default, by fifth of predicted benefit (causal forest)")

    ax = axes[1, 1]
    for name, color, ls in [("Random", LIGHT, "-"), ("Riskiest first", GREY, "-"), ("Largest predicted benefit first", RED, "-")]:
        ax.plot(100 * shares, 100 * curves[name], color=color, lw=2.2, ls=ls, label=name)
    ax.axvline(100 * current_share, color=AXIS, lw=1, ls="--")
    ax.text(100 * current_share + 1, 100 * curves["Random"].max(), "today's relief rate", fontsize=8, color=INK2, va="top")
    ax.set_xlabel("Share of late customers offered relief (%)", color=INK2)
    ax.set_ylabel("Default rate, months 4-24 (%)", color=INK2)
    style(ax, "4. Targeting: who should get relief first?", "Estimated default rate if relief went to the top X% by each ranking")
    ax.legend(frameon=False, fontsize=8)

    fig.suptitle("Payment relief and default: customers who fell 60+ days late in 2014-2019", x=0.07, ha="left",
                 fontsize=13, fontweight="semibold", y=0.995)
    fig.text(0.07, 0.957, f"{len(s):,} customers, {int(s['T'].sum()):,} offered relief in months 0-3 (2017 hurricane cases excluded). Doubly robust "
             "estimates, weighted to true loan counts. Associations, not proof of cause.", fontsize=8.5, color=INK2)
    fig.savefig(out, dpi=150, bbox_inches="tight", facecolor="white")
    plt.close(fig)


# ---------------------------------------------------------------- main
def main() -> int:
    """Run the Phase 4 relief-effect analysis end to end.

    Args:
        None.

    Returns:
        int: Exit code, 0 on success, 1 if the cohort is missing or
            either group has fewer than 200 loans. Writes
            docs/relief_effects.md, docs/relief_effects.csv and
            figures/relief_effects.png, and prints the results.
    """
    warnings.filterwarnings("ignore")
    try:
        s, cohort = load_sample()
    except R.RiskModelError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if s["T"].sum() < 200 or (1 - s["T"]).sum() < 200:
        print("error: too few treated or control loans for effect estimation", file=sys.stderr)
        return 1
    X, _ = design(s)
    T = s["T"].to_numpy()
    w = s["sample_weight"].to_numpy(float)
    print(f"sample {len(s):,}, treated {T.sum():,}")
    full = S.relief_sample(cohort, exclude_disaster=False)
    dis = full[S.disaster_case(full)]
    n_disaster = len(dis)
    dt = dis["treated"].astype(bool)
    disaster_note = (f"{int(dt.sum()):,} got relief ({100 * dis.loc[dt, 'treat_plan_type'].eq('F').fillna(False).astype(float).mean():.0f}% forbearance); "
                     f"default rate in months 4-24 was {100 * S.wrate(dis[dt], 'default_4_24'):.1f}% with relief and "
                     f"{100 * S.wrate(dis[~dt], 'default_4_24'):.1f}% without (raw, unadjusted)")
    print(f"excluded disaster cases: {n_disaster:,}; {disaster_note}")

    folds, e_log, e_gbm, mu = crossfit(s, X)
    auc_log, auc_gbm = roc_auc_score(T, e_log, sample_weight=w), roc_auc_score(T, e_gbm, sample_weight=w)
    e = e_log if auc_log >= auc_gbm - 0.01 else e_gbm  # prefer the simpler model unless clearly worse
    e_name = "logistic" if e is e_log else "LightGBM"
    clipped = float(np.mean((e < CLIP[0]) | (e > CLIP[1])))
    print(f"propensity AUC: logistic {auc_log:.3f}, LightGBM {auc_gbm:.3f} -> using {e_name}; clipped {clipped:.1%}")

    rows = []
    for y, name in OUTCOMES.items():
        for r in estimates(s[y].to_numpy(), T, e, mu[y][0], mu[y][1], w):
            rows.append({"comparison": "Any relief vs none", "outcome": name, **r})

    # by relief type: each type vs no relief, refitting nuisance models on that subsample
    for g, gname in [("F", "Forbearance"), ("R", "Repayment plan"), ("T", "Trial plan")]:
        sub = s[s["group"].isin([g, "none"])].reset_index(drop=True)
        sub["T"] = (sub["group"] == g).astype(int)
        Xs, _ = design(sub)
        _, es, _, mus = crossfit(sub, Xs)
        for y, name in OUTCOMES.items():
            r = [x for x in estimates(sub[y].to_numpy(), sub["T"].to_numpy(), es, mus[y][0], mus[y][1],
                                      sub["sample_weight"].to_numpy(float)) if x["method"] == "Doubly robust (AIPW)"
                 and x["estimand"] == "ATT"][0]
            rows.append({"comparison": f"{gname} vs none", "outcome": name, "n_treated": int(sub["T"].sum()), **r})
    est = pd.DataFrame(rows)
    est.round(4).to_csv(REPO / "docs" / "relief_effects.csv", index=False)

    bal = smd_table(s, e, ["classic_fico", "orig_ltv", "mtm_ltv", "orig_dti", "current_rate", "loan_age",
                           "months_dq30_prior12", "unemp_rate", "hpi_change_12m", "rate_incentive", "current_upb"])

    # heterogeneity for default
    y = "default_4_24"
    g0, g1 = aipw_scores(s[y].to_numpy(), T, e, mu[y][0], mu[y][1])
    gamma = g1 - g0
    cates = cate_out_of_fold(s, X, folds, y)
    quints = {k: by_quintile(v, gamma, w) for k, v in cates.items()}
    spread = {k: float(q["dr_effect"].iloc[-1] - q["dr_effect"].iloc[0]) for k, q in quints.items()}

    # who benefits: profile by quintile of causal-forest predicted effect
    cf = cates["Causal forest"]
    qcf = pd.qcut(pd.Series(cf).rank(method="first"), 5, labels=range(1, 6)).astype(int)
    risk_model = R.logit_pipeline(0.01)
    fit = cohort[cohort["entry_year"] <= S.SCORE_TRAIN_MAX]
    risk_model.fit(fit, fit[R.LABEL], lr__sample_weight=R.norm_w(fit))
    s["risk_score"] = risk_model.predict_proba(s)[:, 1]
    profile = s.assign(q=qcf.to_numpy()).groupby("q").apply(lambda d: pd.Series({
        "loans": len(d), "risk score (mean)": wmean(d["risk_score"].to_numpy(), d["sample_weight"].to_numpy()),
        "credit score": d["classic_fico"].astype(float).median(), "LTV today": d["mtm_ltv"].astype(float).median(),
        "months late prior year": d["months_dq30_prior12"].astype(float).mean(),
        "unemployment %": d["unemp_rate"].astype(float).mean(),
        "got relief %": 100 * wmean(d["T"].to_numpy(), d["sample_weight"].to_numpy())}), include_groups=False)
    corr_risk = float(pd.Series(-cf).corr(s["risk_score"], method="spearman"))

    # policy curves
    shares = np.linspace(0, 1, 21)
    rng = np.random.default_rng(SEED)
    curves = {"Random": policy_curve(g0, g1, w, rng.random(len(s)), shares),
              "Riskiest first": policy_curve(g0, g1, w, s["risk_score"].to_numpy(), shares),
              "Largest predicted benefit first": policy_curve(g0, g1, w, -cf, shares)}
    current = float(np.average(T, weights=w))
    at_current = {k: float(np.interp(current, shares, v)) for k, v in curves.items()}
    pol = pd.DataFrame(curves, index=pd.Index((100 * shares).round(0), name="share offered relief %")) * 100

    make_figure(s, e, est[est["comparison"] == "Any relief vs none"], quints["Causal forest"], curves, shares, current,
                REPO / "figures" / "relief_effects.png")

    # ---- report ----
    show = est.copy()
    for col in ["est", "se", "lo", "hi"]:
        show[col] = (100 * show[col]).round(1)
    lines = [
        "# Relief effects (generated by `src/relief_effects.py`)", "",
        f"Sample: {len(s):,} loans that first went 60+ days late in 2014-2019, no earlier relief, active at month 3; "
        f"{int(T.sum()):,} started relief in months 0-3. Outcomes over months 4-24. Weighted to true loan counts. "
        "Differences in percentage points (negative default = fewer defaults with relief). "
        f"Excludes {n_disaster:,} loans that went late in FL, TX or PR between August 2017 and March 2018 (2017 hurricanes: "
        f"disaster forbearance was near-automatic, so there are almost no comparable no-relief customers). Among them, "
        f"{disaster_note}.", "",
        f"Propensity (chance of getting relief from entry information), 5-fold cross-fitted ROC-AUC: logistic {auc_log:.3f}, "
        f"LightGBM {auc_gbm:.3f}; used: {e_name}. Propensities clipped to [{CLIP[0]}, {CLIP[1]}] ({clipped:.1%} of loans affected).", "",
        "## Average effects", "", show.to_markdown(index=False), "",
        "ATT = effect for customers who got relief; ATE = effect if everyone in the sample got relief vs nobody.", "",
        "## Balance (standardized mean difference, treated vs control; |SMD| < 0.1 is good)", "",
        bal.round(3).to_markdown(index=False), "",
        "## Heterogeneity: doubly robust effect on default by quintile of predicted effect (1 = largest predicted reduction)", "",
    ]
    for k, q in quints.items():
        qq = q.copy()
        for col in ["predicted", "dr_effect", "se"]:
            qq[col] = (100 * qq[col]).round(1)
        lines += [f"**{k}** (spread quintile 5 - quintile 1: {100 * spread[k]:.1f} points)", "", qq.to_markdown(index=False), ""]
    lines += [
        "## Who benefits most (profile by quintile of causal-forest predicted benefit; 1 = most)", "",
        profile.round(2).to_markdown(), "",
        f"Rank correlation between predicted benefit and risk score: {corr_risk:.2f}.", "",
        "## Targeting (doubly robust default rate %, months 4-24, by share offered relief)", "",
        pol.round(1).to_markdown(), "",
        f"Today's relief rate in this sample: {100 * current:.1f}%. Default rate at that share: "
        + ", ".join(f"{k} {100 * v:.1f}%" for k, v in at_current.items()) + ".", "",
    ]
    (REPO / "docs" / "relief_effects.md").write_text("\n".join(lines), encoding="utf-8")
    print(show.to_string(index=False))
    print(bal.round(3).to_string(index=False))
    for k, q in quints.items():
        print(k, (100 * q[["predicted", "dr_effect", "se"]]).round(1).to_string(index=False))
    print(profile.round(2).to_string())
    print("corr(benefit, risk)", round(corr_risk, 2))
    print(pol.round(1).to_string())
    print("at current share", {k: round(100 * v, 1) for k, v in at_current.items()})
    return 0


if __name__ == "__main__":
    sys.exit(main())
