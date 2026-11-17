"""Build the website artifact from completed grouped benchmark results."""

import argparse
import hashlib
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from .research_features import (
    FAMILIES, RELEASE, RELEASE_SCHEMA, ROOT, assay_rows, drug_matrix,
)
from .train_research import fit_candidate, input_hashes, write_json

REPORT = ROOT / "frontend/data/model_report.json"
FINAL_FAMILY = "DRS"


def prediction_diagnostic(predictions, family):
    """Plot one complete out-of-fold repeat and summarize all its errors."""
    points = predictions.loc[predictions.repeat == 0, ["actual", family]]
    if points.empty or not np.isfinite(points.to_numpy()).all():
        raise ValueError("Held-out predictions are missing or non-finite.")
    sample = points.sample(n=min(1200, len(points)), random_state=42)
    errors = (points[family] - points.actual).to_numpy()
    counts, edges = np.histogram(errors, bins=35)
    return {
        "family": family,
        "scatter": sample.to_numpy().tolist(),
        "residuals": {
            "counts": counts.tolist(), "edges": edges.tolist(),
            "mean": float(errors.mean()), "std": float(errors.std()),
        },
    }


def build_release(benchmark, supplements, jobs):
    config = json.loads((benchmark / "config.json").read_text(encoding="utf-8"))
    if config["inputs"] != input_hashes(config["datasets"]):
        raise ValueError("Benchmark inputs changed. Re-run the evaluation before exporting.")
    cell_encoding = config["encoding"]
    metrics = pd.read_csv(benchmark / "metrics.csv")
    main = metrics[(metrics.dataset == "DrugComb") & (metrics.model == "XGBoost")]
    if set(main.feature_family) != set(FAMILIES) or not (main.fold_count == 50).all():
        raise ValueError("An export requires the complete repeated DrugComb comparison.")
    final_family = FINAL_FAMILY
    comparisons = json.loads((benchmark / "paired_rmse.json").read_text(encoding="utf-8"))
    rows, audit = assay_rows("DrugComb")
    if not (main.rows == len(rows)).all():
        raise ValueError("Evaluation cohort size differs from the release cohort.")
    benchmark_bytes = (benchmark / "config.json").read_bytes() + (benchmark / "metrics.csv").read_bytes()
    run_id = hashlib.sha256(benchmark_bytes + final_family.encode()).hexdigest()[:16]
    manifest_path = RELEASE.with_suffix(".json")
    current = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    artifact_matches = (current.get("release_id") == run_id and RELEASE.exists()
                        and current.get("sha256") == hashlib.sha256(RELEASE.read_bytes()).hexdigest())
    if not artifact_matches:
        entries = {}
        for family in FAMILIES:
            features = drug_matrix(rows, family)
            estimator, cells, variant = fit_candidate(
                "XGBoost", features, rows, np.arange(len(rows)), cell_encoding, jobs, config["tune"],
                alternative=config.get("alternative", "regularized"),
                fixed_variant=config.get("fixed_variant", "paper"), device=config.get("device", "cpu"))
            estimator.set_params(n_jobs=1, device="cpu")
            entries[family] = {
                "model": estimator, "cells": cells, "drug_width": features.shape[1],
                "pca_transform": cells["pca_transform"],
                "variant": variant,
                "metrics": main.loc[main.feature_family == family].iloc[0][["RMSE", "MAE", "R2"]].to_dict(),
            }
        observed = rows.groupby(["pair1", "pair2", "cellline"], sort=False).actual.mean()
        bundle = {
            "schema": RELEASE_SCHEMA, "release_id": run_id, "final_family": final_family,
            "model_name": "XGBoost", "dataset": "DrugComb", "models": entries,
            "cell_encoding": cell_encoding,
            "supported_drugs": sorted(set(rows.pair1) | set(rows.pair2)),
            "supported_cell_lines": sorted(rows.cellline.unique()),
            "observed_scores": {key: {"score": float(score)} for key, score in observed.items()},
            "config": config,
        }
        RELEASE.parent.mkdir(parents=True, exist_ok=True)
        temporary = RELEASE.with_suffix(".tmp.joblib")
        joblib.dump(bundle, temporary, compress=3)
        temporary.replace(RELEASE)

    predictions = pd.read_csv(benchmark / "DrugComb_XGBoost_predictions.csv.gz")
    diagnostics = {"DrugComb": prediction_diagnostic(predictions, final_family)}
    for path in supplements:
        supplement_metrics = pd.read_csv(path / "metrics.csv")
        for dataset in supplement_metrics.dataset.unique():
            if not (supplement_metrics.model == "XGBoost").any():
                continue
            if dataset == "DrugComb" or dataset in diagnostics:
                raise ValueError(f"Duplicate diagnostic dataset: {dataset}")
            result = supplement_metrics[(supplement_metrics.dataset == dataset)
                                        & (supplement_metrics.model == "XGBoost")
                                        & (supplement_metrics.feature_family == final_family)]
            if len(result) != 1:
                raise ValueError(f"Missing or duplicate XGBoost / {final_family} result: {dataset}")
            held_out = pd.read_csv(path / f"{dataset}_XGBoost_predictions.csv.gz")
            if len(held_out) != int(result.iloc[0].rows):
                raise ValueError(f"Prediction cohort differs from metrics: {dataset}")
            diagnostics[dataset] = prediction_diagnostic(held_out, final_family)
            errors = held_out[final_family] - held_out.actual
            if not np.isclose(np.sqrt(np.mean(errors ** 2)), result.iloc[0].RMSE, atol=1e-6):
                raise ValueError(f"Predictions do not match published RMSE: {dataset}")
        metrics = pd.concat([metrics, supplement_metrics], ignore_index=True)
    if metrics.duplicated(["dataset", "model", "feature_family"]).any():
        raise ValueError("A dataset/model/feature result appears more than once in the report.")
    report = {
        "release_id": run_id, "final_family": final_family, "final_model": "XGBoost",
        "xgboost_variant": config.get("fixed_variant", "paper"),
        "training_device": config.get("device", "cpu"),
        "protocol": "DrugComb: 10 repeats of 5-fold grouped cross-validation. Other datasets: supplementary grouped cross-validation within each dataset.",
        "notes": ("Drug pairs stay together. Website models are refit on eligible DrugComb observations "
                  f"with the benchmark's cell encoding ({cell_encoding})."
                  + (" Classical baselines use one DrugComb repeat."
                     if (metrics.model != "XGBoost").any() else "")),
        "cohort": audit,
        "metrics": json.loads(metrics.to_json(orient="records")),
        "paired_rmse": comparisons,
        "diagnostics": diagnostics,
    }
    write_json(REPORT, report)
    write_json(manifest_path, {
        "release_id": run_id, "selected_family": final_family, "estimator": "XGBoost",
        "cell_encoding": cell_encoding,
        "xgboost_variant": config.get("fixed_variant", "paper"),
        "sha256": hashlib.sha256(RELEASE.read_bytes()).hexdigest(),
    })
    print(f"Exported {run_id}: XGBoost / {final_family}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("benchmark", type=Path)
    parser.add_argument("--supplements", nargs="*", type=Path, default=[])
    parser.add_argument("--jobs", type=int, default=6)
    args = parser.parse_args()
    with threadpool_limits(limits=1, user_api="blas"):
        build_release(args.benchmark, args.supplements, args.jobs)


if __name__ == "__main__":
    main()
