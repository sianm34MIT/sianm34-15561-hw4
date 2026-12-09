"""Monthly time series of distress, relief and credit events across the cached sample vintages.

Output: docs/timeseries_monthly.csv (aggregates only) and figures/timeseries_relief.png

Usage:
    python src/timeseries.py 2007 2008 2009 2018 2019
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from cache_parquet import read_cached

REPO = Path(__file__).resolve().parents[1]
COLS = ["loan_id", "period", "delinquency_status", "modification_flag", "payment_deferral_flag",
        "borrower_assistance_plan", "zero_balance_code"]

# Reference palette (dataviz skill), light mode.
INK, INK2, GRID, AXIS = "#191919", "#666666", "#e7e7e7", "#c2c2c2"
BLUE, ORANGE, AQUA, YELLOW = "#257de0", "#f47230", "#00b894", "#f2a600"
RED = "#ec4647"


def prior_max_dq(loan_id: pd.Series, dq: pd.Series) -> pd.Series:
    """Return each loan's worst delinquency status before this month.

    Months with unknown status (NaN) do not reset the history: the
    worst status seen so far carries forward through them, so a loan
    is "newly 60+ days late" only the first time it ever reaches it.

    Args:
        loan_id (pd.Series): Loan ID per row; rows sorted by loan, then
            month.
        dq (pd.Series): Months delinquent per row (float; NaN unknown).

    Returns:
        pd.Series: Highest status in earlier months of the same loan;
            0 for a loan's first month.
    """
    worst = dq.groupby(loan_id).cummax().groupby(loan_id).ffill()
    return worst.groupby(loan_id).shift().fillna(0)


def monthly(year: int) -> pd.DataFrame:
    """Count distress, relief and credit events per month for a vintage.

    Counts loan-months per calendar month: active loans, 60+ days late,
    newly 60+ days late (first time ever), new cases already in relief,
    loans in forbearance, relief starts by type, and zero balance codes
    03/09. Counts are weighted to the vintage's true loan count.

    Args:
        year (int): Origination year (vintage) in the Parquet cache.

    Returns:
        pd.DataFrame: One row per ``period`` with weighted counts,
            ``new_dq60_unweighted`` (raw sample count) and ``vintage``.
    """
    p = read_cached(year, "perf", COLS)
    p["period"] = pd.to_datetime(p["period"], format="%Y%m")
    p = p.sort_values(["loan_id", "period"])
    dq = pd.to_numeric(p["delinquency_status"], errors="coerce").where(p["delinquency_status"] != "RA", 99)
    bap = p["borrower_assistance_plan"]
    prev_bap = bap.groupby(p["loan_id"]).shift()
    prev_dq = prior_max_dq(p["loan_id"], dq)

    d = pd.DataFrame({
        "period": p["period"],
        "active": 1,
        "dq60": (dq >= 2).astype(int),
        "new_dq60": ((dq >= 2) & (prev_dq < 2)).astype(int),
        "new_dq60_in_relief": ((dq >= 2) & (prev_dq < 2) & (bap.notna() | p["payment_deferral_flag"].eq("C"))).astype(int),
        "in_forbearance": bap.eq("F").astype(int),
        "start_mod": p["modification_flag"].eq("Y").astype(int),
        "start_deferral": p["payment_deferral_flag"].eq("C").astype(int),
        "start_forbearance": (bap.eq("F") & prev_bap.ne("F")).astype(int),
        "start_repay_trial": (bap.isin(["R", "T"]) & prev_bap.ne(bap)).astype(int),
        "serious_event": p["zero_balance_code"].isin(["03", "09"]).astype(int),
    })
    out = d.groupby("period").sum()
    # Weight: each sampled loan stands for (vintage loan count / sampled loans) real loans.
    counts = pd.read_csv(REPO / "docs" / "vintage_loan_counts.csv", index_col="vintage")["loan_count"]
    w = counts.loc[year] / p["loan_id"].nunique()
    out["new_dq60_unweighted"] = out["new_dq60"]
    weighted = [c for c in out.columns if c != "new_dq60_unweighted"]
    out[weighted] = out[weighted] * w
    out["vintage"] = year
    return out.reset_index()


def plot(ts: pd.DataFrame, path: Path, vintages: list[int]) -> None:
    """Draw the four-panel distress and relief chart and save it.

    Sums all vintages per month and drops months before 2000.

    Args:
        ts (pd.DataFrame): Stacked output of ``monthly`` for several
            vintages.
        path (Path): Output image file.
        vintages (list[int]): Vintage years, used in the subtitle.

    Returns:
        None. Saves the figure to ``path``.
    """
    t =ts.groupby("period").sum(numeric_only=True).drop(columns="vintage")
    t = t[t.index >= "2000-01-01"]  # 1999: portfolio still filling up
    per10k = lambda c: 1e4 * t[c] / t["active"]  # noqa: E731

    plt.rcParams.update({"font.family": "Segoe UI", "font.size": 9, "text.color": INK,
                         "axes.labelcolor": INK2, "xtick.color": INK2, "ytick.color": INK2})
    fig, axes = plt.subplots(4, 1, figsize=(11, 12), sharex=True, gridspec_kw={"hspace": 0.55})

    def style(ax, title, unit):
        """Apply the shared panel style, title and shaded eras.

        Shades the post-2008 crisis and COVID periods and draws a
        dashed line at January 2014.

        Args:
            ax (matplotlib.axes.Axes): Panel to style.
            title (str): Bold left-aligned title.
            unit (str): Grey subtitle naming the unit.

        Returns:
            None. Modifies ``ax`` in place.
        """
        ax.set_title(title, loc="left", fontsize=10.5, fontweight="semibold", color=INK, pad=14)
        ax.text(0, 1.01, unit, transform=ax.transAxes, fontsize=8.5, color=INK2, va="bottom")
        ax.grid(axis="y", color=GRID, lw=0.8)
        ax.set_axisbelow(True)
        for s in ("top", "right", "left"):
            ax.spines[s].set_visible(False)
        ax.spines["bottom"].set_color(AXIS)
        ax.tick_params(length=0)
        ax.set_ylim(bottom=0)
        for (a, b, lab) in [("2008-01", "2013-12", "Post-2008 crisis"), ("2020-03", "2022-12", "COVID")]:
            ax.axvspan(pd.Timestamp(a), pd.Timestamp(b), color="#efefef", zorder=0, lw=0)
        ax.axvline(pd.Timestamp("2014-01-01"), color=AXIS, lw=1, ls=(0, (3, 3)), zorder=1)

    def label_end(ax, x, y, text, color):
        """Mark a point with a dot and a text label to its right.

        Args:
            ax (matplotlib.axes.Axes): Panel to draw on.
            x (Any): X position (a date on these panels).
            y (float): Y position.
            text (str): Label text.
            color (str): Dot colour.

        Returns:
            None. Draws on ``ax``.
        """
        ax.annotate(text, (x, y), xytext=(6, 0), textcoords="offset points", va="center",
                    fontsize=8.5, color=INK)
        ax.plot([x], [y], "o", ms=4, color=color)

    # 1. Distress
    ax = axes[0]
    s1, s2 = 100 * t["dq60"] / t["active"], 100 * t["in_forbearance"] / t["active"]
    ax.plot(t.index, s1, color=BLUE, lw=2, label="60+ days late")
    ax.plot(t.index, s2, color=ORANGE, lw=2, label="In forbearance plan")
    style(ax, "1. How many loans are in trouble", "% of active loans")
    ax.legend(frameon=False, loc="upper left", fontsize=8.5, ncol=2)

    # 2. Relief starts by type
    ax = axes[1]
    for col, color, lab in [("start_mod", BLUE, "Modification"), ("start_forbearance", ORANGE, "Forbearance starts"),
                            ("start_deferral", AQUA, "Payment deferral"), ("start_repay_trial", YELLOW, "Repayment / trial plan")]:
        ax.plot(t.index, per10k(col), color=color, lw=2, label=lab)
    style(ax, "2. What relief is given, and when", "new relief starts per 10,000 active loans, per month")
    ax.legend(frameon=False, loc="upper left", fontsize=8.5, ncol=4)
    cap = 40
    peak_t = per10k("start_forbearance").idxmax()
    peak_v = per10k("start_forbearance").max()
    if peak_v > cap:
        ax.set_ylim(0, cap)
        ax.annotate(f"Forbearance starts peak at\n{peak_v:.0f} in {peak_t:%b %Y} (off scale)",
                    (peak_t, cap), xytext=(10, -2), textcoords="offset points", ha="left", va="top",
                    fontsize=8, color=INK2)

    # 3. Serious credit events
    ax = axes[2]
    ax.plot(t.index, per10k("serious_event"), color=RED, lw=2)
    style(ax, "3. Serious credit events (foreclosure sale or short sale / charge-off)", "per 10,000 active loans, per month")

    # 4. Share of newly-distressed loans already in relief
    ax = axes[3]
    share = 100 * t["new_dq60_in_relief"] / t["new_dq60"].where(t["new_dq60_unweighted"] >= 20)
    share = share.where(share.index >= "2014-01-01")  # plans not reported before 2014
    ax.plot(t.index, share, color=BLUE, lw=2)
    style(ax, "4. Of loans newly 60+ days late, % already in a relief plan that month",
          "% (months with fewer than 20 new cases hidden)")
    ax.set_ylim(0, 100)

    for ax in axes:
        ax.xaxis.set_major_locator(mdates.YearLocator(2))
        ax.xaxis.set_minor_locator(mdates.YearLocator(1))
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
        ax.tick_params(axis="x", which="both", labelbottom=True, length=3, color=AXIS)
        ax.grid(axis="x", which="major", color=GRID, lw=0.6)
    axes[3].text(pd.Timestamp("2013-10-01"), 92, ha="right",
                 s=
                 "Not observable before Jan 2014\n(dashed line): assistance plans\nnot reported in the data",
                 fontsize=8, color=INK2, va="top")
    fig.suptitle("Freddie Mac SFLLD sample, distress and relief by month", x=0.07, ha="left",
                 fontsize=13, fontweight="semibold", color=INK, y=0.995)
    fig.text(0.07, 0.965, f"50,000-loan random samples for each origination year {min(vintages)}-{max(vintages)}, "
             "weighted to each year's true loan count. Grey bands: post-2008 crisis and COVID.",
             fontsize=8.5, color=INK2)
    fig.savefig(path, dpi=150, bbox_inches="tight", facecolor="white")


def main(argv: list[str] | None = None) -> int:
    """Build the monthly series for the given vintages and chart it.

    Writes docs/timeseries_monthly.csv and
    figures/timeseries_relief.png.

    Args:
        argv (list[str] | None): Vintage years as strings; None reads
            ``sys.argv``.

    Returns:
        int: Exit code, always 0.
    """
    ap = argparse.ArgumentParser()
    ap.add_argument("years", nargs="+", type=int)
    args = ap.parse_args(argv)
    ts = pd.concat([monthly(y) for y in args.years], ignore_index=True)
    ts.to_csv(REPO / "docs" / "timeseries_monthly.csv", index=False)
    out = REPO / "figures" / "timeseries_relief.png"
    plot(ts, out, args.years)
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
