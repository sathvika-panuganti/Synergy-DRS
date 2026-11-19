import hashlib
import json
import re
from threading import BoundedSemaphore

from flask import Blueprint, jsonify, request

from ..services.account_service import PredictionConflict, add_prediction, find_prediction
from ..services.combination_service import rank_combinations
from ..services.data_service import get_options
from ..services.prediction_service import predict
from ..services.research_features import FeatureUnavailableError
from ..services.request_security import client_ip, current_user, session_token, store, throttle

prediction_api = Blueprint("prediction", __name__)
# Ranking evaluates all supported pairs. Bound concurrent memory use per worker.
ranking_slot = BoundedSemaphore()

@prediction_api.get("/options")
def options():
    try:
        return jsonify(get_options())
    except RuntimeError as error:
        return jsonify({"error": str(error)}), 503

@prediction_api.post("/predict")
def prediction():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "Enter two drugs and choose a cell line."}), 400
    drug1 = body.get("drug1", body.get("drug1_smiles", ""))
    drug2 = body.get("drug2", body.get("drug2_smiles", ""))
    cell_line = body.get("cell_line", "")
    missing = [label for label, value in (("drug1", drug1), ("drug2", drug2), ("cell_line", cell_line))
               if not isinstance(value, str) or not value.strip()]
    if missing:
        return jsonify({"error": "Enter two drugs and choose a cell line.", "missing": missing}), 400
    inputs = (drug1.strip(), drug2.strip(), cell_line.strip())
    if max(map(len, inputs)) > 1024 or any("\0" in value for value in inputs):
        return jsonify(error="A drug or cell-line input is invalid or too long."), 400
    try:
        for value in inputs:
            value.encode("utf-8")
    except UnicodeEncodeError:
        return jsonify(error="A drug or cell-line input is invalid or too long."), 400
    key = request.headers.get("Idempotency-Key")
    if key is not None and not re.fullmatch(r"[a-zA-Z0-9_-]{16,80}", key):
        return jsonify(error="Invalid prediction request key."), 400
    user = current_user()
    expected = request.headers.get("X-Synergy-Account")
    if expected is not None and (not user or str(user["id"]) != expected):
        return jsonify(error="Your session changed. Refresh the page or log in again to save predictions."), 409
    request_hash = hashlib.sha256(json.dumps(inputs).encode()).hexdigest() if key else None
    try:
        if user and key:
            saved = find_prediction(store(), user["id"], key, request_hash)
            if saved is not None:
                return jsonify(saved)
        limited = throttle("predict-ip", client_ip(), 30, 60)
        if limited:
            return limited
        result = predict(*inputs)
        if user:
            result = add_prediction(store(), user["id"], session_token(), result, key, request_hash)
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
