"""analyse.pdhc — the GROUP / population + federated-events service.

The extracted group half of the old dashboard (docs/470_scoping.md). It hosts
the researcher/cohort engine and the gateway/monitor-facing federated
endpoints (``/api/v1/observations`` #291; ``/api/v1/stats`` /
``/api/v1/canonical`` / ``/api/v1/openehr`` #292). Gated on the ANALYSIS phase
(NOT care-delivery — that is dashboard). Federates its reads across CDR2–6,
presenting ``ANALYSE_PDHC_SERVICE_KEY`` as its CDR read identity.

The individual / point-of-care half (nurse + charts) lives in dashboard.pdhc —
none of it is here.
"""
import os
import logging
import re

from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix

from app.eps_env import eps_env
from app.extensions import db, migrate


def _parse_cdr_endpoints(raw_env: str) -> list[dict]:
    """Parse the comma-separated ``CDR_ENDPOINTS`` env into the list-of-dicts
    shape the federation expects. Mirrors dashboard.pdhc's create_app.

    Each item is either a plain URL (``https://cdr2.pdhc.se`` — cdr_id pulled
    from the ``cdrN.pdhc.se`` hostname) or ``<id>=<url>`` (explicit id, for
    loopback/internal URLs that lack a public hostname, e.g.
    ``cdr2=http://127.0.0.1:9146``)."""
    out: list[dict] = []
    for chunk in (raw_env or "").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "=" in chunk and not chunk.startswith("http"):
            cdr_id, _, url = chunk.partition("=")
            cdr_id = cdr_id.strip()
            url = url.strip().rstrip("/")
        else:
            url = chunk.rstrip("/")
            m = re.search(r"cdr(\d+)\.pdhc\.se", url)
            cdr_id = f"cdr{m.group(1)}" if m else url
        if not url or not cdr_id:
            continue
        out.append({"cdr_id": cdr_id, "base_url": url})
    return out


#: SECRET_KEY values that are templates or dev fallbacks, never real keys.
PLACEHOLDER_SECRET_KEYS = frozenset({
    "", "dev", "development", "change-me", "changeme", "change_me",
    "<generate>", "generate", "secret", "secret-key", "secret_key",
    "test", "test-secret", "please-change", "replace-me", "xxx",
})

#: A real key is generated with secrets.token_urlsafe(48) (64 chars).
MIN_SECRET_KEY_LENGTH = 16


def _is_dev_or_test(app: Flask) -> bool:
    """True only for an explicit test run or an explicit local dev run.

    Production is the default: nothing has to be set to be safe, and
    something has to be set deliberately to be unsafe (INV-04, DEBT-34)."""
    if app.config.get("TESTING"):
        return True
    return os.environ.get("ANALYSE_ENV", "").strip().lower() == "development"


def _enforce_boot_guards(app: Flask) -> None:
    """Fail closed at boot (INV-04 / DEBT-34).

    Outside tests and ANALYSE_ENV=development the service refuses to start
    with AUTH_MODE other than ``sso`` (``off`` loads a dev SU blob for every
    request) or with an empty/placeholder/short SECRET_KEY (anyone could
    forge the session cookie that carries the SSO token)."""
    if _is_dev_or_test(app):
        return
    mode = str(app.config.get("AUTH_MODE") or "").strip().lower()
    if mode != "sso":
        raise RuntimeError(
            f"AUTH_MODE={mode or '<empty>'!s} refused: production requires "
            "AUTH_MODE=sso. AUTH_MODE=off is for local dev only; set "
            "ANALYSE_ENV=development to use it on a workstation.")
    key = str(app.config.get("SECRET_KEY") or "").strip()
    if key.lower() in PLACEHOLDER_SECRET_KEYS \
            or len(key) < MIN_SECRET_KEY_LENGTH:
        raise RuntimeError(
            "SECRET_KEY refused: empty, a placeholder, or shorter than "
            f"{MIN_SECRET_KEY_LENGTH} characters. Generate one with "
            "python3 -c 'import secrets; print(secrets.token_urlsafe(48))'.")


def create_app(config=None) -> Flask:
    app = Flask(__name__)

    app.config.from_mapping(
        # No "dev" fallback: an unset key stays empty and the boot guard
        # refuses it outside dev/test (DEBT-34).
        SECRET_KEY=os.environ.get("SECRET_KEY")
        or os.environ.get("FLASK_SECRET_KEY")
        or "",
        DATABASE_URL=os.environ.get("DATABASE_URL", ""),
        # Fail closed: an unset AUTH_MODE means sso, never off (INV-04).
        AUTH_MODE=os.environ.get("AUTH_MODE", "").strip() or "sso",
    )
    if config:
        app.config.update(config)
    _enforce_boot_guards(app)
    if not app.config.get("SECRET_KEY"):
        # Dev/test only (the guard above refused this otherwise): a random
        # per-process key, so sessions work but nothing predictable signs them.
        import secrets
        app.config["SECRET_KEY"] = secrets.token_urlsafe(32)

    # nginx terminates TLS and proxies to gunicorn (one hop). Trust exactly
    # one X-Forwarded-For/-Proto/-Host so url_for(_external=True), the SSO
    # callback and same-origin checks see https://analyse.pdhc.se, not the
    # loopback address (DEBT-34).
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    app.config["SQLALCHEMY_DATABASE_URI"] = (
        app.config.get("DATABASE_URL") or "sqlite:///:memory:"
    )
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

    # ---- #816: session cookie hardening ------------------------------
    # This cookie carries the SSO token and the access blob. nginx terminates
    # TLS and proxies plain HTTP to gunicorn, so Flask sees an http request
    # and cannot infer Secure; it has to be set deliberately. The vhost's
    # `return 301 https://` does not close the gap — a browser holding a
    # non-Secure cookie attaches it to the cleartext request and only THEN
    # gets the redirect. HSTS prevents that first request and is absent from
    # analyse.pdhc.se.conf (operator-only, #816 Part B).
    #
    # Read AFTER the `config` override above, so a test passing AUTH_MODE in
    # the mapping gets a consistent answer.
    #
    # SESSION_COOKIE_SECURE in the environment overrides it, for debugging a
    # logged-in page on 127.0.0.1:9110 through an ssh forward, which is plain
    # HTTP. An EMPTY value counts as unset, not false.
    _cookie_secure = os.environ.get("SESSION_COOKIE_SECURE", "").strip()
    app.config["SESSION_COOKIE_SECURE"] = (
        _cookie_secure.lower() in ("1", "true", "yes") if _cookie_secure
        else app.config.get("AUTH_MODE", "sso") != "off")
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    # 'Lax', NOT 'Strict', and load-bearing: SSO login finishes with a
    # top-level GET redirect from sso.pdhc.se back to this service's
    # callback. Lax sends the cookie on a top-level navigation; Strict
    # withholds it and breaks login with no error anyone can read.
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

    # --- SSO (analysis-phase bearer validation + web login) ---------------
    app.config.setdefault("SSO_BASE_URL", os.environ.get("SSO_BASE_URL", ""))
    app.config.setdefault("SSO_CLIENT_ID", os.environ.get("SSO_CLIENT_ID", ""))
    app.config.setdefault(
        "SSO_CLIENT_SECRET", os.environ.get("SSO_CLIENT_SECRET", ""))
    app.config.setdefault(
        "SSO_CALLBACK_URL", os.environ.get("SSO_CALLBACK_URL", ""))

    # --- Inbound service-key callers (KNOWN_SERVICES) ---------------------
    # gateway.pdhc (#291) calls the federated endpoints service-to-service and
    # presents its OWN key. MONITOR_PDHC_SERVICE_KEY was read here until #727
    # removed that identity; nothing reads it now, so the variable is inert
    # wherever it is still set in the environment.
    app.config.setdefault(
        "GATEWAY_PDHC_SERVICE_KEY",
        os.environ.get("GATEWAY_PDHC_SERVICE_KEY", ""))

    # --- analyse's OWN outbound read identity to CDR2–6 -------------------
    app.config.setdefault(
        "ANALYSE_PDHC_SERVICE_KEY",
        os.environ.get("ANALYSE_PDHC_SERVICE_KEY", ""))

    # --- CDR federation ---------------------------------------------------
    # CDR_ENDPOINTS may be supplied by config (tests pass a list of dicts) or
    # parsed from the comma-separated env var.
    if "CDR_ENDPOINTS" not in app.config:
        app.config["CDR_ENDPOINTS"] = _parse_cdr_endpoints(
            os.environ.get("CDR_ENDPOINTS", ""))
    try:
        app.config.setdefault(
            "CDR_FANOUT_TIMEOUT",
            float(os.environ.get("CDR_FANOUT_TIMEOUT", "15")))
    except ValueError:
        app.config.setdefault("CDR_FANOUT_TIMEOUT", 15.0)

    # --- Consent join (ips.pdhc analysis-filter, research reads) ----------
    # #1022: EPS_BASE_URL first, IPS_BASE_URL as the deprecated fallback.
    app.config.setdefault("IPS_BASE_URL", eps_env("BASE_URL", ""))
    # #758: plan.pdhc, for concept display names on the researcher inventory.
    # Declared here because a variable that exists in .env and not in config is
    # read as absent — exactly how IPS_API_KEY sat unused below.
    app.config.setdefault("PLAN_BASE_URL", os.environ.get("PLAN_BASE_URL", ""))
    # IPS_API_KEY was READ from config (node/service.py, node/reader.py) but
    # never PUT there from the environment, so #719's operator instruction —
    # "the key then goes in analyse.pdhc .env as IPS_API_KEY" — could not
    # possibly work: the variable reached the container and the app never looked
    # at it. The smoke then reported "IPS_API_KEY is not configured", which was
    # true of the config and false of the environment, and sent the operator
    # looking at the .env they had just correctly edited.
    # ips reads ONLY `Authorization: ApiKey <key>` (see infra_ips_auth_header_scheme).
    # #1022: EPS_API_KEY first, IPS_API_KEY as the deprecated fallback.
    app.config.setdefault("IPS_API_KEY", eps_env("API_KEY", ""))

    # --- Federation roles (#684 / AN-12) ----------------------------------
    # ONE deployable runs either role; the role comes from config, not from a
    # separate image. "both" is the local-dev default and is what the test
    # harness uses; a real deployment sets one node per CDR plus one
    # coordinator.
    app.config.setdefault(
        "ANALYSE_ROLE", os.environ.get("ANALYSE_ROLE", "both"))
    # The shared secret sealing the coordinator<->node wire. Deliberately not
    # defaulted: a transport secret with a fallback value ships to production
    # working, and then the signature attests nothing.
    app.config.setdefault(
        "ANALYSE_TRANSPORT_SECRET",
        os.environ.get("ANALYSE_TRANSPORT_SECRET", ""))
    # Coordinator side: "<node_id>=<url>,..." or a mapping supplied by tests.
    app.config.setdefault(
        "ANALYSE_PROJECT_ID", os.environ.get("ANALYSE_PROJECT_ID", ""))
    if "ANALYSE_NODES" not in app.config:
        app.config["ANALYSE_NODES"] = os.environ.get("ANALYSE_NODES", "")
    # Node side: this node's own policy file and pinned cohort.
    app.config.setdefault(
        "ANALYSE_NODE_POLICY", os.environ.get("ANALYSE_NODE_POLICY", ""))
    app.config.setdefault(
        "ANALYSE_NODE_COHORT", os.environ.get("ANALYSE_NODE_COHORT"))
    app.config.setdefault(
        "ANALYSE_NODE_COHORT_FROM_CDR",
        os.environ.get("ANALYSE_NODE_COHORT_FROM_CDR", ""))
    app.config.setdefault(
        "ANALYSE_ALLOW_LIVE_DATA",
        os.environ.get("ANALYSE_ALLOW_LIVE_DATA", "").lower()
        in ("1", "true", "yes"))
    try:
        app.config.setdefault(
            "ANALYSE_NODE_TIMEOUT",
            float(os.environ.get("ANALYSE_NODE_TIMEOUT", "60")))
    except ValueError:
        app.config.setdefault("ANALYSE_NODE_TIMEOUT", 60.0)

    # --- Disclosures to record.pdhc (#1058) --------------------------------
    # Public subdomain (https://record.pdhc.se). Deliberately NO default: unset
    # reads as unset and every send fails by name, "record_not_configured:
    # RECORD_BASE_URL unset" — never a loopback guess. The export itself is
    # unaffected either way; rows wait in disclosure_outbox.
    app.config.setdefault(
        "RECORD_BASE_URL", os.environ.get("RECORD_BASE_URL", "").strip())
    app.config.setdefault(
        "RECORD_DISCLOSURE_KEY",
        os.environ.get("RECORD_DISCLOSURE_KEY", "").strip())
    # thread (default) | inline | off — see app.disclosure.send_after_commit.
    app.config.setdefault(
        "DISCLOSURE_SEND_MODE",
        os.environ.get("DISCLOSURE_SEND_MODE", "thread").strip() or "thread")

    db.init_app(app)
    # Import models so Alembic autogenerate + create_all see every table.
    from app import models  # noqa: F401
    migrate.init_app(app, db)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    from app.auth import register_cli, install_request_loader
    register_cli(app)
    install_request_loader(app)

    # Blueprints.
    from app.api.health import bp as health_bp
    from app.routes.auth import bp as auth_bp
    from app.routes.views import bp as views_bp
    from app.routes.researcher import (
        bp as researcher_bp,
        register_export_audit_cli,
    )
    # #291 — gateway-facing federated observations search.
    from app.analyse.observations_search import bp as observations_search_bp
    # #292 — federated auxiliary endpoints (row-count stats, canonical-table
    # query, openEHR composition search).
    from app.analyse.stats import bp as analyse_stats_bp
    from app.analyse.canonical import bp as analyse_canonical_bp
    from app.analyse.openehr import bp as analyse_openehr_bp

    app.register_blueprint(health_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(views_bp)
    app.register_blueprint(researcher_bp)
    # #722 — the coordinator's web surface. app/ui/ (Phase 3, #655-#658) was
    # built, tested and reachable by nothing because the coordinator had only
    # a CLI; #688's usability acceptance could not be performed at all.
    from app.routes.analysis import bp as analysis_bp
    app.register_blueprint(analysis_bp)
    app.register_blueprint(observations_search_bp)
    app.register_blueprint(analyse_stats_bp)
    app.register_blueprint(analyse_canonical_bp)
    app.register_blueprint(analyse_openehr_bp)

    # The node surface exists only where this deployment IS a node. A
    # coordinator that also served /api/v1/node/run would be a second, quieter
    # way into the data, reachable by anyone holding the transport secret.
    if str(app.config.get("ANALYSE_ROLE", "both")).lower() in ("node", "both"):
        from app.routes.node_api import bp as node_api_bp
        app.register_blueprint(node_api_bp)

    register_export_audit_cli(app)
    # #1058: `flask send-disclosures` — retry + backfill to record.pdhc.
    from app.disclosure import register_cli as register_disclosure_cli
    register_disclosure_cli(app)
    # #644: `flask spec-schema` regenerates the JSON Schema artefact from the
    # models, so the committed schema cannot drift from what it describes.
    from app.cli import register_spec_cli
    register_spec_cli(app)
    # #649: the analyse CLI — validate, run, dry-run, sources.
    from app.cli_analyse import register as register_analyse_cli
    register_analyse_cli(app)

    return app
