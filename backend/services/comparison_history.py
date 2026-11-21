"""Verify and store account-scoped snapshots of drug combination comparisons."""

import hashlib
import json
from threading import Lock
from weakref import WeakValueDictionary

from .account_service import HISTORY_PAGE_SIZE, lock_active_session
from .prediction_service import load_model, predict

SCHEMA_VERSION = 1
_SAVE_LOCKS = WeakValueDictionary()
_SAVE_LOCKS_GUARD = Lock()
_SUMMARY_COLUMNS = "id, created_at, schema_version, release_id, card_inputs_json"
_DETAIL_COLUMNS = _SUMMARY_COLUMNS + ", results_json"


class ComparisonChanged(ValueError):
    code = "comparison_changed"


class ReleaseChanged(ComparisonChanged):
    code = "release_changed"


class SaveConflict(ValueError):
    code = "request_conflict"


class SessionChanged(ValueError):
    code = "session_changed"


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def comparison_request_hash(release_id, cards):
    # Escape surrogates in client metadata when hashing (input text is separately validated).
    value = json.dumps([release_id, cards], allow_nan=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def save_lock(user_id, key):
    # Coalesce identical in-flight retries in a worker. The database uniqueness
    # constraint still covers independent workers and processes.
    with _SAVE_LOCKS_GUARD:
        return _SAVE_LOCKS.setdefault((user_id, key), Lock())


def require_release(release_id):
    if load_model()["release_id"] != release_id:
        raise ReleaseChanged("The model release changed. Run the comparison again before saving.")


def verify_cards(cards, release_id):
    results = []
    for card in cards:
        try:
            result = predict(card["drug1"], card["drug2"], card["cell_line"])
        except ValueError as error:
            raise ComparisonChanged("A displayed prediction is no longer available. Run the comparison again.") from error
        if result["release_id"] != release_id:
            raise ReleaseChanged("The model release changed. Run the comparison again before saving.")
        if any(result.get(field) != expected for field, expected in card["result"].items()):
            raise ComparisonChanged("A displayed prediction changed. Run the comparison again before saving.")
        results.append(result)
    return results


def _comparison(row, *, detail=False):
    cards = json.loads(row["card_inputs_json"])
    if detail:
        for card, result in zip(cards, json.loads(row["results_json"]), strict=True):
            card["result"] = result
    return {"id": str(row["id"]), "created_at": row["created_at"], "schema_version": row["schema_version"],
            "release_id": row["release_id"], "cards": cards}


def _replay(store, db, user_id, key, request_hash):
    row = store.execute(db, f"""SELECT {_DETAIL_COLUMNS}, request_hash FROM comparison_history
        WHERE user_id = ? AND request_key = ?""", (user_id, key)).fetchone()
    if row is None:
        return None
    if row["request_hash"] != request_hash:
        raise SaveConflict("This save request was already used for a different comparison.")
    return _comparison(row, detail=True)


def _require_session(store, db, user_id, token):
    if not lock_active_session(store, db, user_id, token):
        raise SessionChanged("Your session changed. Log in again and rerun the comparison before saving.")


def find_saved_comparison(store, user_id, token, key, request_hash):
    # A retry may have waited behind an in-flight save after its initial auth check.
    with store.connect(exclusive=not store.postgres) as db:
        _require_session(store, db, user_id, token)
        return _replay(store, db, user_id, key, request_hash)


def add_comparison(store, user_id, token, key, request_hash, release_id, cards, results):
    inputs = [{field: card[field] for field in ("id", "drug1", "drug2", "cell_line")} for card in cards]
    with store.connect(exclusive=not store.postgres) as db:
        _require_session(store, db, user_id, token)
        row = store.execute(db, f"""INSERT INTO comparison_history
            (user_id, schema_version, release_id, card_inputs_json, results_json, request_key, request_hash)
            VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (user_id, request_key) DO NOTHING
            RETURNING {_DETAIL_COLUMNS}""",
                            (user_id, SCHEMA_VERSION, release_id, _json(inputs), _json(results),
                             key, request_hash)).fetchone()
        if row is not None:
            return _comparison(row, detail=True), True
        return _replay(store, db, user_id, key, request_hash), False


def list_comparisons(store, user_id, before=None):
    page = " AND id < ?" if before is not None else ""
    params = (user_id, before) if before is not None else (user_id,)
    with store.connect() as db:
        rows = store.execute(db, f"""SELECT {_SUMMARY_COLUMNS} FROM comparison_history
            WHERE user_id = ?{page} ORDER BY id DESC LIMIT {HISTORY_PAGE_SIZE + 1}""", params).fetchall()
    comparisons = [_comparison(row) for row in rows[:HISTORY_PAGE_SIZE]]
    return comparisons, comparisons[-1]["id"] if len(rows) > HISTORY_PAGE_SIZE else None


def get_comparison(store, user_id, record_id):
    with store.connect() as db:
        row = store.execute(db, f"""SELECT {_DETAIL_COLUMNS} FROM comparison_history
            WHERE user_id = ? AND id = ?""", (user_id, record_id)).fetchone()
    return _comparison(row, detail=True) if row is not None else None
