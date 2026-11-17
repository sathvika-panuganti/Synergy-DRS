import os
import secrets
import sqlite3
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from flask import Flask, jsonify, request, send_from_directory, session
from flask_cors import CORS
from werkzeug.exceptions import HTTPException
from api.prediction import prediction_api
from services.data_service import get_dashboard_data
from services.prediction_service import load_model
from services.account_service import authenticate_user, create_user, get_history, get_user

ROOT = BACKEND_DIR.parent
app = Flask(__name__, static_folder=str(ROOT / "frontend"), static_url_path="/assets")
app.secret_key = os.environ.get("SYNERGY_SECRET_KEY") or secrets.token_hex(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("SYNERGY_SECURE_COOKIE") == "1",
)
CORS(app)
app.register_blueprint(prediction_api, url_prefix="/api")


@app.errorhandler(HTTPException)
def http_error(error):
    if not request.path.startswith("/api/"):
        return error
    response = error.get_response()
    response.set_data(app.json.dumps({"error": error.description}))
    response.mimetype = "application/json"
    return response


@app.errorhandler(sqlite3.Error)
def database_error(error):
    app.logger.exception("Account database error")
    return jsonify(error="Account features are unavailable. Please try again."), 503


@app.after_request
def prevent_account_caching(response):
    if request.endpoint in {"signup", "login", "logout", "account", "history"}:
        response.cache_control.no_store = True
    return response


@app.post("/api/signup")
def signup():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(error="Enter a username and password."), 400
    try:
        user = create_user(body.get("username", ""), body.get("password", ""))
    except ValueError as error:
        return jsonify(error=str(error)), 400
    session.clear()
    session["user_id"] = user["id"]
    return jsonify(user={"username": user["username"]}), 201


@app.post("/api/login")
def login():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(error="Enter a username and password."), 400
    user = authenticate_user(body.get("username", ""), body.get("password", ""))
    if not user:
        return jsonify(error="Username or password is incorrect."), 401
    session.clear()
    session["user_id"] = user["id"]
    return jsonify(user={"username": user["username"]})


@app.post("/api/logout")
def logout():
    session.clear()
    return jsonify(ok=True)


@app.get("/api/account")
def account():
    user = get_user(session.get("user_id"))
    if not user:
        session.pop("user_id", None)
        return jsonify(user=None)
    return jsonify(user={"username": user["username"]})


@app.get("/api/history")
def history():
    user = get_user(session.get("user_id"))
    if not user:
        return jsonify(error="Log in to see your saved predictions."), 401
    return jsonify(history=get_history(user["id"]))


@app.get("/")
def home():
    return send_from_directory(app.static_folder, "index.html")

@app.get("/style.css")
def style():
    return send_from_directory(app.static_folder, "style.css")

@app.get("/script.js")
def script():
    return send_from_directory(app.static_folder, "script.js")

@app.get("/api/dashboard")
def dashboard():
    try:
        return jsonify(get_dashboard_data())
    except RuntimeError as error:
        return jsonify({"error": str(error)}), 503


@app.get("/healthz")
def health():
    try:
        bundle = load_model()
    except RuntimeError:
        return jsonify(status="unavailable"), 503
    return jsonify(status="ready", release_id=bundle["release_id"])

if __name__ == "__main__":
    app.run(debug=False, port=5000)
