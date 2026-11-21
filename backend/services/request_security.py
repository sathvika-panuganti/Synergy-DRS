import ipaddress
import re

from flask import current_app, g, jsonify, request

from .account_service import get_session_user, use_rate_limit


def store():
    return current_app.extensions["accounts_db"]


def session_token():
    token = request.cookies.get(current_app.config["ACCOUNT_COOKIE"])
    return token if token and len(token) == 43 else None


def current_user():
    if "account_user" not in g:
        g.account_user = get_session_user(store(), session_token())
    return g.account_user


def account_changed(user, *, allow_guest=False):
    expected = request.headers.get("X-Synergy-Account")
    identity = str(user["id"]) if user else "guest" if allow_guest else None
    return expected is not None and expected != identity


def valid_request_key(key):
    return isinstance(key, str) and re.fullmatch(r"[a-zA-Z0-9_-]{16,80}", key) is not None


def client_ip():
    # Render's public Cloudflare edge replaces this header on incoming requests.
    address_text = request.remote_addr
    if current_app.config["TRUST_RENDER_CLIENT_IP"]:
        address_text = request.headers.get("CF-Connecting-IP") or address_text
    try:
        address = ipaddress.ip_address(address_text)
        if isinstance(address, ipaddress.IPv6Address):
            if address.ipv4_mapped:
                return str(address.ipv4_mapped)
            return str(ipaddress.ip_network(f"{address}/64", strict=False))
        return str(address)
    except ValueError:
        return "unknown"


def throttle(scope, identity, limit, seconds, *, cost=1):
    wait = use_rate_limit(store(), current_app.secret_key, scope, identity, limit, seconds, cost=cost)
    if wait:
        return jsonify(error="Too many requests. Please wait and try again."), 429, {"Retry-After": str(wait)}
    return None


def prediction_throttle(cost=1):
    return throttle("predict-ip", client_ip(), 30, 60, cost=cost)
