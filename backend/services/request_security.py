import ipaddress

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


def throttle(scope, identity, limit, seconds):
    wait = use_rate_limit(store(), current_app.secret_key, scope, identity, limit, seconds)
    if wait:
        return jsonify(error="Too many requests. Please wait and try again."), 429, {"Retry-After": str(wait)}
    return None
