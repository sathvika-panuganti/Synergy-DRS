"""Passwords, revocable sessions, and account-scoped history."""

import hashlib
import hmac
import json
import secrets
import time

from werkzeug.security import check_password_hash, generate_password_hash

from .database import ASCII_FOLD

NEW_PASSWORD_MIN = 8
MAX_PASSWORD_LENGTH = 256
SESSION_SECONDS = 7 * 24 * 60 * 60
HISTORY_PAGE_SIZE = 50
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_DUMMY_HASH = generate_password_hash(secrets.token_hex(32), method="scrypt")


class DuplicateUsername(ValueError):
    pass


class PredictionConflict(ValueError):
    pass


def valid_username(username):
    return 3 <= len(username) <= 32 and all(char.isalnum() or char in "._-" for char in username)


def clean_username(username):
    return username.strip() if isinstance(username, str) else ""


def valid_password(password, minimum):
    if not isinstance(password, str) or not minimum <= len(password) <= MAX_PASSWORD_LENGTH:
        return False
    try:
        password.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def create_user(store, username, password):
    username = clean_username(username)
    if not valid_username(username):
        raise ValueError("Use 3 to 32 letters, numbers, dots, underscores, or hyphens in your username.")
    if not valid_password(password, NEW_PASSWORD_MIN):
        raise ValueError(f"Use a password of {NEW_PASSWORD_MIN} to {MAX_PASSWORD_LENGTH} characters.")
    password_hash = generate_password_hash(password, method="scrypt")
    with store.connect() as db:
        row = store.execute(db, """INSERT INTO users (username, password_hash) VALUES (?, ?)
            ON CONFLICT DO NOTHING RETURNING id, username, beginner_guide_seen""", (username, password_hash)).fetchone()
    if row is None:
        raise DuplicateUsername("That username is already in use.")
    return dict(row)


def authenticate_user(store, username, password):
    username = clean_username(username)
    # Keep signup and login compatible with existing eight-character passwords.
    if not valid_username(username) or not valid_password(password, 8):
        return None
    condition = f'({ASCII_FOLD}) COLLATE "C" = ?' if store.postgres else "username = ?"
    with store.connect() as db:
        user = store.execute(db, f"SELECT id, username, password_hash, beginner_guide_seen FROM users WHERE {condition}",
                             (username.translate(_ASCII_LOWER),)).fetchone()
    matches = check_password_hash(user["password_hash"] if user else _DUMMY_HASH, password)
    if not user or not matches:
        return None
    return {key: user[key] for key in ("id", "username", "beginner_guide_seen")}


def _token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def start_session(store, user_id, old_token):
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    with store.connect() as db:
        store.execute(db, "DELETE FROM account_sessions WHERE expires_at <= ?", (now,))
        if old_token:
            store.execute(db, "DELETE FROM account_sessions WHERE token_hash = ?", (_token_hash(old_token),))
        store.execute(db, "INSERT INTO account_sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                      (_token_hash(token), user_id, now + SESSION_SECONDS))
    return token


def mark_beginner_guide_seen(store, user_id):
    with store.connect() as db:
        store.execute(db, "UPDATE users SET beginner_guide_seen = 1 WHERE id = ? AND beginner_guide_seen = 0", (user_id,))


def end_session(store, token):
    if token:
        with store.connect() as db:
            store.execute(db, "DELETE FROM account_sessions WHERE token_hash = ?", (_token_hash(token),))


def get_session_user(store, token):
    if not token or len(token) != 43:
        return None
    with store.connect() as db:
        row = store.execute(db, """SELECT users.id, username FROM account_sessions
            JOIN users ON users.id = account_sessions.user_id WHERE token_hash = ? AND expires_at > ?""",
                            (_token_hash(token), int(time.time()))).fetchone()
    return dict(row) if row else None


def use_rate_limit(store, secret, scope, identity, limit, seconds, *, cost=1):
    """Reserve attempts in one operation across workers and server restarts."""
    bucket = hmac.new(secret.encode(), f"{scope}:{identity}".encode(), "sha256").hexdigest()
    now = int(time.time())
    # A fixed window starts at the first attempt, including across different clients.
    expires = now + seconds
    with store.connect() as db:
        store.execute(db, "DELETE FROM request_limits WHERE expires_at <= ?", (now,))
        row = store.execute(db, """INSERT INTO request_limits (bucket, expires_at, attempts) VALUES (?, ?, ?)
            ON CONFLICT (bucket) DO UPDATE SET attempts = request_limits.attempts + excluded.attempts
            WHERE request_limits.attempts + excluded.attempts <= ?
            RETURNING attempts""", (bucket, expires, cost, limit)).fetchone()
        if row is None:
            blocked = store.execute(db, "SELECT expires_at FROM request_limits WHERE bucket = ?",
                                    (bucket,)).fetchone()
            return max(1, blocked["expires_at"] - now)
    return 0


def login_identity(username):
    username = clean_username(username)
    return username.translate(_ASCII_LOWER) if valid_username(username) else None


def _replay(row, request_hash):
    if row["request_hash"] != request_hash:
        raise PredictionConflict("This prediction request was already used with different inputs.")
    return json.loads(row["response_json"])


def find_prediction(store, user_id, key, request_hash):
    with store.connect() as db:
        row = store.execute(db, """SELECT request_hash, response_json FROM prediction_history
            WHERE user_id = ? AND request_key = ?""", (user_id, key)).fetchone()
    return _replay(row, request_hash) if row else None


def lock_active_session(store, db, user_id, token):
    # Check the original session again after inference. In PostgreSQL, lock it until
    # the write commits so a concurrent logout and history save have a definite order.
    return store.execute(db, """SELECT user_id FROM account_sessions
        WHERE token_hash = ? AND user_id = ? AND expires_at > ?""" +
                         (" FOR UPDATE" if store.postgres else ""),
                         (_token_hash(token), user_id, int(time.time()))).fetchone() is not None


def add_prediction(store, user_id, token, result, key, request_hash):
    with store.connect(exclusive=not store.postgres) as db:
        if not lock_active_session(store, db, user_id, token):
            raise PredictionConflict("Your session changed. Log in again to save predictions.")
        row = store.execute(db, """INSERT INTO prediction_history
            (user_id, drug1, drug2, cell_line, score, classification, selected_model, release_id,
             request_key, request_hash, response_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (user_id, request_key) DO NOTHING RETURNING id""",
                            (user_id, result["drug1_input"], result["drug2_input"], result["cell_line"],
                             result["score"], result["classification"], result["selected_model"],
                             result["release_id"], key, request_hash,
                             json.dumps(result, allow_nan=False) if key else None)).fetchone()
        if row is not None:
            return result
        row = store.execute(db, """SELECT request_hash, response_json FROM prediction_history
            WHERE user_id = ? AND request_key = ?""", (user_id, key)).fetchone()
        return _replay(row, request_hash)


def get_history(store, user_id, before=None):
    page = " AND id < ?" if before is not None else ""
    params = (user_id, before) if before is not None else (user_id,)
    with store.connect() as db:
        rows = store.execute(db, f"""SELECT id, drug1, drug2, cell_line, score, classification,
            created_at, selected_model, release_id FROM prediction_history
            WHERE user_id = ?{page} ORDER BY id DESC LIMIT {HISTORY_PAGE_SIZE + 1}""", params).fetchall()
    history = [dict(row) for row in rows[:HISTORY_PAGE_SIZE]]
    return history, str(history[-1]["id"]) if len(rows) > HISTORY_PAGE_SIZE else None


def delete_history(store, user_id, record_id=None):
    """Delete only the authenticated account's selected record, or its full history."""
    clause = " AND id = ?" if record_id is not None else ""
    params = (user_id, record_id) if record_id is not None else (user_id,)
    with store.connect() as db:
        store.execute(db, f"DELETE FROM prediction_history WHERE user_id = ?{clause}", params)
