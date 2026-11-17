"""Small SQLite store for Synergy-DRS accounts and prediction history."""
import os
import sqlite3
from contextlib import closing
from functools import lru_cache
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

BACKEND_DIR = Path(__file__).resolve().parents[1]
DEFAULT_DB = BACKEND_DIR / "instance" / "accounts.sqlite3"
MAX_PASSWORD_LENGTH = 256


def _open_database(path):
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


@lru_cache(maxsize=1)
def _initialise(path):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise sqlite3.OperationalError("Could not create the account database directory") from error
    with closing(_open_database(path)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL COLLATE NOCASE UNIQUE,
            password_hash TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS prediction_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            drug1 TEXT NOT NULL,
            drug2 TEXT NOT NULL,
            cell_line TEXT NOT NULL,
            score REAL NOT NULL,
            classification TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
        )""")
        db.execute("""CREATE INDEX IF NOT EXISTS prediction_history_user_id
            ON prediction_history (user_id, id DESC)""")


def _connect():
    path = Path(os.environ.get("SYNERGY_DATABASE_PATH", str(DEFAULT_DB)))
    _initialise(path)
    return _open_database(path)


def create_user(username, password):
    if not isinstance(username, str) or not 3 <= len(username.strip()) <= 32:
        raise ValueError("Username must be between 3 and 32 characters.")
    username = username.strip()
    if not all(char.isalnum() or char in "._-" for char in username):
        raise ValueError("Use only letters, numbers, dots, underscores, or hyphens in your username.")
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("Password must be at least 8 characters.")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at most {MAX_PASSWORD_LENGTH} characters.")
    password_hash = generate_password_hash(password, method="scrypt")
    try:
        with closing(_connect()) as db, db:
            cursor = db.execute("INSERT INTO users (username, password_hash) VALUES (?, ?)",
                                (username, password_hash))
            return {"id": cursor.lastrowid, "username": username}
    except sqlite3.IntegrityError as error:
        raise ValueError("That username is already in use.") from error


def authenticate_user(username, password):
    if not isinstance(username, str) or not isinstance(password, str):
        return None
    username = username.strip()
    if not 3 <= len(username) <= 32 or len(password) < 8:
        return None
    with closing(_connect()) as db:
        user = db.execute("SELECT id, username, password_hash FROM users WHERE username = ?", (username,)).fetchone()
    if not user or not check_password_hash(user["password_hash"], password):
        return None
    return {"id": user["id"], "username": user["username"]}


def get_user(user_id):
    if user_id is None:
        return None
    with closing(_connect()) as db:
        user = db.execute("SELECT id, username FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(user) if user else None


def add_prediction(user_id, result):
    with closing(_connect()) as db, db:
        db.execute("""INSERT INTO prediction_history
            (user_id, drug1, drug2, cell_line, score, classification)
            SELECT id, ?, ?, ?, ?, ? FROM users WHERE id = ?""",
                   (result["drug1_input"], result["drug2_input"], result["cell_line"],
                    result["score"], result["classification"], user_id))


def get_history(user_id):
    with closing(_connect()) as db:
        rows = db.execute("""SELECT id, drug1, drug2, cell_line, score, classification, created_at
            FROM prediction_history WHERE user_id = ? ORDER BY id DESC""", (user_id,)).fetchall()
    return [dict(row) for row in rows]
