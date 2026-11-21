import hashlib
import json
from threading import BoundedSemaphore

from flask import Blueprint, jsonify, request

from ..services.account_service import PredictionConflict, add_prediction, find_prediction, get_session_user
from ..services.combination_service import rank_combinations
from ..services.data_service import get_options
from ..services.prediction_service import predict
from ..services.research_features import FeatureUnavailableError
from ..services.request_security import (
    account_changed, client_ip, current_user, prediction_throttle, session_token, store, throttle,
    valid_request_key,
)

prediction_api = Blueprint("prediction", __name__)
# Ranking evaluates all supported pairs. Bound concurrent memory use per worker.
ranking_slot = BoundedSemaphore()

@prediction_api.get("/options")
def options():
    try:
        return jsonify(get_options())
    except RuntimeError as error:
        return jsonify({"error": str(error)}), 503

class PredictionInputError(ValueError):
    def __init__(self, message, missing=None):
        super().__init__(message)
        self.missing = missing


def validate_prediction_inputs(body):
    required = "Enter two drugs and choose a cell line."
    invalid = "A drug or cell-line input is invalid or too long."
    if not isinstance(body, dict):
        raise PredictionInputError(required)
    drug1 = body.get("drug1", body.get("drug1_smiles", ""))
    drug2 = body.get("drug2", body.get("drug2_smiles", ""))
    cell_line = body.get("cell_line", "")
    missing = [label for label, value in (("drug1", drug1), ("drug2", drug2), ("cell_line", cell_line))
               if not isinstance(value, str) or not value.strip()]
    if missing:
        raise PredictionInputError(required, missing)
    inputs = (drug1.strip(), drug2.strip(), cell_line.strip())
    if max(map(len, inputs)) > 1024 or any("\0" in value for value in inputs):
        raise PredictionInputError(invalid)
    try:
        for value in inputs:
            value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise PredictionInputError(invalid) from error
    return inputs


def changed_session(save_history):
    action = "save predictions" if save_history else "compare predictions"
    return jsonify(error=f"Your session changed. Refresh the page or log in again to {action}.",
                   code="session_changed"), 409


@prediction_api.post("/predict")
def prediction():
    body = request.get_json(silent=True)
    try:
        inputs = validate_prediction_inputs(body)
    except PredictionInputError as error:
        details = {"missing": error.missing} if error.missing else {}
        return jsonify(error=str(error), **details), 400
    save_history = body.get("save_history", True)
    if type(save_history) is not bool:
        return jsonify(error="save_history must be true or false."), 400
    key = request.headers.get("Idempotency-Key")
    if key is not None and not valid_request_key(key):
        return jsonify(error="Invalid prediction request key."), 400
    user = current_user()
    if account_changed(user, allow_guest=not save_history):
        return changed_session(save_history)
    try:
        # Only a history-writing intent can replay a history record. Keep the
        # original hash format so keys saved before this version still replay.
        request_hash = None
        if save_history and user and key:
            request_hash = hashlib.sha256(json.dumps(inputs).encode()).hexdigest()
            saved = find_prediction(store(), user["id"], key, request_hash)
            if saved is not None:
                return jsonify(saved)
        limited = prediction_throttle()
        if limited:
            return limited
        result = predict(*inputs)
        if save_history and user:
            result = add_prediction(store(), user["id"], session_token(), result, key, request_hash)
        elif user and request.headers.get("X-Synergy-Account") is not None:
            if account_changed(get_session_user(store(), session_token())):
                return changed_session(save_history)
        return jsonify(result)
    except PredictionConflict as error:
        return jsonify(error=str(error)), 409
    except FeatureUnavailableError as error:
        return jsonify(error=str(error), code="missing_features"), 400
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except RuntimeError as error:
        return jsonify({"error": str(error)}), 503


@prediction_api.post("/rank-combinations")
def combination_rankings():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "Choose a cell line from the list."}), 400
    cell_line = body.get("cell_line")
    if not isinstance(cell_line, str) or not cell_line.strip():
        return jsonify({"error": "Choose a cell line from the list."}), 400
    limited = throttle("ranking-ip", client_ip(), 6, 60)
    if limited:
        return limited
    if not ranking_slot.acquire(blocking=False):
        return jsonify(error="Another ranking is running. Please try again in a moment."), 503, {"Retry-After": "5"}
    try:
        return jsonify(rank_combinations(cell_line.strip(), body.get("limit", 10)))
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except RuntimeError as error:
        return jsonify({"error": str(error)}), 503
    finally:
        ranking_slot.release()
