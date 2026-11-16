import hashlib
import json
from functools import lru_cache
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen
import joblib
import numpy as np
import pandas as pd
from rdkit import Chem

from .gene_names import LANDMARK_GENES
from .research_features import (
    FAMILIES, RELEASE, RELEASE_SCHEMA, ROOT, STRUCTURE_PATH, SYNERGY_THRESHOLD,
    drug_matrix, model_matrix,
)
from .signature_features import SIGNATURE_MAPS, ordered_drugs

PUBCHEM_TIMEOUT_SECONDS = 8


@lru_cache(maxsize=512)
def _lookup_pubchem_smiles(drug_name):
    """Resolve a drug name to a PubChem SMILES string."""
    url = ("https://pubchem.ncbi.nlm.nih.gov/rest/pug/compound/name/"
           f"{quote(drug_name, safe='')}/property/SMILES/JSON")
    request = Request(url, headers={"User-Agent": "Synergy-DRS/1.0"})
    try:
        with urlopen(request, timeout=PUBCHEM_TIMEOUT_SECONDS) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        if error.code == 404:
            raise ValueError(f"Could not find '{drug_name}' in PubChem. Check the name or enter its SMILES.") from error
        raise RuntimeError("PubChem name lookup is temporarily unavailable. Try again or enter SMILES directly.") from error
    except (URLError, TimeoutError, OSError, json.JSONDecodeError) as error:
        raise RuntimeError("PubChem name lookup is temporarily unavailable. Check your connection or enter SMILES directly.") from error

    properties = payload.get("PropertyTable", {}).get("Properties", [])
    if len(properties) > 1:
        raise ValueError(f"'{drug_name}' matches multiple PubChem compounds. Use a more specific name or enter SMILES.")
    smiles = properties[0].get("SMILES") if properties else None
    if not smiles:
        raise ValueError(f"PubChem did not return a usable structure for '{drug_name}'. Enter its SMILES instead.")
    return smiles


def _resolve_structure(value, label):
    value = value.strip()
    if Chem.MolFromSmiles(value) is not None:
        return value, False
    try:
        smiles = _lookup_pubchem_smiles(value)
    except ValueError as error:
        raise ValueError(f"{label}: {error}") from error
    if Chem.MolFromSmiles(smiles) is None:
        raise ValueError(f"PubChem returned an invalid structure for {label.lower()}. Enter SMILES directly.")
    return smiles, True


@lru_cache(maxsize=1)
def load_model():
    """Verify and load the packaged CPU inference artifact once per worker."""
    try:
        manifest = json.loads(RELEASE.with_suffix(".json").read_text(encoding="utf-8"))
        digest = hashlib.sha256(RELEASE.read_bytes()).hexdigest()
        if digest != manifest["sha256"]:
            raise ValueError("Release checksum mismatch")
        bundle = joblib.load(RELEASE)
        if (bundle["schema"] != RELEASE_SCHEMA or bundle["release_id"] != manifest["release_id"]
                or set(bundle["models"]) != set(FAMILIES) or bundle["final_family"] not in FAMILIES):
            raise ValueError("Unsupported release bundle")
        inputs = bundle["config"]["inputs"]
        for path in (STRUCTURE_PATH, *SIGNATURE_MAPS.values()):
            if hashlib.sha256(path.read_bytes()).hexdigest() != inputs[path.relative_to(ROOT).as_posix()]:
                raise ValueError(f"Feature checksum mismatch for {path.name}")
    except (OSError, ValueError, KeyError) as error:
        raise RuntimeError("The trained model release is unavailable. Install a verified release.") from error
    return bundle


def predict(drug1_input, drug2_input, cell_line):
    bundle = load_model()
    cell_line = cell_line.strip()
    if cell_line not in bundle["supported_cell_lines"]:
        raise ValueError(f"'{cell_line}' is not one of the trained cell lines.")
    original_drug1, original_drug2 = drug1_input.strip(), drug2_input.strip()
    drug1_smiles, drug1_resolved = _resolve_structure(original_drug1, "Drug 1")
    drug2_smiles, drug2_resolved = _resolve_structure(original_drug2, "Drug 2")
    pair1, pair2 = ordered_drugs(drug1_smiles, drug2_smiles)
    if any(drug not in bundle["supported_drugs"] for drug in (pair1, pair2)):
        raise ValueError("Both drugs must be among the compounds covered by the trained feature maps.")

    row = pd.DataFrame({"pair1": [pair1], "pair2": [pair2], "cellline": [cell_line]})
    family_scores = []
    warnings = []
    final_family = bundle["final_family"]
    cell_encoding = bundle.get("cell_encoding") or bundle.get("config", {}).get("encoding", "onehot")
    for family in FAMILIES:
        entry = bundle["models"][family]
        cells = entry["cells"]
        if cell_encoding == "pca" and cell_line not in cells["lookup"]:
            warnings.append(f"{family}: {cell_line} has no PCA profile in this release. "
                            f"The model used zeros for all {cells['width']} cell-line components.")
        features = model_matrix(drug_matrix(row, family), row.cellline, cells)
        value = float(entry["model"].predict(features)[0])
        if not np.isfinite(value):
            raise RuntimeError("The model returned an invalid prediction.")
        family_scores.append({
            "family": family,
            "score": round(value, 4),
            "final": family == final_family,
            "n_features": entry["drug_width"],
            "rmse": round(entry["metrics"]["RMSE"], 4),
            "mae": round(entry["metrics"]["MAE"], 4),
            "r2": round(entry["metrics"]["R2"], 4),
        })
        if family == final_family:
            final_score = value

    return {
        "score": round(final_score, 4),
        "classification": ("SYNERGISTIC REACTION" if final_score > SYNERGY_THRESHOLD
                           else "NOT A SYNERGISTIC REACTION"),
        "model": bundle["model_name"],
        "feature_family": final_family,
        "selected_model": f"{bundle['model_name']} · {final_family}",
        "release_id": bundle["release_id"],
        "n_features": bundle["models"][final_family]["drug_width"],
        "family_scores": family_scores,
        "drug1_input": original_drug1,
        "drug2_input": original_drug2,
        "drug1_smiles": drug1_smiles,
        "drug2_smiles": drug2_smiles,
        "drug1_resolved": drug1_resolved,
        "drug2_resolved": drug2_resolved,
        "cell_line": cell_line,
        "cell_encoding": cell_encoding,
        "cell_encoding_width": bundle["models"][final_family]["cells"]["width"],
        "warnings": warnings,
        "drs_gene_importance": explain_drs(pair1, pair2, cell_line),
    }


def explain_drs(pair1, pair2, cell_line, top_n=10):
    """Return global DRS feature importance for the model's canonical drug slots.

    The fitted feature importances are shared across all pairs and cell lines.
    """
    model = load_model()["models"]["DRS"]["model"]
    width = len(LANDMARK_GENES)
    importances = model.feature_importances_
    drug1_imp = importances[:width]
    drug2_imp = importances[width:2 * width]
    combined = (drug1_imp + drug2_imp) / 2.0
    top_indices = combined.argsort()[::-1][:max(0, top_n)]
    return [
        {
            "rank": rank,
            "gene": LANDMARK_GENES[index],
            "gene_index": int(index),
            "importance": round(float(combined[index]), 6),
            "drug1_importance": round(float(drug1_imp[index]), 6),
            "drug2_importance": round(float(drug2_imp[index]), 6),
        }
        for rank, index in enumerate(top_indices, start=1)
    ]
