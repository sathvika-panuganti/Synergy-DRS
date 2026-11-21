import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4

import psycopg
from psycopg import sql
from werkzeug.security import generate_password_hash

from backend.api import prediction
from backend.app import create_app
from backend.db_admin import backup_sqlite, migrate_sqlite
from backend.services.database import Database

PASSWORD = "a long test passphrase"
OLD_PASSWORD = "old pass"
TEST_SECRET = "testing-only-key-" * 4
RETRY_KEY = "a-retry-key-for-tests"
PAYLOAD = {
    "drug1": "C#Cc1cccc(Nc2ncnc3cc(OCCOC)c(OCCOC)cc23)c1",
    "drug2": "Cn1cncc1C(N)(c1ccc(Cl)cc1)c1ccc2c(c1)c(-c1cccc(Cl)c1)cc(=O)n2C",
    "cell_line": "ACH-000987",
}


def seed_legacy(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
            );
            CREATE TABLE prediction_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                drug1 TEXT NOT NULL, drug2 TEXT NOT NULL, cell_line TEXT NOT NULL,
                score REAL NOT NULL, classification TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
            );
        """)
        db.execute("INSERT INTO users VALUES (12, 'Legacy.User', ?, '2025-01-01T00:00:00Z')",
                   (generate_password_hash(OLD_PASSWORD, method="scrypt"),))
        db.execute("""INSERT INTO prediction_history VALUES
            (28, 12, 'old drug A', 'old drug B', 'ACH-000987', 15.2, 'SYNERGISTIC REACTION',
             '2025-01-02T00:00:00Z')""")


class AccountScenarios:
    def setUp(self):
        env = patch.dict(os.environ, {"SYNERGY_SECRET_KEY": TEST_SECRET, "SYNERGY_PROXY_HOPS": "0",
                                      "RENDER": "false"})
        env.start()
        self.addCleanup(env.stop)
        self.db = self.database()
        self.app = create_app(production=True, database=self.db)
        self.client = self.app.test_client()
        self.cookie = "__Host-synergy_session"

    def signup(self, username="Alice", client=None, password=PASSWORD):
        return (client or self.client).post("/api/signup", json={"username": username, "password": password},
                                           base_url="https://synergy.test")

    def login(self, username="Alice", password=PASSWORD, client=None):
        return (client or self.client).post("/api/login", json={"username": username, "password": password},
                                           base_url="https://synergy.test")

    def history(self, client=None, query=""):
        return (client or self.client).get("/api/history" + query, base_url="https://synergy.test")

    def predict(self, client=None, *, body=PAYLOAD, key=RETRY_KEY, headers=None):
        return (client or self.client).post("/api/predict", json=body, base_url="https://synergy.test",
                                           headers={"Idempotency-Key": key} | (headers or {}))

    def test_signup_login_cookie_and_logout_revocation(self):
        self.assertEqual(self.signup(password="short7!").status_code, 400)
        signed_in = self.signup()
        self.assertEqual(signed_in.status_code, 201)
        for flag in ("Secure", "HttpOnly", "SameSite=Lax", "Path=/", "Max-Age=604800"):
            self.assertIn(flag, signed_in.headers["Set-Cookie"])
        self.assertEqual(self.signup("aLiCe").status_code, 409)
        with self.db.connect() as db:
            stored = db.execute("SELECT password_hash FROM users").fetchone()["password_hash"]
        self.assertTrue(stored.startswith("scrypt:"))
        self.assertNotIn(PASSWORD, stored)
        copied = self.client.get_cookie(self.cookie, domain="synergy.test").value
        logout = self.client.post("/api/logout", json={}, base_url="https://synergy.test")
        self.assertEqual(logout.status_code, 200)
        self.assertEqual(self.history().status_code, 401)
        stolen = self.app.test_client()
        stolen.set_cookie(self.cookie, copied, domain="synergy.test")
        self.assertEqual(self.history(stolen).status_code, 401)
        self.assertEqual(self.login(password="a wrong long passphrase").status_code, 401)
        self.assertEqual(self.login("aLiCe").status_code, 200)

    def test_beginner_guide_is_remembered_per_account(self):
        base_url = "https://synergy.test"
        guide = "/api/account/beginner-guide"
        self.assertEqual(self.client.post(guide, json={}, base_url=base_url).status_code, 401)
        first = self.signup()
        self.assertTrue(first.json["show_beginner_guide"])
        user_id = first.json["user"]["id"]
        self.assertTrue(self.login().json["show_beginner_guide"])
        wrong_account = self.client.post(guide, json={}, base_url=base_url,
                                         headers={"X-Synergy-Account": "0"})
        self.assertEqual(wrong_account.status_code, 409)
        for _ in range(2):
            saved = self.client.post(guide, json={}, base_url=base_url, headers={"X-Synergy-Account": user_id})
            self.assertEqual(saved.status_code, 200)
        self.assertFalse(self.login(client=self.app.test_client()).json["show_beginner_guide"])
        self.assertTrue(self.signup("Bob").json["show_beginner_guide"])

    def test_guest_signed_in_retries_history_privacy_and_restart(self):
        self.assertEqual(self.history().status_code, 401)
        guest = self.predict()
        self.assertEqual(guest.status_code, 200)
        self.assertAlmostEqual(guest.json["score"], 57.3899, places=3)
        self.assertEqual(guest.json["release_id"], "2a109be41377b362")
        user = self.signup().json["user"]
        self.assertEqual(self.history().json["history"], [])
        success = self.predict()
        self.assertEqual(success.status_code, 200)
        self.assertEqual(success.json, guest.json)
        self.assertEqual(self.predict().json, success.json)
        self.assertEqual(self.predict(body=PAYLOAD | {"cell_line": "different"}).status_code, 409)
        self.assertEqual(self.predict(body=PAYLOAD | {"cell_line": "different"},
                                      key="failing-request-key").status_code, 400)
        self.assertEqual(self.predict(headers={"X-Synergy-Account": "999"}).status_code, 409)
        history = self.history().json["history"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["selected_model"], success.json["selected_model"])
        self.assertEqual(history[0]["release_id"], success.json["release_id"])
        self.assertTrue(history[0]["created_at"].endswith("Z"))
        bob = self.app.test_client()
        self.assertEqual(self.signup("Bob", bob).status_code, 201)
        self.assertEqual(self.history(bob, "?user_id=" + user["id"]).json["history"], [])
        self.assertEqual(bob.get("/api/history", base_url="https://synergy.test",
                                 headers={"X-Synergy-Account": user["id"]}).status_code, 409)
        self.assertEqual(self.predict(bob).status_code, 200)
        self.assertEqual(len(self.history(bob).json["history"]), 1)
        self.assertEqual(self.client.post("/api/logout", json={}, base_url="https://synergy.test").status_code, 200)
        self.assertEqual(self.history().status_code, 401)
        restarted = create_app(production=True, database=self.db).test_client()
        self.assertEqual(self.login(client=restarted).status_code, 200)
        self.assertEqual(self.history(restarted).json["history"], history)

    def test_concurrent_retry_only_writes_one_row(self):
        self.assertEqual(self.signup().status_code, 201)
        token = self.client.get_cookie(self.cookie, domain="synergy.test").value
        barrier = Barrier(2, timeout=15)
        infer = prediction.predict

        def run_prediction(*inputs):
            barrier.wait()
            return infer(*inputs)

        def submit():
            client = self.app.test_client()
            client.set_cookie(self.cookie, token, domain="synergy.test")
            return self.predict(client)

        with patch.object(prediction, "predict", side_effect=run_prediction), ThreadPoolExecutor(2) as pool:
            first, second = [future.result(timeout=25) for future in [pool.submit(submit), pool.submit(submit)]]
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json, second.json)
        self.assertEqual(len(self.history().json["history"]), 1)

    def test_cross_origin_and_non_json_writes_are_rejected(self):
        self.assertEqual(self.signup().status_code, 201)
        rejected = self.client.post("/api/logout", json={}, base_url="https://synergy.test",
                                    headers={"Origin": "https://other.test"})
        self.assertEqual(rejected.status_code, 403)
        self.assertNotIn("Access-Control-Allow-Origin", rejected.headers)
        self.assertEqual(self.client.post("/api/logout", base_url="https://synergy.test").status_code, 415)
        self.assertEqual(self.history().status_code, 200)

    def test_throttle_shared_by_different_app_instances(self):
        self.assertEqual(self.signup().status_code, 201)
        for i in range(8):
            self.assertEqual(self.login("Alice" if i % 2 else "ALICE", "wrong passphrase").status_code, 401)
        other = create_app(production=True, database=self.db).test_client()
        blocked = other.post("/api/login", json={"username": "Alice", "password": PASSWORD},
                             base_url="https://synergy.test", environ_overrides={"REMOTE_ADDR": "198.51.100.2"})
        self.assertEqual(blocked.status_code, 429)
        self.assertGreater(int(blocked.headers["Retry-After"]), 0)
        self.assertEqual(self.signup("Bob").status_code, 201)
        for _ in range(4):
            self.assertEqual(self.signup("Bob").status_code, 409)
        self.assertEqual(self.signup("Carol").status_code, 429)

    def test_health_and_database_failure(self):
        ok = self.client.get("/health", base_url="https://synergy.test")
        self.assertEqual(ok.status_code, 200)
        self.assertIn("max-age", ok.headers["Strict-Transport-Security"])
        with patch.object(self.db, "ping", side_effect=sqlite3.OperationalError("private connection info")):
            with self.assertLogs("backend.app", level="ERROR") as messages:
                unavailable = self.client.get("/health")
            self.assertEqual(unavailable.status_code, 503)
            self.assertNotIn("private connection info", unavailable.get_data(as_text=True))
            self.assertNotIn("private connection info", " ".join(messages.output))

    def test_history_paging_stays_scoped_to_account(self):
        alice = int(self.signup().json["user"]["id"])
        bob = int(self.signup("Bob", self.app.test_client()).json["user"]["id"])
        with self.db.connect() as db:
            for owner in [alice] * 51 + [bob] * 3:
                self.db.execute(db, """INSERT INTO prediction_history
                    (user_id, drug1, drug2, cell_line, score, classification)
                    VALUES (?, 'A', 'B', 'cell', 1.0, 'test')""", (owner,))
        first = self.history().json
        self.assertEqual(len(first["history"]), 50)
        second = self.history(query="?before=" + first["next_before"]).json
        self.assertEqual(len(second["history"]), 1)
        self.assertLess(second["history"][0]["id"], first["history"][-1]["id"])
        self.assertIsNone(second["next_before"])


class SQLiteAccounts(AccountScenarios, unittest.TestCase):
    def database(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        return Database(path=Path(directory) / "db.sqlite3")

    def test_legacy_schema_is_upgraded_without_changing_existing_records(self):
        legacy = self.db.path.with_name("legacy.sqlite3")
        seed_legacy(legacy)
        backup = legacy.with_name("backup.sqlite3")
        backup_sqlite(legacy, backup)
        with self.assertRaises(FileExistsError):
            backup_sqlite(legacy, backup)
        app = create_app(production=False, database=Database(path=legacy))
        client = app.test_client()
        self.assertEqual(self.login("legacy.user", OLD_PASSWORD, client).status_code, 200)
        record, = self.history(client).json["history"]
        self.assertEqual(record["id"], 28)
        self.assertEqual(record["created_at"], "2025-01-02T00:00:00Z")
        self.assertIsNone(record["selected_model"])
        self.assertEqual(self.predict(client).status_code, 200)
        self.assertEqual(len(self.history(client).json["history"]), 2)
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM prediction_history").fetchone()[0], 1)

    def test_production_refuses_unmounted_storage_and_insecure_database(self):
        with patch.dict(os.environ, {"SYNERGY_DATABASE_PATH": str(self.db.path),
                                     "SYNERGY_PERSISTENT_DIR": str(self.db.path.parent)}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "persistent volume"):
                Database.from_env(production=True)
        with patch.dict(os.environ, {"DATABASE_URL": "postgresql://db/test?sslmode=disable"}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "TLS"):
                Database.from_env(production=True)
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "SYNERGY_SECRET_KEY"):
                create_app(production=True)


@unittest.skipUnless(os.environ.get("SYNERGY_TEST_POSTGRES_URL"), "No disposable PostgreSQL test server configured")
class PostgresAccounts(AccountScenarios, unittest.TestCase):
    def database(self):
        url = os.environ["SYNERGY_TEST_POSTGRES_URL"]
        admin = self.enterContext(psycopg.connect(url, autocommit=True))
        schema_name = "test_" + uuid4().hex
        schema = sql.Identifier(schema_name)
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        self.addCleanup(admin.execute, sql.SQL("DROP SCHEMA {} CASCADE").format(schema))
        separator = "&" if "?" in url else "?"
        scoped_url = url + separator + urlencode({"options": f"-csearch_path={schema_name}"})
        # Preserve certificate verification for external disposable test servers.
        sslmode = psycopg.conninfo.conninfo_to_dict(url).get("sslmode", "prefer")
        return Database(url=scoped_url, sslmode=sslmode)

    def test_verified_migration_and_nonempty_target_protection(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source = directory / "original.sqlite3"
        backup = directory / "backup.sqlite3"
        seed_legacy(source)
        original = source.read_bytes()
        backup_sqlite(source, backup)
        self.assertEqual(migrate_sqlite(backup, self.db), {"users": 1, "prediction_history": 1})
        with self.assertRaisesRegex(RuntimeError, "not empty"):
            migrate_sqlite(backup, self.db)
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(self.login("legacy.user", OLD_PASSWORD).status_code, 200)
        old, = self.history().json["history"]
        self.assertEqual(old["id"], 28)
        self.assertIsNone(old["selected_model"])
        self.assertEqual(self.predict().status_code, 200)
        self.assertGreater(self.history().json["history"][0]["id"], old["id"])
        bob = self.signup("NewAccount", self.app.test_client())
        self.assertGreater(int(bob.json["user"]["id"]), 12)


if __name__ == "__main__":
    unittest.main()
