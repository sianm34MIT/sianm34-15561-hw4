"""Tests for the Phase 4 estimators on simulated data with a known, confounded effect."""

import numpy as np
import pytest

import relief_effects as E


def simulate(n=100000, seed=0):
    rng = np.random.default_rng(seed)
    x = rng.normal(size=n)                       # risk: raises both relief and default
    e = 1 / (1 + np.exp(-(-1.5 + 1.0 * x)))      # riskier customers get relief more often
    T = (rng.random(n) < e).astype(int)
    base = 1 / (1 + np.exp(-(-0.5 + 1.2 * x)))
    effect = -0.05 - 0.10 * (x > 0)              # relief cuts default by 5 points, 15 for riskier half
    p = np.clip(base + T * effect, 0, 1)
    Y = (rng.random(n) < p).astype(float)
    mu0 = base
    mu1 = np.clip(base + effect, 0, 1)
    return x, T, Y, e, mu0, mu1, mu1 - mu0             # realised effect (the cut cannot push risk below 0)


def test_aipw_recovers_known_effect_where_naive_is_biased():
    x, T, Y, e, mu0, mu1, effect = simulate()
    w = np.ones(len(Y))
    rows = {(r["estimand"], r["method"]): r for r in E.estimates(Y, T, e, mu0, mu1, w)}
    true_att = effect[T == 1].mean()
    true_ate = effect.mean()
    naive = rows[("ATT", "Naive difference")]["est"]
    att = rows[("ATT", "Doubly robust (AIPW)")]
    ate = rows[("ATE", "Doubly robust (AIPW)")]
    assert naive > true_att + 0.05                        # selection makes relief look harmful
    assert att["est"] == pytest.approx(true_att, abs=0.015)
    assert ate["est"] == pytest.approx(true_ate, abs=0.015)
    assert att["lo"] < att["est"] < att["hi"]


def test_aipw_still_works_with_a_wrong_outcome_model():
    x, T, Y, e, mu0, mu1, effect = simulate(seed=1)
    w = np.ones(len(Y))
    wrong = np.full(len(Y), Y.mean())                     # outcome model ignores risk entirely
    ate = {r["method"]: r for r in E.estimates(Y, T, e, wrong, wrong, w) if r["estimand"] == "ATE"}["Doubly robust (AIPW)"]
    assert ate["est"] == pytest.approx(effect.mean(), abs=0.02)


def test_policy_curve_targeting_true_benefit_beats_random():
    x, T, Y, e, mu0, mu1, effect = simulate(seed=2)
    w = np.ones(len(Y))
    g0, g1 = E.aipw_scores(Y, T, e, mu0, mu1)
    shares = np.array([0.0, 0.5, 1.0])
    best = E.policy_curve(g0, g1, w, -effect + 1e-9 * x, shares)
    rand = E.policy_curve(g0, g1, w, np.random.default_rng(0).random(len(Y)), shares)
    assert best[1] < rand[1] - 0.02                       # treating the half that benefits most is better
    assert best[0] == pytest.approx(rand[0]) and best[2] == pytest.approx(rand[2])
