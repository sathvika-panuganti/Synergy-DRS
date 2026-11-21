"""Account-scoped routes for saving and reopening verified comparisons."""

import math
import re

from flask import Blueprint, jsonify, request, send_file

from .prediction import validate_prediction_inputs
from ..services.comparison_history import (
    ComparisonChanged, ReleaseChanged, SaveConflict, SessionChanged, add_comparison,
    comparison_request_hash, find_saved_comparison, get_comparison, list_comparisons,
    require_release, save_lock, verify_cards,
)
from ..services.comparison_workbook import MIME_TYPE, comparison_workbook
from ..services.request_security import (
    account_changed, current_user, prediction_throttle, session_token, store, valid_request_key,
)

comparisons_api = Blueprint("comparisons", __name__)
_CARD_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
_MAX_RECORD_ID = 2**63 - 1
_RESULT_TEXT_FIELDS = ("classification", "model", "feature_family")
_STRUCTURE_FIELDS = ("drug1_smiles", "drug2_smiles")
_RESOLUTION_FIELDS = ("drug1_resolved", "drug2_resolved")


def _text(value, max_length):
    return isinstance(value, str) and 0 < len(value) <= max_length and "\0" not in value


def _validate_result(value, release_id):
    if not isinstance(value, dict) or not _text(value.get("release_id"), 128):
        raise ValueError("Run the comparison before saving its results.")
    if value["release_id"] != release_id:
        raise ReleaseChanged("These predictions use different releases. Run the comparison again before saving.")
    raw_score = value.get("score")
    try:
        score = float(raw_score) if type(raw_score) in {float, int} else math.nan
    except OverflowError:
        score = math.nan
    if not math.isfinite(score) or any(not _text(value.get(field), 128) for field in _RESULT_TEXT_FIELDS):
        raise ValueError("A result is invalid. Run the comparison again before saving.")
    result = {field: value[field] for field in ("release_id", *_RESULT_TEXT_FIELDS)}
    result["score"] = score
    for field in _STRUCTURE_FIELDS:
        if field in value:
            if value[field] is not None and not _text(value[field], 4096):
                raise ValueError("A resolved structure is invalid. Run the comparison again before saving.")
            result[field] = value[field]
    for field in _RESOLUTION_FIELDS:
        if field in value:
            if type(value[field]) is not bool:
                raise ValueError("A resolved structure is invalid. Run the comparison again before saving.")
            result[field] = value[field]
    return result


def _validate_save(body):
    if not isinstance(body, dict) or not _text(body.get("release_id"), 128):
        raise ValueError("Provide the model release shown in the comparison.")
    release_id, submitted = body["release_id"], body.get("cards")
    if not isinstance(submitted, list) or not 2 <= len(submitted) <= 3:
        raise ValueError("Save two or three successful predictions together.")
    cards = []
    seen = set()
    for card in submitted:
        card_id = card.get("id") if isinstance(card, dict) else None
        if not isinstance(card_id, str) or not _CARD_ID.fullmatch(card_id) or card_id in seen:
            raise ValueError("Use a unique identifier for each comparison card.")
        seen.add(card_id)
        drug1, drug2, cell_line = validate_prediction_inputs(card)
        result = _validate_result(card.get("result"), release_id)
        cards.append({"id": card_id, "drug1": drug1, "drug2": drug2, "cell_line": cell_line, "result": result})
    return release_id, cards


def _authorize():
    user = current_user()
    if account_changed(user):
        return None, (jsonify(error="Your session changed. Log in again to use saved comparisons.",
                              code="session_changed"), 409)
    if user is None:
        return None, (jsonify(error="Log in to save or view comparisons."), 401)
    return user, None


def _record_id(value):
    if len(value) <= 19 and value.isascii() and value.isdecimal():
        number = int(value)
        if 1 <= number <= _MAX_RECORD_ID:
            return number
    return None


@comparisons_api.post("/comparisons")
def save():
    user, error = _authorize()
    if error:
        return error
    key = request.headers.get("Idempotency-Key")
    if not valid_request_key(key):
        return jsonify(error="Invalid comparison save request key."), 400
    # The group contains several valid prediction inputs and their displayed structures.
    request.max_content_length = 64 * 1024
    try:
        release_id, cards = _validate_save(request.get_json(silent=True))
        request_hash = comparison_request_hash(release_id, cards)
        user_id = user["id"]
        token = session_token()
        with save_lock(user_id, key):
            saved = find_saved_comparison(store(), user_id, token, key, request_hash)
            if saved is not None:
                return jsonify(comparison=saved)
            require_release(release_id)
            limited = prediction_throttle(cost=len(cards))
            if limited:
                return limited
            results = verify_cards(cards, release_id)
            saved, created = add_comparison(store(), user_id, token, key, request_hash, release_id, cards, results)
            return jsonify(comparison=saved), 201 if created else 200
    except (ComparisonChanged, SaveConflict, SessionChanged) as error:
        return jsonify(error=str(error), code=error.code), 409
    except ValueError as error:
        return jsonify(error=str(error)), 400
    except RuntimeError as error:
        return jsonify(error=str(error)), 503


@comparisons_api.get("/comparisons")
def listing():
    user, error = _authorize()
    if error:
        return error
    cursor = request.args.get("before")
    before = _record_id(cursor) if cursor is not None else None
    if cursor is not None and before is None:
        return jsonify(error="Invalid comparisons page."), 400
    comparisons, next_before = list_comparisons(store(), user["id"], before)
    return jsonify(comparisons=comparisons, next_before=next_before)


@comparisons_api.post("/comparisons/export")
def export():
    request.max_content_length = 64 * 1024
    body = request.get_json(silent=True)
    try:
        report = comparison_workbook(body.get("rows") if isinstance(body, dict) else None)
    except ValueError as error:
        return jsonify(error=str(error)), 400
    return send_file(report, mimetype=MIME_TYPE, as_attachment=True, download_name="synergy-drs-comparison.xlsx")


@comparisons_api.get("/comparisons/<record_id>")
def detail(record_id):
    user, error = _authorize()
    if error:
        return error
    parsed_id = _record_id(record_id)
    saved = get_comparison(store(), user["id"], parsed_id) if parsed_id is not None else None
    if saved is None:
        return jsonify(error="Saved comparison not found."), 404
    return jsonify(comparison=saved)
