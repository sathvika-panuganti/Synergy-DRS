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

from .research_features import (
    FAMILIES, RELEASE, RELEASE_SCHEMA, ROOT, STRUCTURE_PATH, SYNERGY_THRESHOLD,
    FEATURE_UNAVAILABLE_MESSAGE, FeatureUnavailableError,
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
            raise FeatureUnavailableError(FEATURE_UNAVAILABLE_MESSAGE) from error
        raise RuntimeError("Drug name search is unavailable. Try again or paste the drug’s SMILES.") from error
    except (URLError, TimeoutError, OSError, json.JSONDecodeError) as error:
        raise RuntimeError("Drug name search is unavailable. Try again or paste the drug’s SMILES.") from error

    properties = payload.get("PropertyTable", {}).get("Properties", [])
    if len(properties) > 1:
        raise ValueError(f"More than one drug matched '{drug_name}'. Try a more specific name or paste its SMILES.")
    smiles = properties[0].get("SMILES") if properties else None
    if not smiles:
        raise FeatureUnavailableError(FEATURE_UNAVAILABLE_MESSAGE)
    return smiles


def _resolve_structure(value, label):
    value = value.strip()
    if Chem.MolFromSmiles(value) is not None:
        return value, False
    try:
        smiles = _lookup_pubchem_smiles(value)
    except FeatureUnavailableError:
        raise
    except ValueError as error:
        raise ValueError(f"{label}: {error}") from error
    if Chem.MolFromSmiles(smiles) is None:
        raise ValueError(f"{label}: Could not use this drug name. Try pasting its SMILES.")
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
        raise RuntimeError("The prediction model is unavailable. Please try again later.") from error
    return bundle


def predict(drug1_input, drug2_input, cell_line):
    bundle = load_model()
    cell_line = cell_line.strip()
    if cell_line not in bundle["supported_cell_lines"]:
        raise ValueError("Choose a cell line from the list.")
    original_drug1, original_drug2 = drug1_input.strip(), drug2_input.strip()
    drug1_smiles, drug1_resolved = _resolve_structure(original_drug1, "Drug 1")
    drug2_smiles, drug2_resolved = _resolve_structure(original_drug2, "Drug 2")
    pair1, pair2 = ordered_drugs(drug1_smiles, drug2_smiles)
    if any(drug not in bundle["supported_drugs"] for drug in (pair1, pair2)):
        raise FeatureUnavailableError(FEATURE_UNAVAILABLE_MESSAGE)

    row = pd.DataFrame({"pair1": [pair1], "pair2": [pair2], "cellline": [cell_line]})
    family_scores = []
    warnings = []
    final_family = bundle["final_family"]
    cell_encoding = bundle.get("cell_encoding") or bundle.get("config", {}).get("encoding", "onehot")
    for family in FAMILIES:
        entry = bundle["models"][family]
        cells = entry["cells"]
        if cell_encoding == "pca" and cell_line not in cells["lookup"]:
            warnings.append(f"{family} had no data about {cell_line} and used zeros in its place.")
        features = model_matrix(drug_matrix(row, family), row.cellline, cells)
        value = float(entry["model"].predict(features)[0])
        if not np.isfinite(value):
            raise RuntimeError("Could not get a prediction for these drugs. Try a different pair.")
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
    }
