"""QC batch 2 hardening (DEBT-34, DEBT-35), 2026-12-29.

Covers:
  * boot guards — AUTH_MODE other than sso and an empty/placeholder SECRET_KEY
    refuse to start outside tests and ANALYSE_ENV=development; unset
    AUTH_MODE means sso; ProxyFix is installed;
  * the service-key check compares in constant time and fails closed on an
    unset key;
  * /auth/login?next= and the stored sso_next only ever redirect same-origin;
    a callback with no state on either side is refused;
  * the legacy row-level endpoints (boxplot, scatter, export) return 410
    without touching the federation;
  * cohorts are owner-scoped: a researcher lists and reads only their own,
    an SU admin sees all.
"""
from __future__ import annotations

import pytest
from werkzeug.middleware.proxy_fix import ProxyFix

from app import create_app
from app.models import Cohort, db
from tests.conftest import make_app

GOOD_KEY = "k" * 48


@pytest.fixture
def prod_env(monkeypatch):
    """A process environment that looks like the server: no dev/test escape."""
    for var in ("ANALYSE_ENV", "AUTH_MODE", "SECRET_KEY", "FLASK_SECRET_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("DATABASE_URL", "sqlite:///:memory:")
    return monkeypatch


# --- boot guards -------------------------------------------------------------

def test_auth_mode_off_is_refused_in_production(prod_env):
    with pytest.raises(RuntimeError, match="AUTH_MODE=off refused"):
        create_app({"AUTH_MODE": "off", "SECRET_KEY": GOOD_KEY})


def test_unknown_auth_mode_is_refused_in_production(prod_env):
    with pytest.raises(RuntimeError, match="AUTH_MODE"):
        create_app({"AUTH_MODE": "none", "SECRET_KEY": GOOD_KEY})


def test_auth_mode_off_from_environment_is_refused(prod_env):
    prod_env.setenv("AUTH_MODE", "off")
    prod_env.setenv("SECRET_KEY", GOOD_KEY)
    with pytest.raises(RuntimeError, match="AUTH_MODE=off refused"):
        create_app()


def test_unset_auth_mode_defaults_to_sso(prod_env):
    prod_env.setenv("SECRET_KEY", GOOD_KEY)
    app = create_app()
    assert app.config["AUTH_MODE"] == "sso"


@pytest.mark.parametrize("key", [
    "", "dev", "DEV", "change-me", "changeme", "<generate>", "secret",
    "test-secret", "x" * 15])  # last one: real-looking but too short
def test_placeholder_or_short_secret_key_is_refused(prod_env, key):
    with pytest.raises(RuntimeError, match="SECRET_KEY refused"):
        create_app({"AUTH_MODE": "sso", "SECRET_KEY": key})


def test_unset_secret_key_is_refused_not_defaulted_to_dev(prod_env):
    with pytest.raises(RuntimeError, match="SECRET_KEY refused"):
        create_app({"AUTH_MODE": "sso"})


def test_real_configuration_boots(prod_env):
    app = create_app({"AUTH_MODE": "sso", "SECRET_KEY": GOOD_KEY})
    assert app.config["AUTH_MODE"] == "sso"


def test_development_env_allows_auth_mode_off(prod_env):
    prod_env.setenv("ANALYSE_ENV", "development")
    app = create_app({"AUTH_MODE": "off"})
    # No "dev" fallback even here: an unset key becomes a random one.
    assert app.config["SECRET_KEY"] not in ("", "dev")
    assert len(app.config["SECRET_KEY"]) >= 32


def test_testing_flag_allows_auth_mode_off(prod_env):
    app = create_app({"TESTING": True, "AUTH_MODE": "off",
                      "SECRET_KEY": "test-secret"})
    assert app.config["AUTH_MODE"] == "off"


def test_proxyfix_trusts_one_hop():
    app = make_app()
    assert isinstance(app.wsgi_app, ProxyFix)
    assert (app.wsgi_app.x_for, app.wsgi_app.x_proto, app.wsgi_app.x_host) \
        == (1, 1, 1)


def test_proxyfix_makes_forwarded_proto_and_host_visible():
    app = make_app()
    seen = {}

    @app.get("/_qc_probe")
    def _probe():
        from flask import request
        seen["url"] = request.url
        return "ok"

    app.test_client().get("/_qc_probe", headers={
        "X-Forwarded-Proto": "https", "X-Forwarded-Host": "analyse.pdhc.se"})
    assert seen["url"] == "https://analyse.pdhc.se/_qc_probe"


# --- service key: constant time, fail closed ---------------------------------

def _outcome(app, headers):
    from app.auth import _service_key_outcome
    with app.test_request_context("/api/v1/stats", headers=headers):
        return _service_key_outcome(app)


def test_service_key_uses_compare_digest(monkeypatch):
    import app.auth as auth_mod
    calls = []
    real = auth_mod.hmac.compare_digest

    def spy(a, b):
        calls.append((a, b))
        return real(a, b)
    monkeypatch.setattr(auth_mod.hmac, "compare_digest", spy)
    app = make_app(GATEWAY_PDHC_SERVICE_KEY="right-key")
    assert _outcome(app, {"X-Source-Service": "gateway.pdhc",
                          "X-Service-Key": "right-key"}) is True
    assert _outcome(app, {"X-Source-Service": "gateway.pdhc",
                          "X-Service-Key": "wrong-key"}) is False
    assert len(calls) == 2


def test_service_key_fails_closed_when_expected_is_unset():
    app = make_app(GATEWAY_PDHC_SERVICE_KEY="")
    assert _outcome(app, {"X-Source-Service": "gateway.pdhc",
                          "X-Service-Key": "anything"}) is False


def test_wrong_service_key_is_403_over_http():
    app = make_app(GATEWAY_PDHC_SERVICE_KEY="right-key")
    r = app.test_client().get("/api/cohort", headers={
        "X-Source-Service": "gateway.pdhc", "X-Service-Key": "wrong-key"})
    assert r.status_code == 403


# --- /auth/login?next= open redirect ----------------------------------------

@pytest.fixture
def sso_app():
    return make_app(AUTH_MODE="sso", SSO_BASE_URL="https://sso.pdhc.se",
                    SSO_CLIENT_ID="analyse", SSO_CLIENT_SECRET="x",
                    SSO_CALLBACK_URL="https://analyse.pdhc.se/auth/callback")


def _stored_next(client, nxt):
    client.get("/auth/login", query_string={"next": nxt})
    with client.session_transaction() as sess:
        return sess.get("sso_next")


@pytest.mark.parametrize("evil", [
    "https://evil.example/phish",
    "http://evil.example",
    "//evil.example/x",
    "/\\evil.example",
    "\\\\evil.example",
    "javascript:alert(1)",
    "evil.example/x",
    "https://localhost.evil.example/",
    "/ok\r\nSet-Cookie: x=1",
])
def test_login_next_rejects_off_origin_targets(sso_app, evil):
    assert _stored_next(sso_app.test_client(), evil) == "/"


@pytest.mark.parametrize("good,stored", [
    ("/analysis", "/analysis"),
    ("/analysis/question?measure=hba1c", "/analysis/question?measure=hba1c"),
    ("http://localhost/analysis?x=1", "/analysis?x=1"),
])
def test_login_next_keeps_same_origin_paths(sso_app, good, stored):
    assert _stored_next(sso_app.test_client(), good) == stored


def test_callback_never_redirects_off_origin(sso_app, monkeypatch):
    blob = {"user_guid": "u", "user_type": "professional", "is_su_admin": True,
            "session_phases": ["analysis"], "affiliations": []}
    monkeypatch.setattr("app.routes.auth.validate_sso_token", lambda t: blob)
    monkeypatch.setattr("app.routes.auth._upsert_local_user", lambda b: None)
    client = sso_app.test_client()
    with client.session_transaction() as sess:
        sess["sso_state"] = "st"
        sess["sso_next"] = "https://evil.example/"
    r = client.get("/auth/callback?token=t&state=st")
    assert r.status_code == 302
    assert r.location in ("/", "http://localhost/")


def test_callback_without_state_on_either_side_is_refused(sso_app, monkeypatch):
    called = []
    monkeypatch.setattr("app.routes.auth.validate_sso_token",
                        lambda t: called.append(t) or {"is_su_admin": True})
    client = sso_app.test_client()
    r = client.get("/auth/callback?token=t")
    assert r.status_code == 302 and "/auth/login" in r.location
    assert called == []
    with client.session_transaction() as sess:
        assert "sso_token" not in sess


def test_callback_with_empty_state_is_refused(sso_app, monkeypatch):
    monkeypatch.setattr("app.routes.auth.validate_sso_token",
                        lambda t: {"is_su_admin": True})
    client = sso_app.test_client()
    with client.session_transaction() as sess:
        sess["sso_state"] = ""
    r = client.get("/auth/callback?token=t&state=")
    assert "/auth/login" in r.location
    with client.session_transaction() as sess:
        assert "sso_token" not in sess


# --- legacy row-level endpoints: 410 -----------------------------------------

CODE = "https://termbank.pdhc.se/CodeSystem/loinc/4548-4"


def _add_cohort(app, guid, owner):
    with app.app_context():
        db.session.add(Cohort(guid=guid, filter={"cdr_ids": []},
                              members=["p1", "p2"], n=2, owner_label=owner))
        db.session.commit()


@pytest.mark.parametrize("path", [
    "/api/cohort/{cid}/variable/" + CODE + "/boxplot",
    "/api/cohort/{cid}/scatter?x=" + CODE + "&y=" + CODE,
    "/api/cohort/{cid}/export?format=csv&variables=" + CODE,
])
def test_legacy_row_level_endpoints_are_gone(monkeypatch, path):
    from app.routes import researcher as r

    def boom(*a, **k):
        raise AssertionError("a disabled endpoint reached the federation")
    monkeypatch.setattr(r, "fanout", boom)
    monkeypatch.setattr(r, "_get_cohort_or_404", boom)
    app = make_app()
    cid = "c0c0c0c0-0000-4000-8000-0000000000aa"
    _add_cohort(app, cid, "00000000-0000-0000-0000-000000000000")
    resp = app.test_client().get(path.format(cid=cid))
    assert resp.status_code == 410
    body = resp.get_json()
    assert body["error"] == "gone" and "k=5" in body["message"]


def test_histogram_and_trend_are_not_disabled(monkeypatch):
    """Control: only the three row-level routes are gone."""
    app = make_app()
    cid = "c0c0c0c0-0000-4000-8000-0000000000ab"
    _add_cohort(app, cid, "x")
    from app.routes import researcher as r
    from app.analyse.federation import FanoutResponse
    monkeypatch.setattr(r, "fanout", lambda *a, **k: FanoutResponse(
        mode="complete", results=[], succeeded=[], failed=[]))
    c = app.test_client()
    assert c.get(f"/api/cohort/{cid}/variable/{CODE}/histogram").status_code == 200
    assert c.get(f"/api/cohort/{cid}/trend?canonical={CODE}").status_code == 200


# --- cohort ownership ----------------------------------------------------------

USER_A = "aaaaaaaa-0000-4000-8000-00000000000a"
USER_B = "bbbbbbbb-0000-4000-8000-00000000000b"
COHORT_A = "c0c0c0c0-0000-4000-8000-00000000000a"
COHORT_B = "c0c0c0c0-0000-4000-8000-00000000000b"
COHORT_NONE = "c0c0c0c0-0000-4000-8000-00000000000c"


def _researcher(guid, admin=False):
    return {"user_guid": guid, "email": f"{guid}@clinic",
            "user_type": "professional", "is_su_admin": admin,
            "session_phases": ["analysis"],
            "affiliations": [{"role": "researcher", "org_guid": "org-1"}]}


@pytest.fixture
def owned(monkeypatch):
    """An sso app with cohorts owned by A, by B and by nobody. Returns a
    function that gives a client logged in as the given blob."""
    app = make_app(AUTH_MODE="sso", SSO_BASE_URL="https://sso.pdhc.se")
    _add_cohort(app, COHORT_A, USER_A)
    _add_cohort(app, COHORT_B, USER_B)
    _add_cohort(app, COHORT_NONE, None)
    from app.routes import researcher as r
    from app.analyse.federation import FanoutResponse
    monkeypatch.setattr(r, "fanout", lambda *a, **k: FanoutResponse(
        mode="complete", results=[], succeeded=[], failed=[]))

    def login_as(blob):
        monkeypatch.setattr("app.auth.validate_sso_token", lambda t: blob)
        client = app.test_client()
        with client.session_transaction() as sess:
            sess["sso_token"] = "tok"
        return client
    return login_as


def test_researcher_lists_only_own_cohorts(owned):
    c = owned(_researcher(USER_A))
    r = c.get("/api/cohort")
    assert r.status_code == 200
    assert [x["cohort_id"] for x in r.get_json()["cohorts"]] == [COHORT_A]


def test_researcher_reads_own_cohort(owned):
    c = owned(_researcher(USER_A))
    r = c.get(f"/api/cohort/{COHORT_A}/variable/{CODE}/histogram")
    assert r.status_code == 200


@pytest.mark.parametrize("other", [COHORT_B, COHORT_NONE])
def test_researcher_cannot_read_another_cohort(owned, other):
    c = owned(_researcher(USER_A))
    r = c.get(f"/api/cohort/{other}/variable/{CODE}/histogram")
    # 404, not 403: a guessed id does not confirm the cohort exists.
    assert r.status_code == 404
    r = c.get(f"/api/cohort/{other}/trend?canonical={CODE}")
    assert r.status_code == 404


def test_su_admin_sees_every_cohort(owned):
    c = owned(_researcher(USER_B, admin=True))
    ids = {x["cohort_id"] for x in c.get("/api/cohort").get_json()["cohorts"]}
    assert ids == {COHORT_A, COHORT_B, COHORT_NONE}
    assert c.get(
        f"/api/cohort/{COHORT_A}/variable/{CODE}/histogram").status_code == 200


def test_new_cohort_is_owned_by_its_creator(owned):
    c = owned(_researcher(USER_B))
    r = c.post("/api/cohort", json={"cdr_ids": [], "demographics": {}})
    assert r.status_code == 201, r.get_data(as_text=True)[:300]
    new_id = r.get_json()["cohort_id"]
    ids = [x["cohort_id"] for x in c.get("/api/cohort").get_json()["cohorts"]]
    assert set(ids) == {COHORT_B, new_id}
    other = owned(_researcher(USER_A))
    assert other.get(
        f"/api/cohort/{new_id}/variable/{CODE}/histogram").status_code == 404
