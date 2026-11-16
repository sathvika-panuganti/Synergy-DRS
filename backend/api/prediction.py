from flask import Blueprint, jsonify, request
from services.combination_service import rank_combinations
from services.data_service import get_options
from services.prediction_service import predict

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
        return jsonify({"error": "Send a JSON object with drug1, drug2, and cell_line."}), 400
    drug1 = body.get("drug1", body.get("drug1_smiles", ""))
    drug2 = body.get("drug2", body.get("drug2_smiles", ""))
    cell_line = body.get("cell_line", "")
    missing = [label for label, value in (("drug1", drug1), ("drug2", drug2), ("cell_line", cell_line))
               if not isinstance(value, str) or not value.strip()]
    if missing:
        return jsonify({"error": "Please provide both drug names or SMILES strings and a cell line.", "missing": missing}), 400
    try:
        return jsonify(predict(drug1.strip(), drug2.strip(), cell_line.strip()))
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except RuntimeError as error:
        return jsonify({"error": str(error)}), 503


@prediction_api.post("/rank-combinations")
def combination_rankings():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "Send a JSON object with a cell_line."}), 400
    cell_line = body.get("cell_line")
    if not isinstance(cell_line, str) or not cell_line.strip():
        return jsonify({"error": "Choose a supported cell line."}), 400
    try:
        return jsonify(rank_combinations(cell_line.strip(), body.get("limit", 10)))
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except RuntimeError as error:
        return jsonify({"error": str(error)}), 503
