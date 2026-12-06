"""Statistics for the TokenMe benchmark (P2-5). Stdlib only, dev tooling.

Everything here is a plain function of lists of floats, so the analysis can
be re-run by a second analyst without this repository's runtime package:

  log_ratios / geo_mean_ratio  per-task log(cost) differences and their
                               geometric-mean ratio
  trimmed_mean                 symmetric trimmed mean
  wilcoxon_exact               exact Wilcoxon signed-rank test by dynamic
                               programming over (doubled) ranks, mid-ranks
                               for ties, zeros dropped
  sign_test                    exact two-sided binomial sign test
  holm                         Holm step-down adjusted p-values
  tost                         two one-sided t-tests for equivalence
  cluster_bootstrap            percentile bootstrap over clusters (tasks),
                               optionally resampling repeats inside each
                               cluster as a second stage
  mean_bootstrap               the fast path of cluster_bootstrap for a mean
                               of per-task summaries (what analyze.py uses),
                               expanded percentile interval by default

Percentile convention (kept from benchmark/recompute.py so the 2026-11-03
audit numbers reproduce exactly): with B sorted resample estimates, the
two-sided (1 - a) interval is [est[int(B*a/2)], est[int(B*(1-a/2)) - 1]].
The resample indices are drawn with rng.randrange(n), n per resample, from
random.Random(seed).

Second-stage (repeat) resampling is off by default. When the per-task
summary is a mean over repeats, resampling tasks already carries the
repeat-level noise; resampling repeats again counts it twice and the
interval over-covers (Davison and Hinkley 1997, section 3.8). The option is
kept for statistics that are not per-task means.

Python 3.10+ dev tooling; written to also parse as 3.8 (scripts/lint_source).
"""
from __future__ import annotations

import math
import random
from functools import lru_cache
from statistics import NormalDist

_NORMAL = NormalDist()


# --------------------------------------------------------------------------
# Point estimates
# --------------------------------------------------------------------------

def log_ratios(treat, base):
    """[log(t / b)] for paired positive values; raises on a non-positive value."""
    if len(treat) != len(base):
        raise ValueError("treat and base differ in length")
    out = []
    for t, b in zip(treat, base):
        if t <= 0 or b <= 0:
            raise ValueError("log ratio needs positive values, got %r / %r" % (t, b))
        out.append(math.log(t) - math.log(b))
    return out


def geo_mean_ratio(treat, base):
    """exp(mean log(t / b)): the geometric-mean ratio of paired values."""
    d = log_ratios(treat, base)
    if not d:
        raise ValueError("no pairs")
    return math.exp(sum(d) / len(d))


def trimmed_mean(values, proportion=0.1):
    """Mean after dropping floor(proportion * n) values from each end."""
    xs = sorted(values)
    if not xs:
        raise ValueError("no values")
    if not 0 <= proportion < 0.5:
        raise ValueError("proportion must be in [0, 0.5)")
    cut = int(proportion * len(xs))
    kept = xs[cut:len(xs) - cut]
    return sum(kept) / len(kept)


def quantile_index(B, q):
    """Index into B sorted estimates for the q quantile (recompute.py rule)."""
    if q >= 0.5:
        return min(B - 1, max(0, int(B * q) - 1))
    return min(B - 1, max(0, int(B * q)))


# --------------------------------------------------------------------------
# Exact rank and sign tests
# --------------------------------------------------------------------------

@lru_cache(maxsize=64)
def _signed_rank_counts(doubled_ranks):
    """counts[s]: number of sign assignments whose positive doubled ranks sum to s."""
    total = sum(doubled_ranks)
    counts = [0] * (total + 1)
    counts[0] = 1
    top = 0
    for r in doubled_ranks:
        top += r
        for s in range(top, r - 1, -1):
            if counts[s - r]:
                counts[s] += counts[s - r]
    return tuple(counts)


def _midranks(values):
    """Average ranks (1-based) of *values*."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j + 2) / 2.0
        for m in range(i, j + 1):
            ranks[order[m]] = avg
        i = j + 1
    return ranks


def wilcoxon_exact(diffs):
    """Exact Wilcoxon signed-rank test of paired differences.

    Zero differences are dropped (Wilcoxon's method); tied |d| get mid-ranks
    and the null distribution is enumerated over the doubled ranks, so ties
    stay exact. Returns n, w_plus, w_minus and p-values (two_sided, less:
    treatment lower, greater: treatment higher).
    """
    d = [float(x) for x in diffs if x != 0]
    n = len(d)
    if n == 0:
        return {"n": 0, "w_plus": 0.0, "w_minus": 0.0,
                "p_two_sided": 1.0, "p_less": 1.0, "p_greater": 1.0}
    ranks = _midranks([abs(x) for x in d])
    doubled = tuple(sorted(int(round(2 * r)) for r in ranks))
    counts = _signed_rank_counts(doubled)
    total = float(sum(counts))
    w2 = int(round(2 * sum(r for r, x in zip(ranks, d) if x > 0)))
    le = sum(counts[:w2 + 1]) / total
    ge = sum(counts[w2:]) / total
    w_plus = w2 / 2.0
    return {"n": n, "w_plus": w_plus, "w_minus": sum(ranks) - w_plus,
            "p_two_sided": min(1.0, 2 * min(le, ge)),
            "p_less": le, "p_greater": ge}


def _binom_cdf(k, n):
    return sum(math.comb(n, i) for i in range(0, k + 1)) / float(2 ** n)


def sign_test(diffs):
    """Exact two-sided sign test (zeros dropped)."""
    neg = sum(1 for x in diffs if x < 0)
    pos = sum(1 for x in diffs if x > 0)
    n = neg + pos
    if n == 0:
        return {"n": 0, "lower": 0, "higher": 0, "p_two_sided": 1.0}
    k = min(neg, pos)
    return {"n": n, "lower": neg, "higher": pos,
            "p_two_sided": min(1.0, 2 * _binom_cdf(k, n))}


def holm(pvalues):
    """Holm step-down adjusted p-values.

    *pvalues* is a dict {name: p} (returns a dict with the same keys) or a
    list (returns a list). Ties are ordered by key, so the result depends
    only on the family's own members.
    """
    if isinstance(pvalues, dict):
        items = sorted(pvalues.items(), key=lambda kv: (kv[1], str(kv[0])))
        adj = _holm_sorted([p for _, p in items])
        return {k: a for (k, _), a in zip(items, adj)}
    order = sorted(range(len(pvalues)), key=lambda i: (pvalues[i], i))
    adj = _holm_sorted([pvalues[i] for i in order])
    out = [0.0] * len(pvalues)
    for i, a in zip(order, adj):
        out[i] = a
    return out


def _holm_sorted(ps):
    m = len(ps)
    out, running = [], 0.0
    for i, p in enumerate(ps):
        running = max(running, min(1.0, (m - i) * p))
        out.append(running)
    return out


# --------------------------------------------------------------------------
# Student t (for TOST), via the regularized incomplete beta function
# --------------------------------------------------------------------------

def _betacf(a, b, x):
    """Continued fraction for the incomplete beta function (modified Lentz)."""
    tiny, eps = 1e-300, 3e-16
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 400):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def betainc(a, b, x):
    """Regularized incomplete beta I_x(a, b)."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    lbt = (math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
           + a * math.log(x) + b * math.log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return math.exp(lbt) * _betacf(a, b, x) / a
    return 1.0 - math.exp(lbt) * _betacf(b, a, 1.0 - x) / b


def t_cdf(t, df):
    """P(T <= t) for Student's t with *df* degrees of freedom."""
    x = df / (df + t * t)
    tail = 0.5 * betainc(df / 2.0, 0.5, x)
    return 1.0 - tail if t > 0 else tail


def tost(diffs, low, high):
    """Two one-sided t-tests that mean(diffs) lies inside (low, high).

    Returns the mean, the two one-sided p-values and p_tost = max of them;
    equivalence at level alpha holds when p_tost < alpha.
    """
    n = len(diffs)
    if n < 2:
        raise ValueError("TOST needs at least 2 differences")
    mean = sum(diffs) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in diffs) / (n - 1))
    if sd == 0:
        p_low = 0.0 if mean > low else 1.0
        p_high = 0.0 if mean < high else 1.0
    else:
        se = sd / math.sqrt(n)
        p_low = 1.0 - t_cdf((mean - low) / se, n - 1)
        p_high = t_cdf((mean - high) / se, n - 1)
    return {"n": n, "mean": mean, "p_low": p_low, "p_high": p_high,
            "p_tost": max(p_low, p_high)}


def z_quantile(p):
    return _NORMAL.inv_cdf(p)


def t_quantile(p, df):
    """Inverse of t_cdf by bisection (|error| < 1e-10)."""
    if not 0 < p < 1:
        raise ValueError("p must be in (0, 1)")
    lo, hi = -1e3, 1e3
    for _ in range(200):
        mid = (lo + hi) / 2
        if t_cdf(mid, df) < p:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-10:
            break
    return (lo + hi) / 2


def expanded_level(level, n, sides="two"):
    """Hesterberg's expanded percentile: the nominal level to use for n clusters.

    The plain percentile interval is too narrow for small n (it uses the
    divide-by-n variance and normal quantiles). The expanded interval takes
    the bootstrap quantiles at Phi(sqrt(n / (n - 1)) * t(n - 1)) instead.
    """
    if n < 2:
        return level
    a = 1.0 - level
    tail = a / 2 if sides == "two" else a
    adj = _NORMAL.cdf(-math.sqrt(n / (n - 1.0)) * t_quantile(1 - tail, n - 1))
    return 1.0 - (2 * adj if sides == "two" else adj)


# --------------------------------------------------------------------------
# Bootstrap
# --------------------------------------------------------------------------

def _interval(estimates, level, sides):
    est = sorted(estimates)
    B = len(est)
    a = 1.0 - level
    if sides == "lower":
        return est[quantile_index(B, a)], None
    if sides == "upper":
        return None, est[quantile_index(B, 1.0 - a)]
    return est[quantile_index(B, a / 2)], est[quantile_index(B, 1.0 - a / 2)]


def cluster_bootstrap(clusters, statistic, B=10000, seed=12345, level=0.95,
                      sides="two", resample_repeats=False, expanded=False):
    """Percentile bootstrap CI of statistic(list of clusters).

    Each resample draws len(clusters) clusters with rng.randrange; with
    *resample_repeats* each drawn cluster (a list of repeat records) is also
    resampled with replacement. *expanded* applies expanded_level().
    Returns {"estimate", "lo", "hi", "B", "seed", "level", "sides"}; lo or
    hi is None for a one-sided bound.
    """
    clusters = list(clusters)
    n = len(clusters)
    if n == 0:
        raise ValueError("no clusters")
    rng = random.Random(seed)
    est = []
    for _ in range(B):
        pick = [clusters[rng.randrange(n)] for _ in range(n)]
        if resample_repeats:
            pick = [[c[rng.randrange(len(c))] for _ in c] if len(c) else c for c in pick]
        est.append(statistic(pick))
    used = expanded_level(level, n, sides) if expanded else level
    lo, hi = _interval(est, used, sides)
    return {"estimate": statistic(clusters), "lo": lo, "hi": hi, "B": B,
            "seed": seed, "level": level, "sides": sides, "expanded": bool(expanded),
            "resample_repeats": bool(resample_repeats)}


def bootstrap_indices(n, B, seed):
    """B index tuples of length n (rng.choices); shared across simulated datasets."""
    rng = random.Random(seed)
    pop = range(n)
    return [tuple(rng.choices(pop, k=n)) for _ in range(B)]


def mean_bootstrap(values, B=10000, seed=12345, level=0.95, sides="two",
                   indices=None, expanded=True):
    """Percentile CI of the mean of per-cluster *values* (tasks-only resampling).

    *indices* (from bootstrap_indices) replaces the seeded draw; simulations
    pass one shared set so 5,000 datasets stay fast. The expanded percentile
    interval is the default here (analyze.py's intervals); pass
    expanded=False for the plain percentile interval.
    """
    vals = list(values)
    n = len(vals)
    if n == 0:
        raise ValueError("no values")
    if indices is None:
        indices = bootstrap_indices(n, B, seed)
    get = vals.__getitem__
    est = [sum(map(get, idx)) / n for idx in indices]
    used = expanded_level(level, n, sides) if expanded else level
    lo, hi = _interval(est, used, sides)
    return {"estimate": sum(vals) / n, "lo": lo, "hi": hi, "B": len(indices),
            "seed": seed, "level": level, "sides": sides, "expanded": bool(expanded),
            "resample_repeats": False}


def ratio_of_sums(num, den):
    """sum(num) / sum(den), or None when the denominator is 0."""
    d = sum(den)
    return None if d == 0 else sum(num) / d

