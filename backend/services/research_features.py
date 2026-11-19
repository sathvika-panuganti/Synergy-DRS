"""Shared raw assay and feature lookups for training and inference."""

from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.decomposition import PCA
from threadpoolctl import threadpool_limits

from .signature_features import canonical_smiles, load_signature_map

ROOT = Path(__file__).resolve().parents[2]
FAMILIES = ("Structure", "DS", "DRS")
DATASETS = {
    "DrugComb": "DrugComb_LINCS_PRISM.csv",
    "Almanac": "AlmanacLINCS_PRISM.csv",
    "DrugCombDB": "DrugCombDBLINCS_PRISM.csv",
    "OncologyScreen": "OncologyScreenLINCS_PRISM.csv",
    "Oneil": "OneilLINCS_PRISM.csv",
}
STRUCTURE_PATH = ROOT / "datasets/signatures/structure.npz"
CELL_PATH = ROOT / "datasets/cell_lines/profiles.npz"
RAW_PATH = ROOT / "datasets/raw"
RELEASE = ROOT / "backend/models/research_bundle.joblib"
RELEASE_SCHEMA = 1
SYNERGY_THRESHOLD = 10.0
FEATURE_UNAVAILABLE_MESSAGE = (
    "Prediction Unavailable: We do not have the required biological features for one or both drugs "
    "in our current dataset. The model cannot generate a prediction for this combination.")


class FeatureUnavailableError(ValueError):
    """The inference input cannot be constructed from the available features."""


@lru_cache(maxsize=2)
def load_vectors(path):
    with np.load(path, allow_pickle=False) as archive:
        return dict(zip(archive["ids"].tolist(), archive["values"], strict=True))


@lru_cache(maxsize=1)
def drug_maps():
    ds = load_signature_map("DS")
    drs = load_signature_map("DRS")
    structure = {}
    source = load_vectors(STRUCTURE_PATH)
    for key, vector in source.items():
        canonical = canonical_smiles(key)
        if canonical in ds and canonical in drs:
            if canonical in structure and not np.array_equal(structure[canonical], vector):
                raise ValueError(f"Conflicting Structure vectors for {canonical}")
            structure[canonical] = vector
    return {"Structure": structure, "DS": ds, "DRS": drs}


def assay_rows(dataset):
    raw = pd.read_csv(RAW_PATH / DATASETS[dataset])
    drugs = set.intersection(*(set(mapping) for mapping in drug_maps().values()))
    cells = load_vectors(CELL_PATH)
    first = raw.drugname1.map(canonical_smiles)
    second = raw.drugname2.map(canonical_smiles)
    valid_drugs = first.isin(drugs) & second.isin(drugs)
    cellline = raw.cellline.str.strip()
    valid_cells = cellline.isin(cells)
    score = pd.to_numeric(raw.score, errors="coerce")
    valid_score = np.isfinite(score)
    eligible = valid_drugs & valid_cells & valid_score
    first = first[eligible]
    second = second[eligible]
    ordered = first <= second
    rows = pd.DataFrame({
        "row_id": raw.index[eligible],
        "pair1": first.where(ordered, second),
        "pair2": second.where(ordered, first),
        "cellline": cellline[eligible],
        "actual": score[eligible],
    }).reset_index(drop=True)
    rows["pair_group"] = rows.pair1 + "||" + rows.pair2
    audit = {
        "source_rows": len(raw),
        "eligible_rows": len(rows),
        "excluded_drugs": int((~valid_drugs).sum()),
        "excluded_cells_after_drug_filter": int((valid_drugs & ~valid_cells).sum()),
        "excluded_scores_after_feature_filter": int((valid_drugs & valid_cells & ~valid_score).sum()),
        "pairs": int(rows.pair_group.nunique()),
    }
    return rows, audit


def fit_cell_encoding(cell_ids, mode):
    cells = sorted(set(cell_ids))
    transform = None
    if mode == "none":
        return {"lookup": {}, "width": 0, "pca_transform": None}
    if mode == "onehot":
        vectors = np.eye(len(cells), dtype=np.float32)
    elif mode == "pca":
        profiles = load_vectors(CELL_PATH)
        matrix = np.stack([profiles[key] for key in cells])
        transform = PCA(n_components=min(16, len(cells) - 1), random_state=42,
                        svd_solver="randomized")
        with threadpool_limits(limits=1):
            transform.fit(matrix)
            keys = sorted(profiles)
            vectors = transform.transform(np.stack([profiles[key] for key in keys]))
        cells = keys
    else:
        raise ValueError(f"Unknown cell encoding: {mode}")
    return {
        "lookup": dict(zip(cells, vectors, strict=True)),
        "width": vectors.shape[1],
        "pca_transform": transform,
    }


@lru_cache(maxsize=3)
def indexed_drug_vectors(family):
    lookup = drug_maps()[family]
    keys = sorted(lookup)
    return pd.Index(keys), np.asarray([lookup[key] for key in keys], dtype=np.float32)


def drug_matrix(rows, family):
    index, table = indexed_drug_vectors(family)
    first = index.get_indexer(rows.pair1)
    second = index.get_indexer(rows.pair2)
    if (first < 0).any() or (second < 0).any():
        raise FeatureUnavailableError(f"Drug has no {family} features")
    return np.concatenate((table[first], table[second]), axis=1)


def cell_matrix(cell_ids, encoding):
    missing = np.zeros(encoding["width"], dtype=np.float32)
    lookup = encoding["lookup"]
    return np.stack([lookup.get(key, missing) for key in cell_ids])


def model_matrix(drug_features, cell_ids, encoding):
    return np.concatenate((drug_features, cell_matrix(cell_ids, encoding)), axis=1)
