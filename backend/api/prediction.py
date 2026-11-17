from flask import Blueprint, jsonify, request, session
from services.combination_service import rank_combinations
from services.data_service import get_options
from services.prediction_service import predict
from services.account_service import add_prediction

prediction_api = Blueprint("prediction", __name__)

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
    try:
        result = predict(drug1.strip(), drug2.strip(), cell_line.strip())
        user_id = session.get("user_id")
        if user_id is not None:
            add_prediction(user_id, result)
        return jsonify(result)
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
    try:
        return jsonify(rank_combinations(cell_line.strip(), body.get("limit", 10)))
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except RuntimeError as error:
        return jsonify({"error": str(error)}), 503
