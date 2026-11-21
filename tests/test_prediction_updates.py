"""Feature availability and account-scoped history management regressions."""

import io
import json
import math
import os
import tempfile
import unittest
from itertools import combinations
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import pandas as pd

from backend.api import prediction as prediction_api
from backend.app import create_app
from backend.services import combination_service, prediction_service, research_features
from backend.services.account_service import end_session
from backend.services.database import Database


BASE_URL = "https://synergy.test"
PASSWORD = "a long test passphrase"
PAYLOAD = {
    "drug1": "C#Cc1cccc(Nc2ncnc3cc(OCCOC)c(OCCOC)cc23)c1",
    "drug2": "Cn1cncc1C(N)(c1ccc(Cl)cc1)c1ccc2c(c1)c(-c1cccc(Cl)c1)cc(=O)n2C",
    "cell_line": "ACH-000987",
}


class PredictionUpdates(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "SYNERGY_SECRET_KEY": "testing-only-prediction-updates-" * 3,
            "SYNERGY_PROXY_HOPS": "0", "RENDER": "false",
        }))
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Database(path=Path(directory) / "updates.sqlite3")
        self.app = create_app(production=True, database=self.db)
        self.client = self.app.test_client()

    def post(self, path, body, *, client=None, headers=None):
        return (client or self.client).post(
            "/api/" + path, json=body, base_url=BASE_URL, headers=headers or {})

    def signup(self, username="Alice", client=None):
        response = self.post("signup", {"username": username, "password": PASSWORD}, client=client)
        self.assertEqual(response.status_code, 201)
        return response.json["user"]

    def history(self, client=None):
        return (client or self.client).get("/api/history", base_url=BASE_URL).json["history"]

    def test_eight_character_password_boundary_for_signup_and_login(self):
        rejected = self.post("signup", {"username": "Boundary", "password": "1234567"})
        self.assertEqual(rejected.status_code, 400)
        self.assertIn("8", rejected.json["error"])
        accepted = self.post("signup", {"username": "Boundary", "password": "12345678"})
        self.assertEqual(accepted.status_code, 201, accepted.json)
        self.assertEqual(self.post("logout", {}).status_code, 200)
        self.assertEqual(self.post("login", {"username": "Boundary", "password": "1234567"}).status_code, 401)
        logged_in = self.post("login", {"username": "Boundary", "password": "12345678"})
        self.assertEqual(logged_in.status_code, 200, logged_in.json)
        self.assertEqual(logged_in.json["user"]["id"], accepted.json["user"]["id"])

    def test_missing_drug_features_have_a_specific_error_and_no_history(self):
        self.signup()
        response = self.post("predict", PAYLOAD | {"drug1": "CC"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json["code"], "missing_features")
        self.assertNotIn("score", response.json)
        self.assertEqual(self.history(), [])

    def test_comparison_prediction_uses_existing_model_and_skips_history(self):
        user = self.signup()
        headers = {"X-Synergy-Account": user["id"], "Idempotency-Key": "comparison-card-key"}
        preview = self.post("predict", PAYLOAD | {"save_history": False}, headers=headers)
        self.assertEqual(preview.status_code, 200, preview.json)
        self.assertEqual(self.history(), [])
        saved = self.post("predict", PAYLOAD, headers=headers)
        self.assertEqual(saved.json, preview.json)
        self.assertEqual(len(self.history()), 1)
        new_score = preview.json | {"score": 1.25}
        with patch.object(prediction_api, "predict", return_value=new_score) as infer:
            compare = self.post("predict", PAYLOAD | {"save_history": False}, headers=headers)
            self.assertEqual(compare.json, new_score)
            replay = self.post("predict", PAYLOAD | {"save_history": True}, headers=headers)
            self.assertEqual(replay.json, saved.json)
            infer.assert_called_once()
        self.assertEqual(len(self.history()), 1)

    def test_history_option_is_boolean_and_preserves_account_guards(self):
        guest = {"X-Synergy-Account": "guest"}
        payload = PAYLOAD | {"save_history": False}
        self.assertEqual(self.post("predict", payload, headers=guest).status_code, 200)
        self.assertEqual(self.post("predict", PAYLOAD, headers=guest).status_code, 409)
        user = self.signup()
        self.assertEqual(self.post("predict", payload, headers=guest).json["code"], "session_changed")
        for value in (None, "false", 0, 1, [], {}):
            with self.subTest(value=value):
                response = self.post("predict", PAYLOAD | {"save_history": value})
                self.assertEqual(response.status_code, 400)
                self.assertIn("save_history", response.json["error"])
        forbidden = self.post("predict", payload, headers={"Origin": "https://other.test"})
        self.assertEqual(forbidden.status_code, 403)
        # A logout during inference invalidates the original comparison request.
        token = self.client.get_cookie(self.app.config["ACCOUNT_COOKIE"], domain="synergy.test").value

        def revoked(*inputs):
            end_session(self.db, token)
            return prediction_service.predict(*inputs)

        with patch.object(prediction_api, "predict", side_effect=revoked):
            changed = self.post("predict", payload, headers={"X-Synergy-Account": user["id"]})
        self.assertEqual(changed.status_code, 409, changed.json)
        self.assertEqual(changed.json["code"], "session_changed")
        self.post("login", {"username": "Alice", "password": PASSWORD})
        self.assertEqual(self.history(), [])

    def test_feature_lookup_raises_typed_error_for_absent_required_vector(self):
        error_type = research_features.FeatureUnavailableError
        self.assertTrue(issubclass(error_type, ValueError))
        rows = pd.DataFrame({"pair1": ["CC"], "pair2": [PAYLOAD["drug2"]]})
        with self.assertRaises(error_type):
            research_features.drug_matrix(rows, "DRS")

    def test_supported_unseen_combination_still_gets_a_real_prediction(self):
        bundle = prediction_service.load_model()
        observed = combination_service._observed_combinations(
            frozenset(bundle["supported_drugs"]), frozenset(bundle["supported_cell_lines"]))
        self.assertTrue(observed, "The source-data observation index must not be empty")
        cell = PAYLOAD["cell_line"]
        first, second = next(
            (a, b) for a, b in combinations(sorted(bundle["supported_drugs"]), 2)
            if (a, b, cell) not in observed
        )
        self.assertNotIn((first, second, cell), observed)
        response = self.post("predict", {"drug1": first, "drug2": second, "cell_line": cell})
        self.assertEqual(response.status_code, 200, response.json)
        self.assertTrue(math.isfinite(response.json["score"]))
        self.assertEqual(response.json["release_id"], bundle["release_id"])
        self.assertEqual(response.json["feature_family"], "DRS")

    def test_validation_lookup_outage_and_missing_features_remain_distinct(self):
        self.signup()
        invalid = self.post("predict", PAYLOAD | {"cell_line": "not-a-cell"})
        self.assertEqual(invalid.status_code, 400)
        self.assertNotEqual(invalid.json.get("code"), "missing_features")
        with patch.object(prediction_api, "predict", side_effect=RuntimeError("Drug name search is unavailable.")):
            outage = self.post("predict", PAYLOAD)
        self.assertEqual(outage.status_code, 503)
        self.assertNotEqual(outage.json.get("code"), "missing_features")
        with patch.object(prediction_api, "predict", side_effect=ValueError("More than one drug matched.")):
            ambiguous = self.post("predict", PAYLOAD)
        self.assertEqual(ambiguous.status_code, 400)
        self.assertNotEqual(ambiguous.json.get("code"), "missing_features")
        self.assertEqual(self.history(), [])

    def test_unknown_names_and_empty_pubchem_structures_report_missing_features(self):
        self.signup()
        self.addCleanup(prediction_service._lookup_pubchem_smiles.cache_clear)
        cases = (
            ("not_found", HTTPError("https://pubchem.test", 404, "Not found", {}, None)),
            ("no_properties", {"PropertyTable": {"Properties": []}}),
            ("no_smiles", {"PropertyTable": {"Properties": [{}]}}),
            ("empty_smiles", {"PropertyTable": {"Properties": [{"SMILES": ""}]}}),
        )
        for name, outcome in cases:
            with self.subTest(name=name):
                prediction_service._lookup_pubchem_smiles.cache_clear()
                options = ({"side_effect": outcome} if isinstance(outcome, Exception) else
                           {"return_value": io.BytesIO(json.dumps(outcome).encode("utf-8"))})
                with patch.object(prediction_service, "urlopen", **options) as lookup:
                    response = self.post("predict", PAYLOAD | {"drug1": "unknown-test-drug-name"})
                lookup.assert_called_once()
                self.assertEqual(response.status_code, 400, response.json)
                self.assertEqual(response.json["code"], "missing_features")
                self.assertIn("biological features", response.json["error"])
                self.assertNotIn("score", response.json)
                self.assertEqual(self.history(), [])

    def test_pubchem_transport_failures_remain_service_errors(self):
        self.signup()
        self.addCleanup(prediction_service._lookup_pubchem_smiles.cache_clear)
        cases = (
            HTTPError("https://pubchem.test", 503, "Unavailable", {}, None),
            URLError("No network connection"),
            TimeoutError("Timed out"),
            OSError("Connection failed"),
        )
        for error in cases:
            with self.subTest(error=type(error).__name__):
                prediction_service._lookup_pubchem_smiles.cache_clear()
                with patch.object(prediction_service, "urlopen", side_effect=error) as lookup:
                    response = self.post("predict", PAYLOAD | {"drug1": "network-failure-test-drug"})
                lookup.assert_called_once()
                self.assertEqual(response.status_code, 503, response.json)
                self.assertNotEqual(response.json.get("code"), "missing_features")
                self.assertIn("Drug name search is unavailable", response.json["error"])
                self.assertNotIn("score", response.json)
                self.assertEqual(self.history(), [])

    def test_ambiguous_pubchem_names_remain_validation_errors(self):
        self.signup()
        self.addCleanup(prediction_service._lookup_pubchem_smiles.cache_clear)
        prediction_service._lookup_pubchem_smiles.cache_clear()
        payload = {"PropertyTable": {"Properties": [{"SMILES": "CC"}, {"SMILES": "CCC"}]}}
        with patch.object(prediction_service, "urlopen", return_value=io.BytesIO(json.dumps(payload).encode())):
            response = self.post("predict", PAYLOAD | {"drug1": "ambiguous-test-drug"})
        self.assertEqual(response.status_code, 400, response.json)
        self.assertNotEqual(response.json.get("code"), "missing_features")
        self.assertIn("Drug 1: More than one drug matched", response.json["error"])
        self.assertNotIn("score", response.json)
        self.assertEqual(self.history(), [])

    def test_delete_and_clear_are_scoped_to_current_account(self):
        alice = self.signup()
        bob_client = self.app.test_client()
        bob = self.signup("Bob", bob_client)
        self.assertNotEqual(alice["id"], bob["id"])
        for client in (self.client, self.client, bob_client):
            self.assertEqual(self.post("predict", PAYLOAD, client=client).status_code, 200)
        alice_history, bob_history = self.history(), self.history(bob_client)
        self.assertEqual(len(alice_history), 2)
        self.assertEqual(len(bob_history), 1)
        # Another account's ID cannot cause deletion, regardless of response wording/status.
        self.post("history/delete", {"id": bob_history[0]["id"]},
                  headers={"X-Synergy-Account": alice["id"]})
        self.assertEqual(self.history(bob_client), bob_history)
        self.assertEqual(self.history(), alice_history)
        deleted = self.post("history/delete", {"id": alice_history[0]["id"]},
                            headers={"X-Synergy-Account": alice["id"]})
        self.assertEqual(deleted.status_code, 200, deleted.json)
        self.assertEqual([record["id"] for record in self.history()], [alice_history[1]["id"]])
        cleared = self.post("history/clear", {}, headers={"X-Synergy-Account": alice["id"]})
        self.assertEqual(cleared.status_code, 200, cleared.json)
        self.assertEqual(self.history(), [])
        self.assertEqual(self.history(bob_client), bob_history)
        self.assertEqual(self.post("history/clear", {}).status_code, 200)

    def test_history_mutations_require_auth_and_reject_changed_sessions(self):
        for path, body in (("history/delete", {"id": 1}), ("history/clear", {})):
            with self.subTest(path=path, session="guest"):
                self.assertEqual(self.post(path, body).status_code, 401)
        self.signup()
        self.assertEqual(self.post("predict", PAYLOAD).status_code, 200)
        before = self.history()
        for path, body in (("history/delete", {"id": before[0]["id"]}), ("history/clear", {})):
            with self.subTest(path=path, session="changed"):
                response = self.post(path, body, headers={"X-Synergy-Account": "999999"})
                self.assertEqual(response.status_code, 409)
        self.assertEqual(self.history(), before)

    def test_history_delete_validates_ids_and_retains_origin_and_json_checks(self):
        self.signup()
        self.assertEqual(self.post("predict", PAYLOAD).status_code, 200)
        before = self.history()
        for value in (None, True, False, 0, -1, 1.5, "1", [], {}, 2**63):
            with self.subTest(value=value):
                response = self.post("history/delete", {"id": value})
                self.assertEqual(response.status_code, 400)
        self.assertEqual(self.post("history/delete", {}).status_code, 400)
        for path, body in (("history/delete", {"id": before[0]["id"]}), ("history/clear", {})):
            with self.subTest(path=path):
                response = self.post(path, body, headers={"Origin": "https://other.test"})
                self.assertEqual(response.status_code, 403)
                response = self.client.post("/api/" + path, base_url=BASE_URL)
                self.assertEqual(response.status_code, 415)
        self.assertEqual(self.history(), before)


if __name__ == "__main__":
    unittest.main()
