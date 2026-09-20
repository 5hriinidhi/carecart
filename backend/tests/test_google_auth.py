"""POST /auth/google — verify a Google ID token, find-or-create the account.

The Google token verifier is swapped for a fake (``set_google_verifier``) so
these tests never touch the network. Every case here is about what the *route*
does with a verified (or rejected) identity.
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.core.config import Settings, settings
from app.core.security import decode_access_token, hash_email, hash_phone
from app.models import RefreshToken, User
from app.services.google_auth import (
    GoogleAuthError,
    GoogleIdentity,
    RealGoogleVerifier,
    _identity_from_claims,
    set_google_verifier,
)

GOOGLE = "/api/v1/auth/google"
REFRESH = "/api/v1/auth/refresh"


class _FakeVerifier:
    """Maps a token string to an outcome: a GoogleIdentity, or an exception."""

    def __init__(self, outcomes: dict[str, object]) -> None:
        self._outcomes = outcomes

    def verify(self, id_token: str) -> GoogleIdentity:
        out = self._outcomes.get(id_token, GoogleAuthError("unknown token"))
        if isinstance(out, Exception):
            raise out
        assert isinstance(out, GoogleIdentity)
        return out


@pytest.fixture(autouse=True)
def _restore_verifier():
    yield
    set_google_verifier(None)


def _use(outcomes: dict[str, object]) -> None:
    set_google_verifier(_FakeVerifier(outcomes))


ALICE = GoogleIdentity(sub="google-sub-alice", email="Alice@Example.com", name="Alice A")


# --------------------------------------------------------------------- new user
def test_new_google_user_creates_account_and_issues_a_working_pair(client, db):
    _use({"tok-alice": ALICE})
    r = client.post(GOOGLE, json={"id_token": "tok-alice"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["is_new_user"] is True
    assert body["token_type"] == "bearer"
    assert body["access_token"] and body["refresh_token"]

    payload = decode_access_token(body["access_token"])
    user = db.scalar(select(User).where(User.id == payload["sub"]))
    assert user is not None
    assert user.google_sub == "google-sub-alice"
    assert user.phone_hash is None
    assert user.display_name == "Alice A"
    assert user.email == "Alice@Example.com"  # decrypts on read
    assert user.email_hash == hash_email("alice@example.com")  # normalised

    # a refresh-token row was written and the pair actually refreshes
    assert db.scalar(select(func.count()).select_from(RefreshToken).where(
        RefreshToken.user_id == user.id)) == 1
    r2 = client.post(REFRESH, json={"refresh_token": body["refresh_token"]})
    assert r2.status_code == 200, r2.text


# ---------------------------------------------------------------- returning user
def test_returning_google_user_is_not_flagged_new(client, db):
    _use({"tok-alice": ALICE})
    first = client.post(GOOGLE, json={"id_token": "tok-alice"})
    assert first.status_code == 200
    uid_first = decode_access_token(first.json()["access_token"])["sub"]

    second = client.post(GOOGLE, json={"id_token": "tok-alice"})
    assert second.status_code == 200, second.text
    assert second.json()["is_new_user"] is False
    assert decode_access_token(second.json()["access_token"])["sub"] == uid_first
    assert db.scalar(select(func.count()).select_from(User)) == 1


# ------------------------------------------------------------------- link path
def test_google_links_to_an_existing_account_matching_the_email(client, db):
    # An account that already carries this email_hash but no google_sub.
    existing = User(
        phone_hash=hash_phone("+919812345678"),
        email_hash=hash_email("alice@example.com"),
        display_name="Existing",
    )
    db.add(existing)
    db.flush()
    existing_id = existing.id

    _use({"tok-alice": ALICE})
    r = client.post(GOOGLE, json={"id_token": "tok-alice"})
    assert r.status_code == 200, r.text
    assert r.json()["is_new_user"] is False
    assert decode_access_token(r.json()["access_token"])["sub"] == str(existing_id)

    db.expire_all()
    linked = db.get(User, existing_id)
    assert linked.google_sub == "google-sub-alice"
    assert linked.email == "Alice@Example.com"  # backfilled
    assert linked.display_name == "Existing"  # not overwritten
    assert db.scalar(select(func.count()).select_from(User)) == 1


# --------------------------------------------------------------------- rejects
def test_unverified_or_bad_token_is_401(client):
    _use({"bad": GoogleAuthError("That Google sign-in could not be verified.")})
    assert client.post(GOOGLE, json={"id_token": "bad"}).status_code == 401
    # an id_token we have no outcome for also fails closed
    assert client.post(GOOGLE, json={"id_token": "never-seen"}).status_code == 401


def test_missing_id_token_is_422(client):
    assert client.post(GOOGLE, json={}).status_code == 422
    assert client.post(GOOGLE, json={"id_token": ""}).status_code == 422


def test_disabled_account_is_403(client, db):
    db.add(User(google_sub=ALICE.sub, email_hash=hash_email(ALICE.email), is_active=False))
    db.flush()
    _use({"tok-alice": ALICE})
    r = client.post(GOOGLE, json={"id_token": "tok-alice"})
    assert r.status_code == 403


def test_route_never_logs_the_email_or_sub(client, caplog):
    _use({"tok-alice": ALICE})
    with caplog.at_level("INFO"):
        client.post(GOOGLE, json={"id_token": "tok-alice"})
    blob = "\n".join(r.getMessage() for r in caplog.records)
    assert "Alice@Example.com" not in blob
    assert "alice@example.com" not in blob
    assert ALICE.sub not in blob


# ------------------------------------------------- verifier unit-level checks
def test_identity_from_claims_requires_a_verified_email():
    ok = {"iss": "https://accounts.google.com", "sub": "s", "email": "a@b.com",
          "email_verified": True, "name": "A"}
    assert _identity_from_claims(ok).sub == "s"
    # the legacy string form is tolerated
    assert _identity_from_claims({**ok, "email_verified": "true"}).sub == "s"

    for bad in (
        {**ok, "email_verified": False},
        {**ok, "email_verified": "false"},
        {k: v for k, v in ok.items() if k != "email_verified"},
        {**ok, "iss": "evil.example.com"},
        {k: v for k, v in ok.items() if k != "email"},
    ):
        with pytest.raises(GoogleAuthError):
            _identity_from_claims(bad)


def test_real_verifier_refuses_when_no_client_ids_configured(monkeypatch):
    monkeypatch.setattr(settings, "google_web_client_id", "", raising=False)
    monkeypatch.setattr(settings, "google_android_client_id", "", raising=False)
    with pytest.raises(GoogleAuthError):
        RealGoogleVerifier().verify("anything")


def test_google_web_client_id_is_an_optional_key_required_in_prod():
    names = [env for env, _present, _feat in settings.optional_key_status()]
    assert "GOOGLE_WEB_CLIENT_ID" in names

    prod = Settings(
        _env_file=None,  # hermetic: ignore the developer's local backend/.env
        environment="production",
        jwt_secret="a-real-long-secret-value-well-over-32-bytes",
        phone_hash_key="a-real-phone-pepper",
        cors_origins="https://app.carecart.example",
        otp_provider_api_key="x", claude_api_key="x",
        openfda_api_key="x", usda_fdc_api_key="x",
    )
    assert any("GOOGLE_WEB_CLIENT_ID" in p for p in prod.missing_required())
