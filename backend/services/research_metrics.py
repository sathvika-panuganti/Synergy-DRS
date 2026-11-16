"""Held-out regression scores and paired uncertainty by unordered drug pair."""

import numpy as np
import pandas as pd
from scipy.stats import pearsonr, spearmanr
from sklearn.metrics import r2_score, roc_auc_score

from .research_features import SYNERGY_THRESHOLD


def score_predictions(actual, predicted):
    """Score continuous predictions, with AUC for synergy scores above 10."""
    actual = np.asarray(actual, dtype=np.float64)
    predicted = np.asarray(predicted, dtype=np.float64)
    if actual.ndim != 1 or actual.shape != predicted.shape or not actual.size:
        raise ValueError("Expected equally sized, nonempty vectors of scores.")
    if not np.isfinite(actual).all() or not np.isfinite(predicted).all():
        raise ValueError("Scores must be finite.")

    error = predicted - actual
    mse = float(np.mean(error**2))
    varying_actual = np.ptp(actual) > 0
    correlations_defined = varying_actual and np.ptp(predicted) > 0
    synergistic = actual > SYNERGY_THRESHOLD
    auc_defined = synergistic.any() and not synergistic.all()
    return {
        "MSE": mse,
        "RMSE": float(np.sqrt(mse)),
        "MAE": float(np.mean(np.abs(error))),
        "R2": float(r2_score(actual, predicted)) if varying_actual else None,
        "Pearson": float(pearsonr(actual, predicted).statistic) if correlations_defined else None,
        "Spearman": float(spearmanr(actual, predicted).statistic) if correlations_defined else None,
        "AUC": float(roc_auc_score(synergistic, predicted)) if auc_defined else None,
    }


def paired_delta(frame, baseline, candidate, *, seed=42, n_bootstrap=2000):
    """Compare pooled out-of-fold RMSE and bootstrap a 95% pair-cluster CI.

    A sampled pair carries all its rows, including predictions across repeated
    folds. Negative deltas favor the candidate. The interval measures variation
    across pairs conditional on the saved predictions.
    """
    if n_bootstrap < 1:
        raise ValueError("n_bootstrap must be positive.")
    pair_index, pair_names = pd.factorize(frame["pair_group"], sort=True)
    pair_count = len(pair_names)
    if not pair_count or (pair_index < 0).any():
        raise ValueError("Every scored row must have a pair group.")

    actual = frame["actual"].to_numpy(dtype=np.float64)
    baseline_pred = frame[baseline].to_numpy(dtype=np.float64)
    candidate_pred = frame[candidate].to_numpy(dtype=np.float64)
    if not all(np.isfinite(values).all() for values in (actual, baseline_pred, candidate_pred)):
        raise ValueError("Scores must be finite.")

    row_counts = np.bincount(pair_index)
    baseline_sse = np.bincount(pair_index, weights=(baseline_pred - actual) ** 2)
    candidate_sse = np.bincount(pair_index, weights=(candidate_pred - actual) ** 2)
    delta = np.sqrt(candidate_sse.sum() / len(frame)) - np.sqrt(baseline_sse.sum() / len(frame))

    ci_low, ci_high = None, None
    if pair_count > 1:
        rng = np.random.default_rng(seed)
        bootstrap = np.empty(n_bootstrap)
        batch_size = max(1, 1_000_000 // pair_count)
        for start in range(0, n_bootstrap, batch_size):
            stop = min(start + batch_size, n_bootstrap)
            samples = rng.integers(pair_count, size=(stop - start, pair_count))
            sampled_rows = row_counts[samples].sum(axis=1)
            baseline_rmse = np.sqrt(baseline_sse[samples].sum(axis=1) / sampled_rows)
            candidate_rmse = np.sqrt(candidate_sse[samples].sum(axis=1) / sampled_rows)
            bootstrap[start:stop] = candidate_rmse - baseline_rmse
        ci_low, ci_high = map(float, np.quantile(bootstrap, [0.025, 0.975]))

    return {
        "baseline": baseline,
        "candidate": candidate,
        "pairs": pair_count,
        "rows": len(frame),
        "delta_rmse": float(delta),
        "ci_low": ci_low,
        "ci_high": ci_high,
        "n_bootstrap": n_bootstrap if pair_count > 1 else 0,
    }
