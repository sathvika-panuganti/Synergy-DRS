"""Rank supported combinations with the packaged CPU DRS model."""

from functools import lru_cache
import hashlib
from itertools import combinations

import numpy as np
import pandas as pd

from .data_service import drug_label
from .prediction_service import load_model
from .research_features import CELL_PATH, DATASETS, RAW_PATH, ROOT, assay_rows, drug_matrix, model_matrix
from .signature_features import canonical_smiles

RANKING_LIMITS = (10, 20, 25)


@lru_cache(maxsize=1)
def _training_support(release_id):
    """Read the serving cohort and compute counts and within-group percentile ranks."""
    bundle = load_model()
    source = RAW_PATH / DATASETS[bundle["dataset"]]
    for path in (source, CELL_PATH):
        expected = bundle["config"]["inputs"].get(path.relative_to(ROOT).as_posix())
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise RuntimeError("The training data does not match the installed model release.")

    rows, _ = assay_rows(bundle["dataset"])
    drug_counts = pd.concat([rows.pair1, rows.loc[rows.pair1 != rows.pair2, "pair2"]]).value_counts()
    cell_counts = rows.cellline.value_counts()
    return _support_percentiles(drug_counts), _support_percentiles(cell_counts)


def _support_percentiles(counts):
    # Tied inputs receive the average rank. Percentiles are computed separately for drugs and cells.
    percentiles = counts.rank(pct=True) * 100
    return {key: (int(count), float(percentiles[key])) for key, count in counts.items()}


@lru_cache(maxsize=1)
def _observed_combinations(drugs, cells):
    """Index exact source records from every local assay dataset."""
    observed = set()
    for filename in DATASETS.values():
        raw = pd.read_csv(RAW_PATH / filename, usecols=["drugname1", "drugname2", "cellline"])
        raw["cellline"] = raw.cellline.str.strip()
        raw = raw.loc[raw.cellline.isin(cells)].drop_duplicates()
        first = raw.drugname1.map(canonical_smiles)
        second = raw.drugname2.map(canonical_smiles)
        eligible = first.isin(drugs) & second.isin(drugs) & (first != second)
        observed.update(
            (min(a, b), max(a, b), cell)
            for a, b, cell in zip(first[eligible], second[eligible], raw.cellline[eligible], strict=True)
        )
    return observed


def _confidence(pair, cell_line, drug_support, cell_support):
    """Report training support using the lowest input percentile."""
    support = [(drug_label(drug), *drug_support.get(drug, (0, 0))) for drug in pair]
    support.append((f"Cell line {cell_line}", *cell_support.get(cell_line, (0, 0))))
    name, rows, percentile = min(support, key=lambda item: item[2])
    score = round(percentile)
    label = "High" if score >= 75 else "Medium" if score >= 40 else "Low"
    reason = f"{name} has the lowest relative training support ({rows:,} training rows)."
    return {"score": score, "label": label, "reason": reason}


def rank_combinations(cell_line, limit=10):
    if type(limit) is not int or limit not in RANKING_LIMITS:
        raise ValueError("Choose a result limit of 10, 20, or 25.")
    bundle = load_model()
    cells = frozenset(bundle["supported_cell_lines"])
    if cell_line not in cells:
        raise ValueError(f"'{cell_line}' is not one of the trained cell lines.")

    drugs = sorted(set(bundle["supported_drugs"]))
    pairs = list(combinations(drugs, 2))
    response = {"cell_line": cell_line, "total_pairs": len(pairs), "returned_pairs": 0, "results": []}
    if not pairs:
        return response

    rows = pd.DataFrame(pairs, columns=["pair1", "pair2"]).assign(cellline=cell_line)
    entry = bundle["models"]["DRS"]
    features = model_matrix(drug_matrix(rows, "DRS"), rows.cellline, entry["cells"])
    scores = entry["model"].predict(features)
    if not np.isfinite(scores).all():
        raise RuntimeError("The DRS model returned an invalid ranking score.")
    top_indices = np.argsort(-scores, kind="stable")[:limit]

    try:
        drug_support, cell_support = _training_support(bundle["release_id"])
        observed = _observed_combinations(frozenset(drugs), cells)
    except (OSError, ValueError, KeyError) as error:
        raise RuntimeError("The combination datasets are unavailable.") from error

    for rank, index in enumerate(top_indices, start=1):
        first, second = pairs[index]
        response["results"].append({
            "rank": rank,
            "drug_1": drug_label(first),
            "drug_2": drug_label(second),
            "predicted_synergy": round(float(scores[index]), 4),
            "confidence": _confidence(pairs[index], cell_line, drug_support, cell_support),
            "observed_in_data": (first, second, cell_line) in observed,
        })
    response["returned_pairs"] = len(response["results"])
    return response
