"""Reproduce the classical comparison on shared, grouped assay splits."""

import argparse
import hashlib
import json
from pathlib import Path
import time

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import AdaBoostRegressor, RandomForestRegressor
from sklearn.linear_model import Lasso
from sklearn.model_selection import GroupShuffleSplit, StratifiedGroupKFold
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits
from xgboost import XGBRegressor

from .research_features import (
    CELL_PATH, DATASETS, FAMILIES, RAW_PATH, ROOT, STRUCTURE_PATH, assay_rows,
    drug_matrix, fit_cell_encoding, model_matrix,
)
from .research_metrics import paired_delta, score_predictions
from .signature_features import SIGNATURE_MAPS

MODELS = ("XGBoost", "LASSO", "Random Forest", "AdaBoost")
PAPER_XGB = {
    "n_estimators": 200, "max_depth": 9, "learning_rate": 0.4,
    "min_child_weight": 1, "gamma": 0.1,
}
REGULARIZED_XGB = {
    "n_estimators": 160, "max_depth": 5, "learning_rate": 0.08,
    "min_child_weight": 4, "gamma": 0.1, "subsample": 0.85,
    "colsample_bytree": 0.85,
}
CONSERVATIVE_XGB = {
    "n_estimators": 260, "max_depth": 8, "learning_rate": 0.18,
    "min_child_weight": 2, "gamma": 0.1, "subsample": 0.9,
    "colsample_bytree": 0.9,
}
XGB_VARIANTS = {
    "paper": PAPER_XGB, "regularized": REGULARIZED_XGB, "conservative": CONSERVATIVE_XGB,
}


def make_estimator(name, jobs, variant="paper", device="cpu"):
    if name == "XGBoost":
        params = XGB_VARIANTS[variant]
        return XGBRegressor(**params, objective="reg:squarederror",
                            tree_method="hist", device=device, random_state=42, n_jobs=jobs)
    if name == "LASSO":
        return make_pipeline(StandardScaler(), Lasso(alpha=0.01, max_iter=5000, tol=0.001))
    if name == "Random Forest":
        return RandomForestRegressor(n_estimators=100, max_depth=50, random_state=42,
                                     n_jobs=jobs)
    if name == "AdaBoost":
        return AdaBoostRegressor(n_estimators=100, learning_rate=0.01, random_state=42)
    raise ValueError(name)


def grouped_splits(rows, repeats, fold_limit):
    strata = pd.qcut(rows.actual, 10, labels=False, duplicates="drop").fillna(0)
    for repeat in range(repeats):
        splitter = StratifiedGroupKFold(n_splits=5, shuffle=True, random_state=42 + repeat)
        for fold, (train, test) in enumerate(splitter.split(rows, strata, rows.pair_group)):
            if fold >= fold_limit:
                break
            if set(rows.pair_group.iloc[train]).intersection(rows.pair_group.iloc[test]):
                raise RuntimeError("A drug pair appears on both sides of a split")
            yield repeat, fold, train, test


def write_json(path, payload):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def input_hashes(datasets):
    paths = [CELL_PATH, STRUCTURE_PATH, *SIGNATURE_MAPS.values()]
    paths.extend(RAW_PATH / DATASETS[name] for name in datasets)
    return {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in paths}


def fit_candidate(name, features, rows, indices, encoding, jobs, tune, *,
                  alternative="regularized", fixed_variant="paper", device="cpu"):
    target = rows.actual.to_numpy()
    variant = fixed_variant if name == "XGBoost" else "paper"
    if tune and name == "XGBoost":
        groups = rows.pair_group.iloc[indices]
        inner = GroupShuffleSplit(n_splits=1, test_size=0.2, random_state=51)
        fit_indices, validation_indices = next(inner.split(indices, groups=groups))
        inner_train, inner_val = indices[fit_indices], indices[validation_indices]
        inner_encoding = fit_cell_encoding(rows.cellline.iloc[inner_train], encoding)
        x_train = model_matrix(features[inner_train], rows.cellline.iloc[inner_train], inner_encoding)
        x_val = model_matrix(features[inner_val], rows.cellline.iloc[inner_val], inner_encoding)
        errors = {}
        for option in (fixed_variant, alternative):
            probe = make_estimator(name, jobs, option, device).fit(x_train, target[inner_train])
            errors[option] = np.mean((probe.predict(x_val) - target[inner_val]) ** 2)
        variant = min(errors, key=errors.get)
    cells = fit_cell_encoding(rows.cellline.iloc[indices], encoding)
    matrix = model_matrix(features[indices], rows.cellline.iloc[indices], cells)
    estimator = make_estimator(name, jobs, variant, device).fit(matrix, target[indices])
    if name == "XGBoost" and device == "cuda":
        generic = json.loads(estimator.get_booster().save_config())["learner"]["generic_param"]
        if not generic["device"].startswith("cuda"):
            raise RuntimeError("CUDA training fell back to CPU. Use an explicit CPU run.")
    return estimator, cells, variant


def fold_predictions(args, dataset, name, family, rows, block, split):
    repeat, fold, train, test = split
    part = args.output / "parts" / dataset / name / family / f"{repeat}-{fold}.npz"
    part.parent.mkdir(parents=True, exist_ok=True)
    if part.exists():
        with np.load(part) as saved:
            prediction = saved["prediction"]
        if prediction.shape != (len(test),) or not np.isfinite(prediction).all():
            raise ValueError(f"Invalid cached predictions: {part}")
        return prediction
    start = time.perf_counter()
    estimator, cells, variant = fit_candidate(
        name, block, rows, train, args.encoding, args.jobs, args.tune,
        alternative=args.alternative, fixed_variant=args.xgb_variant, device=args.device)
    prediction = estimator.predict(model_matrix(block[test], rows.cellline.iloc[test], cells))
    temporary = part.with_suffix(".tmp.npz")
    np.savez_compressed(temporary, prediction=prediction, variant=variant)
    temporary.replace(part)
    print(f"{dataset} {name} {family} repeat={repeat} fold={fold} "
          f"fit={time.perf_counter()-start:.2f}s variant={variant}", flush=True)
    return prediction


def benchmark(args):
    args.output.mkdir(parents=True, exist_ok=True)
    config = {
        "datasets": args.datasets, "models": args.models, "encoding": args.encoding,
        "repeats": args.repeats, "folds_per_repeat": args.folds, "seed_start": 42,
        "jobs": args.jobs, "tune": args.tune, "target_threshold": 10,
        "inputs": input_hashes(args.datasets), "xgboost_paper": PAPER_XGB,
        "xgboost_regularized": REGULARIZED_XGB,
        "software": {name: __import__(name).__version__
                     for name in ("numpy", "pandas", "sklearn", "xgboost", "rdkit")},
        "lasso": "StandardScaler; Lasso(alpha=0.01, max_iter=5000, tol=0.001)",
    }
    config["forest"] = {"trees": 100, "max_depth": 50, "seed": 42}
    config["adaboost"] = {"trees": 100, "learning_rate": 0.01, "seed": 42}
    if args.tune and args.alternative != "regularized":
        config["alternative"] = args.alternative
        config["xgboost_alternative"] = XGB_VARIANTS[args.alternative]
    if args.xgb_variant != "paper":
        config["fixed_variant"] = args.xgb_variant
        config["xgboost_fixed"] = XGB_VARIANTS[args.xgb_variant]
    if args.device != "cpu":
        config["device"] = args.device
    settings = args.output / "config.json"
    if settings.exists() and json.loads(settings.read_text(encoding="utf-8")) != config:
        raise ValueError(f"Choose a fresh output directory for different run settings: {args.output}")
    write_json(settings, config)
    summary = []
    deltas = []
    audits = {}
    for dataset in args.datasets:
        rows, audits[dataset] = assay_rows(dataset)
        splits = list(grouped_splits(rows, args.repeats, args.folds))
        assignments = pd.concat([
            rows.iloc[test][["row_id", "pair_group", "cellline", "actual"]].assign(repeat=r, fold=f)
            for r, f, _, test in splits
        ], ignore_index=True)
        assignments.to_csv(args.output / f"{dataset}_splits.csv.gz", index=False)
        for name in args.models:
            frame = assignments.copy()
            for family in FAMILIES:
                block = drug_matrix(rows, family)
                # AdaBoost fits single-threaded trees. A few concurrent folds can
                # use idle cores without materializing more than one drug family.
                if name == "AdaBoost" and args.encoding == "onehot" and args.jobs > 1:
                    records = joblib.Parallel(n_jobs=min(3, args.jobs), prefer="threads")(
                        joblib.delayed(fold_predictions)(args, dataset, name, family, rows, block, split)
                        for split in splits
                    )
                else:
                    records = [
                        fold_predictions(args, dataset, name, family, rows, block, split)
                        for split in splits
                    ]
                frame[family] = np.concatenate(records)
                del block
                dataset_metrics = score_predictions(frame.actual, frame[family])
                summary.append({"dataset": dataset, "model": name, "feature_family": family,
                                "rows": len(rows), "fold_count": len(splits), **dataset_metrics})
                pd.DataFrame(summary).to_csv(args.output / "metrics.csv", index=False)
            frame.to_csv(args.output / f"{dataset}_{name}_predictions.csv.gz", index=False)
            for baseline in ("Structure", "DS"):
                deltas.append({"dataset": dataset, "model": name,
                               **paired_delta(frame, baseline, "DRS")})
            write_json(args.output / "paired_rmse.json", deltas)
    write_json(args.output / "cohorts.json", audits)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--datasets", nargs="+", choices=DATASETS, default=["DrugComb"])
    parser.add_argument("--models", nargs="+", choices=MODELS, default=["XGBoost"])
    parser.add_argument("--encoding", choices=("onehot", "pca", "none"), default="onehot",
                        help="Cell-line encoding. Use none for a drug-only comparison.")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--folds", type=int, choices=range(1, 6), default=5)
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--tune", action="store_true")
    parser.add_argument("--alternative", choices=("regularized", "conservative"), default="regularized",
                        help="Alternative to the paper settings in the inner validation search.")
    parser.add_argument("--xgb-variant", choices=XGB_VARIANTS, default="paper")
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.repeats < 1 or args.jobs < 1:
        parser.error("--repeats and --jobs must be positive")
    if args.tune and args.xgb_variant == args.alternative:
        parser.error("choose a different alternative from the fixed variant to tune XGBoost")
    with threadpool_limits(limits=1, user_api="blas"):
        benchmark(args)


if __name__ == "__main__":
    main()
