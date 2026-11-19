"""Smoke-test the packaged release through the production Flask routes."""

import math
import tempfile
from pathlib import Path

from .app import create_app
from .services.database import Database
from .services.prediction_service import load_model


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def main():
    with tempfile.TemporaryDirectory() as directory:
        app = create_app(production=False, database=Database(path=Path(directory) / "smoke.sqlite3"))
        verify(app)


def verify(app):
    with app.test_client() as client:
        for route in ("/", "/script.js", "/style.css", "/assets/fonts/fonts.css"):
            check(client.get(route).status_code == 200, f"{route} did not load")
        health = client.get("/healthz")
        options = client.get("/api/options")
        dashboard = client.get("/api/dashboard")
        for response in (health, options, dashboard):
            check(response.status_code == 200, response.get_data(as_text=True))
        release_id = health.json["release_id"]
        check(dashboard.json["report"]["release_id"] == release_id, "Dashboard release mismatch")
        check(all(entry["model"].get_params()["device"] == "cpu"
                  for entry in load_model()["models"].values()), "Inference must use the CPU")

        families = {"Structure", "DS", "DRS"}
        report = dashboard.json["report"]
        primary = [row for row in report["metrics"]
                   if row["dataset"] == "DrugComb" and row["model"] == "XGBoost"]
        check({row["feature_family"] for row in primary} == families
              and all(row["fold_count"] == 50 for row in primary), "Incomplete primary metrics")
        check(report["final_family"] == options.json["final_model"] == "DRS", "DRS must be the serving default")
        for category in ("synergistic", "not_synergistic"):
            sample = options.json["recommendations"][category][0]
            payload = {name: sample[name] for name in ("drug1", "drug2", "cell_line")}
            first = client.post("/api/predict", json=payload)
            reverse = client.post("/api/predict", json=payload | {
                "drug1": payload["drug2"], "drug2": payload["drug1"],
            })
            check(first.status_code == reverse.status_code == 200, "A supported prediction failed")
            check(first.json["release_id"] == release_id, "Prediction release mismatch")
            scores = first.json["family_scores"]
            check(scores == reverse.json["family_scores"], "Drug order affected prediction")
            check({row["family"] for row in scores} == families and
                  all(math.isfinite(row["score"]) for row in scores), "Invalid family scores")
            selected = [row for row in scores if row["final"]]
            check(len(selected) == 1 and selected[0]["family"] == report["final_family"]
                  and selected[0]["score"] == first.json["score"], "Selected score mismatch")
        for invalid in ([], {}, payload | {"cell_line": "unsupported"}, payload | {"drug1": "CC"}):
            check(client.post("/api/predict", json=invalid).status_code == 400,
                  "Invalid input did not produce HTTP 400")
        ranking = client.post("/api/rank-combinations", json={"cell_line": payload["cell_line"], "limit": 10})
        check(ranking.status_code == 200 and len(ranking.json.get("results", [])) == 10,
              f"Research rankings failed: HTTP {ranking.status_code}, {ranking.json.get('error', 'invalid result count')}")
    print(f"Verified release {release_id}: homepage, dashboard, options, and production predictions")


if __name__ == "__main__":
    main()
