import os
import secrets
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory
from rdkit import rdBase
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from .api.comparisons import comparisons_api
from .api.prediction import prediction_api
from .services.account_service import (
    SESSION_SECONDS, DuplicateUsername, authenticate_user, create_user, end_session,
    delete_history, get_history, login_identity, mark_beginner_guide_seen, start_session,
)
from .services.data_service import get_dashboard_data, get_options
from .services.database import DATABASE_ERRORS, Database
from .services.prediction_service import load_model
from .services.request_security import account_changed, client_ip, current_user, session_token, store, throttle

ROOT = Path(__file__).resolve().parents[1]


def create_app(*, production=None, database=None):
    on_render = os.environ.get("RENDER") == "true"
    if production is None:
        production = on_render or os.environ.get("SYNERGY_ENV") == "production"
    secret = os.environ.get("SYNERGY_SECRET_KEY")
    if production and (not secret or len(secret.strip()) < 32):
        raise RuntimeError("Set SYNERGY_SECRET_KEY to a randomly generated value of at least 32 characters.")
    proxy_hops = int(os.environ.get("SYNERGY_PROXY_HOPS", "0"))
    if proxy_hops < 0:
        raise RuntimeError("SYNERGY_PROXY_HOPS must be zero or a positive integer.")

    app = Flask(__name__, static_folder=str(ROOT / "frontend"), static_url_path="/assets")
    app.config.update(
        DEBUG=False,
        SECRET_KEY=secret or secrets.token_hex(32),
        MAX_CONTENT_LENGTH=16 * 1024,
        ACCOUNT_COOKIE="__Host-synergy_session" if production else "synergy_session",
        ACCOUNT_COOKIE_SECURE=production,
        TRUST_RENDER_CLIENT_IP=on_render and production,
    )
    if proxy_hops:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=0 if on_render else proxy_hops, x_proto=proxy_hops)

    db = database if database is not None else Database.from_env(production=production)
    try:
        db.initialize()
    except DATABASE_ERRORS:
        raise RuntimeError("Account database initialization failed. Check connectivity and permissions.") from None
    app.extensions["accounts_db"] = db
    # RDKit parse errors can echo raw text entered in the drug boxes.
    rdBase.DisableLog("rdApp.error")
    rdBase.DisableLog("rdApp.warning")
    app.register_blueprint(prediction_api, url_prefix="/api")
    app.register_blueprint(comparisons_api, url_prefix="/api")

    @app.errorhandler(HTTPException)
    def http_error(error):
        if not request.path.startswith("/api/"):
            return error
        response = error.get_response()
        response.set_data(app.json.dumps({"error": error.description}))
        response.mimetype = "application/json"
        return response

    def database_error(error):
        app.logger.error("Account database operation failed (%s)", type(error).__name__)
        return jsonify(error="Account features are unavailable. Please try again."), 503

    for error_type in DATABASE_ERRORS:
        app.register_error_handler(error_type, database_error)

    @app.before_request
    def protect_writes():
        if request.method != "POST" or not request.path.startswith("/api/"):
            return None
        origin = request.headers.get("Origin")
        if ((origin is not None and origin != request.host_url.rstrip("/"))
                or request.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}):
            return jsonify(error="Use the website to send this request."), 403
        if not request.is_json:
            return jsonify(error="Send the request as application/json."), 415
        return None

    @app.after_request
    def security_headers(response):
        if request.path.startswith("/api/") or request.endpoint == "health":
            response.cache_control.no_store = True
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        if production and request.is_secure:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    def user_payload(user):
        return {"id": str(user["id"]), "username": user["username"]}

    def signed_in(user, status=200):
        token = start_session(store(), user["id"], session_token())
        response = jsonify(user=user_payload(user), show_beginner_guide=not user["beginner_guide_seen"])
        response.set_cookie(app.config["ACCOUNT_COOKIE"], token, path="/", max_age=SESSION_SECONDS,
                            httponly=True, samesite="Lax", secure=production)
        return response, status

    @app.post("/api/signup")
    def signup():
        limited = throttle("signup-ip", client_ip(), 6, 3600)
        if limited:
            return limited
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error="Enter a username and password."), 400
        try:
            user = create_user(store(), body.get("username"), body.get("password"))
        except DuplicateUsername as error:
            return jsonify(error=str(error)), 409
        except ValueError as error:
            return jsonify(error=str(error)), 400
        return signed_in(user, 201)

    @app.post("/api/login")
    def login():
        limited = throttle("login-ip", client_ip(), 30, 900)
        if limited:
            return limited
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error="Enter a username and password."), 400
        identity = login_identity(body.get("username"))
        if identity:
            limited = throttle("login-name", identity, 8, 900)
            if limited:
                return limited
        user = authenticate_user(store(), body.get("username"), body.get("password"))
        if not user:
            return jsonify(error="Username or password is incorrect."), 401
        return signed_in(user)

    @app.post("/api/logout")
    def logout():
        # An expired session can still clear its cookie; a tab for a different user cannot.
        user = current_user() if request.headers.get("X-Synergy-Account") else None
        if user and account_changed(user):
            return jsonify(error="Your session changed. Refresh the page before logging out."), 409
        end_session(store(), session_token())
        response = jsonify(ok=True)
        response.delete_cookie(app.config["ACCOUNT_COOKIE"], path="/",
                               secure=production, httponly=True, samesite="Lax")
        return response

    @app.get("/api/account")
    def account():
        user = current_user()
        return jsonify(user=user_payload(user) if user else None)

    @app.post("/api/account/beginner-guide")
    def beginner_guide():
        user = current_user()
        if not user:
            return jsonify(error="Log in to save your guide preference."), 401
        if account_changed(user):
            return jsonify(error="Your session changed. Log in again to save your guide preference."), 409
        mark_beginner_guide_seen(store(), user["id"])
        return jsonify(ok=True)

    @app.get("/api/history")
    def history():
        user = current_user()
        if not user:
            return jsonify(error="Log in to see your saved predictions."), 401
        if account_changed(user):
            return jsonify(error="Your session changed. Log in again to view your history."), 409
        before = request.args.get("before")
        if before is not None:
            if (not before.isascii() or not before.isdecimal() or len(before) > 19
                    or not 1 <= int(before) <= 2**63 - 1):
                return jsonify(error="Invalid history page."), 400
            before = int(before)
        rows, next_before = get_history(store(), user["id"], before)
        return jsonify(history=rows, next_before=next_before)

    @app.post("/api/history/delete")
    @app.post("/api/history/clear")
    def remove_history():
        user = current_user()
        if not user:
            return jsonify(error="Log in to manage your saved predictions."), 401
        if account_changed(user):
            return jsonify(error="Your session changed. Log in again to manage your history."), 409
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error="Send a valid history request."), 400
        record_id = body.get("id")
        if request.path.endswith("/delete"):
            if type(record_id) is not int or not 1 <= record_id <= 2**63 - 1:
                return jsonify(error="Invalid history record."), 400
        else:
            record_id = None
        delete_history(store(), user["id"], record_id)
        return jsonify(ok=True)

    @app.get("/")
    def home():
        return send_from_directory(app.static_folder, "index.html")

    @app.get("/style.css")
    def style():
        return send_from_directory(app.static_folder, "style.css")

    @app.get("/script.js")
    def script():
        return send_from_directory(app.static_folder, "script.js")

    @app.get("/comparison.js")
    def comparison_script():
        return send_from_directory(app.static_folder, "comparison.js")

    @app.get("/images/<path:filename>")
    def image_asset(filename):
        return send_from_directory(Path(app.static_folder) / "images", filename)

    @app.get("/fonts/<path:filename>")
    def font_asset(filename):
        return send_from_directory(Path(app.static_folder) / "fonts", filename)

    @app.get("/api/dashboard")
    def dashboard():
        try:
            return jsonify(get_dashboard_data())
        except RuntimeError as error:
            return jsonify(error=str(error)), 503

    @app.get("/health")
    @app.get("/healthz")
    def health():
        try:
            bundle = load_model()
            get_options()
            get_dashboard_data()
            db.ping()
        except RuntimeError:
            return jsonify(status="unavailable"), 503
        return jsonify(status="ready", release_id=bundle["release_id"])

    return app


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", debug=False, port=int(os.environ.get("PORT", "5000")))
