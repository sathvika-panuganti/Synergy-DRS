"""Options, recorded combination examples, and the evaluation report for the UI."""
from pathlib import Path
from functools import lru_cache
import json

from .prediction_service import load_model
from .research_features import SYNERGY_THRESHOLD

ROOT = Path(__file__).resolve().parents[2]
DRUG_NAMES_FILE = ROOT / "datasets" / "metadata" / "drug_names.json"
REPORT_FILE = ROOT / "frontend" / "data" / "model_report.json"

EXAMPLES_PER_GROUP = 24
SUGGESTION_LIMIT = 60


@lru_cache(maxsize=1)
def _drug_names():
    """Optional SMILES -> common drug name map, used only for display labels."""
    if not DRUG_NAMES_FILE.exists():
        return {}
    try:
        with DRUG_NAMES_FILE.open(encoding="utf-8") as stream:
            data = json.load(stream)
    except (OSError, json.JSONDecodeError):
        return {}
    return {str(key): str(value) for key, value in data.items() if value}


def drug_label(smiles):
    """Return the local display name or the canonical SMILES."""
    return _drug_names().get(smiles, smiles)


@lru_cache(maxsize=1)
def get_options():
    """Cell lines, drug suggestions, and recorded examples for the serving cohort."""
    bundle = load_model()

    names = _drug_names()
    supported_cells = set(bundle.get("supported_cell_lines", []))
    rows, best_for_drug = [], {}
    for (drug1, drug2, cell_line), observed in bundle.get("observed_scores", {}).items():
        if not drug1 or not drug2 or not cell_line or cell_line not in supported_cells:
            continue
        score = float(observed["score"])
        rows.append({
            "drug1": drug1, "drug2": drug2, "cell_line": cell_line, "score": score,
            "drug1_label": names.get(drug1, ""), "drug2_label": names.get(drug2, ""),
        })
        for drug in (drug1, drug2):
            if drug not in best_for_drug or score > best_for_drug[drug]["score"]:
                best_for_drug[drug] = {"name": drug, "label": names.get(drug, ""), "score": score}

    synergistic = sorted((row for row in rows if row["score"] > SYNERGY_THRESHOLD),
                         key=lambda row: row["score"], reverse=True)[:EXAMPLES_PER_GROUP]
    not_synergistic = sorted((row for row in rows if row["score"] <= SYNERGY_THRESHOLD),
                             key=lambda row: row["score"])[:EXAMPLES_PER_GROUP]

    # Recorded scores decide which group an example belongs to, but they are not
    # published: the UI shows only the combination, so nothing competes with the
    # model's own predicted score.
    def example(row, classification):
        return {key: value for key, value in row.items() if key != "score"} | {
            "classification": classification}

    suggestions = [{"name": item["name"], "label": item["label"]}
                   for item in sorted(best_for_drug.values(), key=lambda item: item["score"],
                                      reverse=True)[:SUGGESTION_LIMIT]]
    return {
        "cell_lines": sorted(supported_cells),
        "suggestions": suggestions,
        "recommendations": {
            "synergistic": [example(row, "SYNERGISTIC") for row in synergistic],
            "not_synergistic": [example(row, "NOT SYNERGISTIC") for row in not_synergistic],
        },
        "example_pool_size": len(rows),
        "final_model": bundle.get("final_family", ""),
    }


@lru_cache(maxsize=1)
def get_dashboard_data():
    """Return the held-out evaluation shipped with the current model release."""
    try:
        report = json.loads(REPORT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise RuntimeError("The evaluation report is unavailable.") from error
    if report.get("release_id") != load_model()["release_id"]:
        raise RuntimeError("The evaluation report does not match the installed model release.")
    return {"evaluation": {"protocol": report["protocol"]}, "metrics": [], "report": report}
