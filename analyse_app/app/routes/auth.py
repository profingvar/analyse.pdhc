"""SSO web login flow for analyse.pdhc (analysis-phase gated).

Ported from dashboard.pdhc/app/routes/auth.py (which itself mirrors
gateway.pdhc/app/web/auth.py). Provides the browser-facing
redirect → callback → session flow. On success the callback stores
``session['sso_token']``; the global before_request loader in ``app.auth``
re-validates that token against sso.pdhc on EVERY subsequent request
(Rule 11 — no blob cache), so an SSO-side logout locks the caller out
immediately. The callback admits only callers for whom
``has_analysis_access`` is True (SU admin OR professional with the 'analysis'
phase).

These ``/auth/*`` routes are PUBLIC (``app.auth._public_path``) so the login
handshake itself is reachable without a session.
"""
from __future__ import annotations

import hmac
import uuid
from urllib.parse import urlsplit

import requests as http_requests
from flask import (
    Blueprint, current_app, request, redirect, url_for, session, flash,
    render_template_string,
)

from app.auth import (
    initiate_sso_login, validate_sso_token, has_analysis_access,
    _upsert_local_user,
)

bp = Blueprint("auth", __name__, url_prefix="/auth")


def safe_next(target) -> str | None:
    """Reduce a post-login target to a same-origin relative path, or None.

    ``/auth/login?next=`` and the stored ``sso_next`` both end up in a
    redirect after login, so an absolute or protocol-relative URL here is an
    open redirect that hands a freshly logged-in user to another site
    (DEBT-34). Accepted: ``/path?query`` (not ``//`` or ``/\\``), and an
    absolute URL on THIS host, which is cut down to its path and query (the
    request loader stores ``request.url``, which is absolute)."""
    if not target or not isinstance(target, str):
        return None
    target = target.strip()
    if any(ord(c) < 0x20 or c == "\\" for c in target):
        return None
    parts = urlsplit(target)
    if parts.scheme or parts.netloc:
        if parts.scheme not in ("http", "https") \
                or parts.netloc.lower() != request.host.lower():
            return None
        path = parts.path or "/"
        return path + (f"?{parts.query}" if parts.query else "")
    if not target.startswith("/") or target.startswith("//"):
        return None
    return target


@bp.get("/login")
def login():
    if current_app.config.get("AUTH_MODE", "sso") == "off":
        return redirect(url_for("views.landing"))
    next_url = (
        safe_next(request.args.get("next"))
        or safe_next(session.pop("sso_next", None))
        or url_for("views.landing")
    )
    state = str(uuid.uuid4())
    session["sso_state"] = state
    session["sso_next"] = next_url
    return redirect(initiate_sso_login(next_url, state))


@bp.get("/callback")
def callback():
    if current_app.config.get("AUTH_MODE", "sso") == "off":
        return redirect(url_for("views.landing"))
    token = request.args.get("token")
    state = request.args.get("state") or ""
    if not token:
        flash("No token received from SSO.", "danger")
        return redirect(url_for("auth.login"))
    expected = session.pop("sso_state", None) or ""
    # A missing state on BOTH sides compared equal before (None == None), so
    # a callback with no session state and no state param was accepted —
    # login CSRF. Both must be present and match (DEBT-34).
    if not state or not expected or not hmac.compare_digest(
            state.encode("utf-8"), expected.encode("utf-8")):
        flash("Invalid state — please try again.", "danger")
        return redirect(url_for("auth.login"))
    blob = validate_sso_token(token)
    if not blob:
        flash("SSO token validation failed.", "danger")
        return redirect(url_for("auth.login"))
    if not has_analysis_access(blob):
        flash("Access denied — analysis phase membership required.", "danger")
        return redirect(url_for("auth.login"))
    _upsert_local_user(blob)
    session["sso_token"] = token
    session["access_blob"] = blob
    session.permanent = True
    next_url = (safe_next(session.pop("sso_next", None))
                or url_for("views.landing"))
    return redirect(next_url)


@bp.get("/logout")
def logout():
    token = session.get("sso_token")
    base = (current_app.config.get("SSO_BASE_URL") or "").rstrip("/")

    if token and current_app.config.get("AUTH_MODE", "sso") == "sso" and base:
        try:
            http_requests.post(
                f"{base}/api/auth/logout",
                headers={"Authorization": f"Bearer {token}"},
                timeout=5,
            )
        except Exception:
            current_app.logger.debug("SSO logout call failed (non-fatal)")

    session.clear()
    return redirect(url_for("auth.logged_out"))


@bp.get("/logged-out")
def logged_out():
    base = (current_app.config.get("SSO_BASE_URL") or "").rstrip("/")
    sso_logout_url = f"{base}/logout" if base else ""
    return render_template_string(LOGGED_OUT_PAGE, sso_logout_url=sso_logout_url)


LOGGED_OUT_PAGE = """\
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Logged out — analyse.pdhc</title>
<style>
  body { font-family: system-ui, sans-serif; display: flex; justify-content: center;
         align-items: center; min-height: 100vh; margin: 0; background: #f5f5f5; }
  .box { text-align: center; background: white; padding: 2rem 3rem; border-radius: 8px;
         box-shadow: 0 1px 4px rgba(0,0,0,.1); }
  a { color: #2563eb; text-decoration: none; font-weight: 600; }
  html { font-size: 15px; }
  :focus-visible { outline: 3px solid #2563eb; outline-offset: 2px; }
</style>
</head>
<body>
<div class="box">
  <h2>You have been logged out</h2>
  <p><a href="/">Log in again</a></p>
</div>
{% if sso_logout_url %}
<iframe name="sso_frame" style="display:none;"></iframe>
<form id="ssoLogout" method="post" action="{{ sso_logout_url }}" target="sso_frame">
</form>
<script>document.getElementById('ssoLogout').submit();</script>
{% endif %}
</body>
</html>
"""
