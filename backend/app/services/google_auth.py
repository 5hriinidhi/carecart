"""Google sign-in — verify a Google ID token and hand back the identity.

The Android app runs the Google account picker, gets an **ID token** (a signed
JWT), and POSTs it to ``/auth/google``. Here we check that token is genuine:

  * RS256 signature against Google's published JWKS (keys are cached),
  * ``aud`` is one of *our* OAuth client IDs,
  * ``iss`` is Google,
  * not expired (PyJWT enforces ``exp``),
  * ``email_verified`` is true — we only ever link accounts by a verified email.

No secret is involved: verification is public-key only. The token, the address
and the ``sub`` are never logged.

``get_google_verifier()`` is an injectable seam (mirrors
``otp_sender.get_otp_sender``) so tests swap in a fake and never touch the
network.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import jwt
from jwt import PyJWKClient

from app.core.config import settings

_GOOGLE_ISSUERS = {"accounts.google.com", "https://accounts.google.com"}
_GOOGLE_JWKS_URI = "https://www.googleapis.com/oauth2/v3/certs"


class GoogleAuthError(RuntimeError):
    """The ID token is missing, malformed, untrusted, or fails a claim check.

    The route maps this to 401. The message is deliberately generic — nothing
    about it identifies the caller.
    """


@dataclass(frozen=True)
class GoogleIdentity:
    sub: str
    email: str
    name: str | None


class GoogleVerifier(Protocol):
    def verify(self, id_token: str) -> GoogleIdentity: ...


def _accepted_audiences() -> list[str]:
    return [
        c
        for c in (settings.google_web_client_id, settings.google_android_client_id)
        if c
    ]


class RealGoogleVerifier:
    """Verifies against Google's live JWKS. One cached ``PyJWKClient`` per
    process keeps key fetches rare."""

    def __init__(self) -> None:
        self._jwks = PyJWKClient(_GOOGLE_JWKS_URI, cache_keys=True, timeout=10)

    def verify(self, id_token: str) -> GoogleIdentity:
        audiences = _accepted_audiences()
        if not audiences:
            raise GoogleAuthError("Google sign-in is not configured on this server.")

        try:
            signing_key = self._jwks.get_signing_key_from_jwt(id_token)
            claims = jwt.decode(
                id_token,
                signing_key.key,
                algorithms=["RS256"],
                audience=audiences,
                options={"require": ["aud", "iss", "exp", "sub"]},
            )
        except (jwt.InvalidTokenError, jwt.PyJWKClientError) as exc:
            raise GoogleAuthError("That Google sign-in could not be verified.") from exc

        return _identity_from_claims(claims)


def _identity_from_claims(claims: dict) -> GoogleIdentity:
    if claims.get("iss") not in _GOOGLE_ISSUERS:
        raise GoogleAuthError("That Google sign-in could not be verified.")
    # Google's ID token sends this as a JSON boolean; tolerate the legacy string.
    if claims.get("email_verified") not in (True, "true"):
        raise GoogleAuthError("That Google account has no verified email address.")
    sub = claims.get("sub")
    email = claims.get("email")
    if not sub or not email:
        raise GoogleAuthError("That Google sign-in was missing required details.")
    name = (claims.get("name") or "").strip() or None
    return GoogleIdentity(sub=str(sub), email=str(email), name=name)


_verifier: GoogleVerifier | None = None


def get_google_verifier() -> GoogleVerifier:
    global _verifier
    if _verifier is None:
        _verifier = RealGoogleVerifier()
    return _verifier


def set_google_verifier(verifier: GoogleVerifier | None) -> None:
    """Test seam: install a fake verifier, or pass ``None`` to restore the real one."""
    global _verifier
    _verifier = verifier
