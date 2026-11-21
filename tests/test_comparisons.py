import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile

from backend.api import comparisons, prediction
from backend.app import create_app
from backend.db_admin import backup_sqlite, migrate_sqlite
from backend.services import comparison_history
from backend.services.account_service import end_session
from backend.services.database import Database
from tests import test_accounts

BASE = "https://synergy.test"
RELEASE = "comparison-test-release"
SAVE_KEY = "comparison-test-key"
INPUTS = {"drug1": "C", "drug2": "CC", "cell_line": "test-cell"}


def infer(drug1, drug2, cell_line):
    score = -7.5 if drug1 == "C" else 0.0
    return {"score": score, "classification": "NOT A SYNERGISTIC REACTION", "model": "XGBoost",
            "feature_family": "DRS", "release_id": RELEASE, "drug1_smiles": drug1, "drug2_smiles": drug2,
            "drug1_resolved": False, "drug2_resolved": False, "cell_line": cell_line,
            "family_scores": [{"family": "DRS", "score": score}]}


def comparison_body(size=2):
    cards = []
    for label, drug1 in zip(("card-1", "card-3", "card-2"), ("C", "CC", "CCC")):
        inputs = INPUTS | {"drug1": drug1}
        cards.append(inputs | {"id": label, "result": infer(**inputs)})
    return {"release_id": RELEASE, "cards": cards[:size]}


class ComparisonScenarios:
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"SYNERGY_SECRET_KEY": test_accounts.TEST_SECRET,
                                                 "SYNERGY_PROXY_HOPS": "0", "RENDER": "false"}))
        self.model = self.enterContext(patch.object(comparison_history, "load_model", return_value={
            "release_id": RELEASE,
        }))
        self.inference = self.enterContext(patch.object(comparison_history, "predict", side_effect=infer))
        self.db = self.database()
        self.app = create_app(production=True, database=self.db)
        self.client = self.app.test_client()
        self.account = self.signup(self.client, "ComparisonUser")

    def signup(self, client, username):
        response = client.post("/api/signup", base_url=BASE, json={
            "username": username, "password": test_accounts.PASSWORD,
        })
        self.assertEqual(response.status_code, 201)
        return response.json["user"]["id"]

    def save(self, body=None, *, client=None, key=SAVE_KEY, headers=None):
        return (client or self.client).post("/api/comparisons", base_url=BASE,
                                            json=comparison_body() if body is None else body,
                                            headers={"Idempotency-Key": key} | (headers or {}))

    def saved(self, record_id=None, *, client=None, query="", headers=None):
        path = "/api/comparisons" + (f"/{record_id}" if record_id is not None else "")
        return (client or self.client).get(path + query, base_url=BASE, headers=headers)

    def test_saves_authoritative_group_replays_and_reopens_in_card_order(self):
        body = comparison_body(3)
        body["cards"][0]["result"]["family_scores"] = [{"score": 999}]
        response = self.save(body, headers={"X-Synergy-Account": self.account})
        self.assertEqual(response.status_code, 201)
        comparison = response.json["comparison"]
        self.assertEqual(comparison["release_id"], RELEASE)
        self.assertEqual(comparison["schema_version"], 1)
        self.assertTrue(comparison["created_at"].endswith("Z"))
        self.assertEqual([card["id"] for card in comparison["cards"]], ["card-1", "card-3", "card-2"])
        self.assertEqual(comparison["cards"][0]["result"], infer(**INPUTS))
        self.assertEqual(self.inference.call_count, 3)

        self.model.return_value = {"release_id": "new-deploy"}
        replay = self.save(body)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json, response.json)
        self.assertEqual(self.saved(comparison["id"]).json, response.json)
        listing = self.saved().json["comparisons"]
        self.assertEqual(len(listing), 1)
        self.assertNotIn("result", listing[0]["cards"][0])
        self.assertIsNone(self.saved().json["next_before"])
        self.assertEqual(self.inference.call_count, 3)
        self.assertEqual(self.client.get("/api/history", base_url=BASE).json["history"], [])

        body["cards"][0]["drug1"] = "changed"
        conflict = self.save(body)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json["code"], "request_conflict")

    def test_cross_account_and_cross_origin_requests_are_rejected(self):
        guest = self.app.test_client()
        self.assertEqual(self.save(client=guest).status_code, 401)
        self.assertEqual(self.saved(client=guest).status_code, 401)
        self.assertEqual(self.save(headers={"Origin": "https://another.test"}).status_code, 403)
        self.assertEqual(self.client.post("/api/comparisons", base_url=BASE).status_code, 415)
        comparison = self.save().json["comparison"]
        self.assertEqual(self.saved(comparison["id"], client=guest).status_code, 401)
        other = self.app.test_client()
        self.signup(other, "DifferentUser")
        self.assertEqual(self.saved(comparison["id"], client=other).status_code, 404)
        self.assertEqual(self.saved(client=other, query=f"?user_id={self.account}").json["comparisons"], [])
        for response in (self.saved(client=other, headers={"X-Synergy-Account": self.account}),
                         self.save(client=other, headers={"X-Synergy-Account": self.account})):
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json["code"], "session_changed")
        self.assertEqual(self.save(comparison_body() | {"user_id": self.account}, client=other).status_code, 201)
        self.assertEqual(len(self.saved().json["comparisons"]), 1)

    def test_guest_can_export_a_formatted_workbook_without_inference(self):
        guest = self.app.test_client()
        rows = [
            ["Combination 1", '=1+1', 'Café & "alpha"', "test-cell", -7.5,
             "Antagonistic Interaction", "NOT A SYNERGISTIC REACTION", "XGBoost", "DRS", RELEASE, "Prediction ready", None],
            ["Combination 2", "C", "CC", "test-cell", None, None, None, None, None, None, "Failed", "Retry later"],
        ]
        url = "/api/comparisons/export"
        response = guest.post(url, base_url=BASE, json={"rows": rows})
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment; filename=synergy-drs-comparison.xlsx", response.headers["Content-Disposition"])
        with ZipFile(BytesIO(response.data)) as archive:
            sheet = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
            self.assertIn("xl/styles.xml", archive.namelist())
        namespace = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        self.assertEqual(sheet.findtext(".//m:c[@r='B5']/m:v", namespaces=namespace), "-7.5")
        self.assertIsNone(sheet.find(".//m:c[@r='B6']/m:v", namespace))
        self.assertEqual(sheet.findtext(".//m:c[@r='E5']/m:is/m:t", namespaces=namespace), '=1+1')
        self.assertEqual(sheet.findtext(".//m:c[@r='F5']/m:is/m:t", namespaces=namespace), 'Café & "alpha"')
        self.assertIsNone(sheet.find(".//m:f", namespace))
        self.assertEqual(guest.post(url, base_url=BASE, json={"rows": rows[:1]}).status_code, 400)
        self.assertEqual(guest.post(url, base_url=BASE, json={"rows": rows},
                                    headers={"Origin": "https://another.test"}).status_code, 403)
        rows[0][4] = True
        self.assertEqual(guest.post(url, base_url=BASE, json={"rows": rows}).status_code, 400)
        self.inference.assert_not_called()
        self.assertEqual(self.saved().json["comparisons"], [])

    def test_rejects_invalid_groups_and_displayed_results(self):
        body = comparison_body()
        self.assertEqual(self.save(body, key="short").status_code, 400)
        self.assertEqual(self.save(body | {"cards": body["cards"][:1]}).status_code, 400)
        self.assertEqual(self.save(body | {"cards": body["cards"] * 2}).status_code, 400)
        self.assertEqual(self.save(body | {"cards": [body["cards"][0]] * 2}).status_code, 400)
        body["cards"][0]["drug1"] = ""
        self.assertEqual(self.save(body).status_code, 400)
        for value in (True, float("nan"), float("inf"), 10**400, "1"):
            body = comparison_body()
            body["cards"][1]["result"]["score"] = value
            self.assertEqual(self.save(body).status_code, 400)
        self.inference.assert_not_called()
        for field, value in (("score", 23), ("classification", "SYNERGISTIC REACTION"),
                             ("feature_family", "DS"), ("drug2_smiles", "C=C"), ("drug2_resolved", True)):
            body = comparison_body()
            body["cards"][1]["result"][field] = value
            rejected = self.save(body)
            self.assertEqual(rejected.status_code, 409)
            self.assertEqual(rejected.json["code"], "comparison_changed")
        self.assertEqual(self.saved().json["comparisons"], [])
        self.assertEqual(self.save().status_code, 201)

    def test_rejects_mixed_release_old_release_and_changes_during_verification(self):
        body = comparison_body()
        body["cards"][1]["result"]["release_id"] = "mixed-release"
        rejected = self.save(body)
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(rejected.json["code"], "release_changed")
        self.model.return_value = {"release_id": "new-release"}
        self.assertEqual(self.save().json["code"], "release_changed")
        self.inference.assert_not_called()

        self.model.return_value = {"release_id": RELEASE}
        results = [card["result"] for card in comparison_body()["cards"]]
        results[1]["release_id"] = "inference-release"
        self.inference.side_effect = results
        self.assertEqual(self.save().json["code"], "release_changed")
        self.assertEqual(self.saved().json["comparisons"], [])

    def test_saves_share_prediction_budget_and_replays_skip_it(self):
        with patch.object(prediction, "predict", side_effect=infer):
            guest = self.app.test_client()
            for _ in range(28):
                response = guest.post("/api/predict", base_url=BASE, json=INPUTS | {"save_history": False})
                self.assertEqual(response.status_code, 200)
            limited = self.save(comparison_body(3))
            self.assertEqual(limited.status_code, 429)
            self.assertGreater(int(limited.headers["Retry-After"]), 0)
            self.inference.assert_not_called()
            created = self.save()
            self.assertEqual(created.status_code, 201)
            self.assertEqual(guest.post("/api/predict", base_url=BASE, json=INPUTS).status_code, 429)
            self.assertEqual(self.save().json, created.json)
        self.assertEqual(self.inference.call_count, 2)

    def test_session_revocation_mid_save_prevents_commit(self):
        token = self.client.get_cookie("__Host-synergy_session", domain="synergy.test").value

        def revoke_then_predict(*inputs):
            end_session(self.db, token)
            return infer(*inputs)

        self.inference.side_effect = revoke_then_predict
        rejected = self.save()
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(rejected.json["code"], "session_changed")
        self.assertEqual(self.saved().status_code, 401)
        signed_in = self.client.post("/api/login", base_url=BASE, json={
            "username": "ComparisonUser", "password": test_accounts.PASSWORD,
        })
        self.assertEqual(signed_in.status_code, 200)
        self.assertEqual(self.saved().json["comparisons"], [])

    def test_concurrent_retries_commit_group_once(self):
        token = self.client.get_cookie("__Host-synergy_session", domain="synergy.test").value
        barrier = Barrier(2, timeout=10)
        lock = comparisons.save_lock

        def meet_then_lock(*args):
            barrier.wait()
            return lock(*args)

        def submit():
            client = self.app.test_client()
            client.set_cookie("__Host-synergy_session", token, domain="synergy.test")
            return self.save(client=client)

        with patch.object(comparisons, "save_lock", side_effect=meet_then_lock), ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(submit) for _ in range(2)]
            first, second = [job.result(timeout=15) for job in futures]
        self.assertEqual({first.status_code, second.status_code}, {200, 201})
        self.assertEqual(first.json, second.json)
        self.assertEqual(len(self.saved().json["comparisons"]), 1)
        self.assertEqual(self.inference.call_count, 2)

    def test_replay_checks_session_again_after_waiting_for_save_lock(self):
        self.assertEqual(self.save().status_code, 201)
        token = self.client.get_cookie("__Host-synergy_session", domain="synergy.test").value
        lock = comparisons.save_lock

        def revoke_before_lock(*args):
            end_session(self.db, token)
            return lock(*args)

        self.inference.reset_mock()
        with patch.object(comparisons, "save_lock", side_effect=revoke_before_lock):
            stale = self.save()
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json["code"], "session_changed")
        self.inference.assert_not_called()

    def test_comparison_pagination_and_oversized_id(self):
        self.assertEqual(self.saved(query="?before=-1").status_code, 400)
        self.assertEqual(self.saved(query="?before=" + str(2**63)).status_code, 400)
        self.assertEqual(self.saved(2**63).status_code, 404)
        with self.db.connect() as connection:
            for index in range(51):
                self.db.execute(connection, """INSERT INTO comparison_history
                    (user_id, schema_version, release_id, card_inputs_json, results_json, request_key, request_hash)
                    VALUES (?, 1, ?, ?, '[]', ?, 'test')""",
                                (self.account, RELEASE, json.dumps([]), f"test-key-{index}"))
        first = self.saved().json
        self.assertEqual(len(first["comparisons"]), 50)
        next_page = self.saved(query="?before=" + first["next_before"]).json
        self.assertEqual(len(next_page["comparisons"]), 1)
        self.assertLess(int(next_page["comparisons"][0]["id"]), int(first["comparisons"][-1]["id"]))
        self.assertIsNone(next_page["next_before"])


class SQLiteComparisons(ComparisonScenarios, unittest.TestCase):
    def database(self):
        return test_accounts.SQLiteAccounts.database(self)

    def test_legacy_database_upgrades_and_backup_preserves_saved_groups(self):
        source = self.db.path.with_name("legacy.sqlite3")
        backup = self.db.path.with_name("verified-backup.sqlite3")
        test_accounts.seed_legacy(source)
        upgraded = create_app(production=True, database=Database(path=source)).test_client()
        credentials = {"username": "Legacy.User", "password": test_accounts.OLD_PASSWORD}
        self.assertEqual(upgraded.post("/api/login", base_url=BASE, json=credentials).status_code, 200)
        self.assertEqual(self.saved(client=upgraded).json["comparisons"], [])
        created = self.save(client=upgraded)
        self.assertEqual(created.status_code, 201)
        backup_sqlite(source, backup)
        restored = create_app(production=True, database=Database(path=backup)).test_client()
        restored.post("/api/login", base_url=BASE, json=credentials)
        self.assertEqual(self.saved(created.json["comparison"]["id"], client=restored).json, created.json)
        history = restored.get("/api/history", base_url=BASE).json["history"]
        self.assertEqual([row["id"] for row in history], [28])

    def test_backup_rejects_an_incomplete_comparison_table(self):
        source = self.db.path.with_name("incomplete-comparisons.sqlite3")
        backup = self.db.path.with_name("rejected-backup.sqlite3")
        test_accounts.seed_legacy(source)
        with Database(path=source).connect() as connection:
            connection.execute("CREATE TABLE comparison_history (id INTEGER PRIMARY KEY)")
        original = source.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "unsupported saved comparison table"):
            backup_sqlite(source, backup)
        self.assertEqual(source.read_bytes(), original)
        self.assertFalse(backup.exists())


@unittest.skipUnless(os.environ.get("SYNERGY_TEST_POSTGRES_URL"), "No disposable PostgreSQL test server configured")
class PostgresComparisons(ComparisonScenarios, unittest.TestCase):
    def database(self):
        return test_accounts.PostgresAccounts.database(self)

    def test_sqlite_migration_preserves_saved_results_and_retry_keys(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source = directory / "accounts.sqlite3"
        backup = directory / "backup.sqlite3"
        local = Database(path=source)
        sqlite = create_app(production=True, database=local).test_client()
        self.signup(sqlite, "MigrationUser")
        created = self.save(client=sqlite)
        # SQLite may have deleted comparisons with higher IDs. Keep the ID sequence above those rows.
        with local.connect() as connection:
            connection.execute("UPDATE sqlite_sequence SET seq = 42 WHERE name = 'comparison_history'")
        backup_sqlite(source, backup)
        destination = self.database()
        counts = migrate_sqlite(backup, destination)
        self.assertEqual(counts, {"users": 1, "prediction_history": 0, "comparison_history": 1})
        restored = create_app(production=True, database=destination).test_client()
        response = restored.post("/api/login", base_url=BASE, json={
            "username": "MigrationUser", "password": test_accounts.PASSWORD,
        })
        self.assertEqual(response.status_code, 200)
        record_id = created.json["comparison"]["id"]
        self.assertEqual(self.saved(record_id, client=restored).json, created.json)
        replay = self.save(client=restored)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json, created.json)
        new = self.save(client=restored, key="second-test-save-key")
        self.assertEqual(int(new.json["comparison"]["id"]), 43)


if __name__ == "__main__":
    unittest.main()
