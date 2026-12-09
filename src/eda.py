"""Phase 2 EDA on the cohort table. Aggregates only (safe to commit).

Outputs:
  figures/eda_overview.png
  docs/eda_summary.md   (tables: outcome mix by era, default by FICO/LTV band, relief by band, missingness)

Usage:
    python src/eda.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from cache_parquet import cache_dir

REPO = Path(__file__).resolve().parents[1]
INK, INK2, GRID, AXIS = "#191919", "#666666", "#e7e7e7", "#c2c2c2"
ERA_COLORS = {"1999-2007": "#257de0", "2008-2013": "#f47230", "2014-2019": "#00b894",
              "2020-2022": "#f2a600", "2023+": "#ee7fac"}
OUTCOME_COLORS = {"Default": "#ec4647", "Recovered": "#00b894", "Paid off": "#257de0", "Still delinquent / other": "#c2c2c2"}

FICO_BANDS = [0, 620, 660, 700, 740, 780, 900]
FICO_LABELS = ["<620", "620-659", "660-699", "700-739", "740-779", "780+"]
LTV_BANDS = [0, 60, 70, 80, 90, 95, 1000]
LTV_LABELS = ["<60", "60-69", "70-79", "80-89", "90-94", "95+"]


def wmean(df: pd.DataFrame, col: str) -> float:
    """Compute the ``sample_weight``-weighted mean of one column.

    Args:
        df (pd.DataFrame): Cohort rows with a ``sample_weight`` column.
        col (str): Column to average; booleans give a share in 0..1.

    Returns:
        float: Weighted mean, or NaN if ``df`` is empty.
    """
    w = df["sample_weight"]
    return float((df[col].astype(float) * w).sum() / w.sum()) if len(df) else np.nan


def rate_table(df, by, col, min_n=200):
    """Compute the weighted rate of ``col`` within each group.

    Args:
        df (pd.DataFrame): Cohort rows with a ``sample_weight`` column.
        by (str): Column to group by (e.g. a band).
        col (str): Boolean outcome column to average.
        min_n (int): Minimum unweighted loans per group; smaller
            groups get a NaN rate.

    Returns:
        pd.DataFrame: Indexed by group, with ``rate`` (weighted share,
            0..1) and ``n`` (unweighted loan count).
    """
    g = df.groupby(by, observed=True)
    out = g.apply(lambda d: pd.Series({"rate": wmean(d, col), "n": len(d)}), include_groups=False)
    out.loc[out["n"] < min_n, "rate"] = np.nan
    return out


def style(ax, title, sub):
    """Apply the shared chart style, title and subtitle to an axis.

    Args:
        ax (matplotlib.axes.Axes): Axis to style.
        title (str): Bold left-aligned title.
        sub (str): Grey subtitle shown under the title (e.g. units).

    Returns:
        None. Modifies ``ax`` in place.
    """
    ax.set_title(title, loc="left", fontsize=10.5, fontweight="semibold", color=INK, pad=16)
    ax.text(0, 1.015, sub, transform=ax.transAxes, fontsize=8.5, color=INK2, va="bottom")
    ax.grid(axis="y", color=GRID, lw=0.8)
    ax.set_axisbelow(True)
    for s in ("top", "right", "left"):
        ax.spines[s].set_visible(False)
    ax.spines["bottom"].set_color(AXIS)
    ax.tick_params(length=0, colors=INK2)


def main() -> int:
    """Summarise the cohort and write the EDA figure and tables.

    Uses only loans with complete 24-month follow-up. Writes
    figures/eda_overview.png and docs/eda_summary.md.

    Args:
        None.

    Returns:
        int: Exit code, always 0.
    """
    c =pd.read_parquet(cache_dir() / "cohort.parquet")
    c = c[c["followup_complete"]].copy()
    c["fico_band"] = pd.cut(c["classic_fico"], FICO_BANDS, labels=FICO_LABELS, right=False)
    c["ltv_band"] = pd.cut(c["orig_ltv"], LTV_BANDS, labels=LTV_LABELS, right=False)
    c["outcome"] = np.select([c["default_24"], c["recovered_24"], c["prepaid_24"]],
                             ["Default", "Recovered", "Paid off"], default="Still delinquent / other")
    eras = [e for e in ERA_COLORS if e in set(c["era"])]

    plt.rcParams.update({"font.family": "Segoe UI", "font.size": 9, "text.color": INK})
    fig, axes = plt.subplots(2, 2, figsize=(12, 9), gridspec_kw={"hspace": 0.55, "wspace": 0.25})

    # 1. Outcome mix by era (100% stacked bars)
    ax = axes[0, 0]
    mix = pd.DataFrame({e: c[c["era"] == e].groupby("outcome")["sample_weight"].sum() for e in eras}).T.fillna(0)
    mix = mix.div(mix.sum(axis=1), axis=0)[list(OUTCOME_COLORS)] * 100
    left = np.zeros(len(mix))
    for name, color in OUTCOME_COLORS.items():
        ax.barh(mix.index, mix[name], left=left, color=color, edgecolor="white", linewidth=2, label=name, height=0.6)
        for i, (v, l0) in enumerate(zip(mix[name], left)):
            if v >= 8:
                ax.text(l0 + v / 2, i, f"{v:.0f}%", ha="center", va="center", fontsize=8.5,
                        color="#0b0b0b" if name == "Still delinquent / other" else "white")
        left += mix[name].values
    ax.invert_yaxis()
    ax.set_xlim(0, 100)
    style(ax, "1. What happens within 24 months of going 60+ days late", "% of distressed loans, by entry era (weighted)")
    ax.grid(False)
    ax.legend(frameon=False, ncol=4, fontsize=8, loc="upper left", bbox_to_anchor=(0, -0.06))

    # 2. Default rate by FICO band, per era
    ax = axes[0, 1]
    for e in eras:
        t = rate_table(c[c["era"] == e], "fico_band", "default_24")
        ax.plot(FICO_LABELS, 100 * t["rate"].reindex(FICO_LABELS), marker="o", ms=5, lw=2, color=ERA_COLORS[e], label=e)
    style(ax, "2. Default rate by credit score at origination", "% defaulting within 24 months (bands with < 200 loans hidden)")
    ax.set_ylim(0, 100)
    ax.legend(frameon=False, fontsize=8, ncol=5, loc="upper left", bbox_to_anchor=(0, -0.08))

    # 3. Default rate by original LTV band, per era
    ax = axes[1, 0]
    for e in eras:
        t = rate_table(c[c["era"] == e], "ltv_band", "default_24")
        ax.plot(LTV_LABELS, 100 * t["rate"].reindex(LTV_LABELS), marker="o", ms=5, lw=2, color=ERA_COLORS[e], label=e)
    style(ax, "3. Default rate by loan-to-value at origination", "% defaulting within 24 months")
    ax.set_ylim(0, 100)
    ax.set_xlabel("Original LTV (%)", color=INK2)

    # 4. Relief rate by FICO band, 2014-2019 entries
    ax = axes[1, 1]
    r = c[c["era"] == "2014-2019"]
    t = rate_table(r, "fico_band", "treated")
    t2 = rate_table(r, "fico_band", "relief_prior")
    x = np.arange(len(FICO_LABELS))
    ax.bar(x - 0.2, 100 * t["rate"].reindex(FICO_LABELS), width=0.38, color="#257de0", label="Relief starts in months 0-3")
    ax.bar(x + 0.2, 100 * t2["rate"].reindex(FICO_LABELS), width=0.38, color="#f47230", label="Relief already before entry")
    ax.set_xticks(x, FICO_LABELS)
    style(ax, "4. Who gets relief? (entries 2014-2019)", "% of distressed loans, by credit score at origination")
    ax.legend(frameon=False, fontsize=8, ncol=2, loc="upper left", bbox_to_anchor=(0, -0.08))

    fig.suptitle("Distressed Freddie Mac loans: outcomes and relief", x=0.07, ha="left", fontsize=13,
                 fontweight="semibold", y=0.99)
    fig.text(0.07, 0.955, f"{len(c):,} sampled loans that first went 60+ days late, 1999-2024, with 24 months of follow-up. "
             "Rates weighted to true loan counts.", fontsize=8.5, color=INK2)
    out = REPO / "figures" / "eda_overview.png"
    fig.savefig(out, dpi=150, bbox_inches="tight", facecolor="white")

    # ---- markdown summary ----
    lines = ["# EDA summary (generated by `src/eda.py`)", "",
             f"Loans with complete 24-month follow-up: {len(c):,} (unweighted sample count).", ""]
    era_tab = c.groupby("era").apply(lambda d: pd.Series({
        "loans": len(d), "default_24 %": 100 * wmean(d, "default_24"), "strict default %": 100 * wmean(d, "default_strict_24"),
        "recovered %": 100 * wmean(d, "recovered_24"), "prepaid %": 100 * wmean(d, "prepaid_24"),
        "treated (0-3 mo) %": 100 * wmean(d, "treated"), "relief before entry %": 100 * wmean(d, "relief_prior")}),
        include_groups=False).round(1)
    lines += ["## Outcomes and relief by entry era (weighted %)", "", era_tab.to_markdown(), ""]
    for name, band in [("FICO band", "fico_band"), ("original LTV band", "ltv_band")]:
        tab = pd.DataFrame({e: 100 * rate_table(c[c["era"] == e], band, "default_24")["rate"] for e in eras}).round(1)
        lines += [f"## Default within 24 months by {name} and era (weighted %, blank = < 200 loans)", "", tab.to_markdown(), ""]
    feats = ["classic_fico", "orig_dti", "orig_ltv", "orig_cltv", "mi_pct", "estimated_ltv", "num_borrowers",
             "first_time_homebuyer", "msa", "postal_code", "current_rate", "loan_age"]
    miss = pd.DataFrame({e: 100 * c.loc[c["era"] == e, feats].isna().mean() for e in eras}).round(1)
    lines += ["## Missing values by era (% of loans)", "", miss.to_markdown(), ""]
    (REPO / "docs" / "eda_summary.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {out} and docs/eda_summary.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
