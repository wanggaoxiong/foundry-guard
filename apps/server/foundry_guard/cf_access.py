"""
Cloudflare Access identity binding (pure-python RS256 JWT verification, zero new dependencies).

When both `FG_CF_ACCESS_TEAM_DOMAIN` (e.g. `acme.cloudflareaccess.com`) and `FG_CF_ACCESS_AUD`
(the Access application AUD tag) are set, employee-facing endpoints that can lead to a raw Virtual Key
(`/api/v1/onboarding/redeem`, `/api/v1/me/rotate-key`, `/api/v1/me/regenerate-bootstrap`) require a
verified Access JWT whose `email` matches the invited / authenticated principal.

Security notes:
  - The `Cf-Access-Authenticated-User-Email` header is NEVER trusted on its own (any client can forge it
    when the origin is reachable without Access); only the signed `Cf-Access-Jwt-Assertion` header
    (fallback: `CF_Authorization` cookie) is accepted.
  - Signature: RSASSA-PKCS1-v1_5 with SHA-256 (`alg=RS256`), verified with `pow(sig, e, n)` and a
    constant-time comparison against the full EMSA-PKCS1-v1_5 encoding (DigestInfo-prefixed).
  - JWKS is fetched from `https://{team_domain}/cdn-cgi/access/certs` and cached for 1 hour
    (refetched once on unknown `kid` to follow key rotation).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import threading
import time
from typing import Any, Callable

logger = logging.getLogger("foundry_guard.cf_access")

JWKS_CACHE_TTL_SEC = 3600.0
CLOCK_SKEW_SEC = 60
# DER encoding of DigestInfo{ AlgorithmIdentifier{ sha256, NULL }, OCTET STRING(32) } (RFC 8017 §9.2 note 1)
SHA256_DIGEST_INFO_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")

_jwks_lock = threading.Lock()
_jwks_cache: dict[str, tuple[float, dict[str, tuple[int, int]]]] = {}
# Test hook / override: callable(team_domain) -> JWKS dict ({"keys": [...]})
_jwks_fetcher_override: Callable[[str], dict[str, Any]] | None = None


def _team_domain() -> str:
    raw = (os.environ.get("FG_CF_ACCESS_TEAM_DOMAIN") or "").strip()
    raw = raw.removeprefix("https://").removeprefix("http://").strip("/")
    return raw


def _audience() -> str:
    return (os.environ.get("FG_CF_ACCESS_AUD") or "").strip()


def access_configured() -> bool:
    """True when both Cloudflare Access env vars are set (identity binding is then enforced)."""
    return bool(_team_domain() and _audience())


def expected_issuer(team_domain: str | None = None) -> str:
    return f"https://{team_domain or _team_domain()}"


def b64url_decode(seg: str) -> bytes:
    pad = "=" * (-len(seg) % 4)
    return base64.urlsafe_b64decode(seg + pad)


def b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _int_from_b64url(seg: str) -> int:
    return int.from_bytes(b64url_decode(seg), "big")


def parse_jwks(jwks: dict[str, Any]) -> dict[str, tuple[int, int]]:
    """Returns {kid: (n, e)} for RSA signing keys in a JWKS document."""
    out: dict[str, tuple[int, int]] = {}
    for k in (jwks or {}).get("keys") or []:
        try:
            if str(k.get("kty") or "") != "RSA":
                continue
            if k.get("use") not in (None, "", "sig"):
                continue
            if k.get("alg") not in (None, "", "RS256"):
                continue
            kid = str(k.get("kid") or "")
            n = _int_from_b64url(str(k["n"]))
            e = _int_from_b64url(str(k["e"]))
            if kid and n > 0 and e > 0:
                out[kid] = (n, e)
        except Exception:
            continue
    return out


def _fetch_jwks(team_domain: str) -> dict[str, Any]:
    if _jwks_fetcher_override is not None:
        return _jwks_fetcher_override(team_domain)
    import httpx  # local import keeps module importable in minimal environments

    url = f"https://{team_domain}/cdn-cgi/access/certs"
    resp = httpx.get(url, timeout=5.0, headers={"User-Agent": "FoundryGuard-AccessVerifier/1.0"})
    resp.raise_for_status()
    return resp.json()


def _get_signing_keys(team_domain: str, force: bool = False) -> dict[str, tuple[int, int]]:
    now = time.monotonic()
    with _jwks_lock:
        cached = _jwks_cache.get(team_domain)
        if cached and not force and (now - cached[0]) < JWKS_CACHE_TTL_SEC:
            return cached[1]
    try:
        keys = parse_jwks(_fetch_jwks(team_domain))
    except Exception as exc:
        logger.warning("Cloudflare Access JWKS fetch failed for %s: %s", team_domain, exc.__class__.__name__)
        with _jwks_lock:
            stale = _jwks_cache.get(team_domain)
        return stale[1] if stale else {}
    with _jwks_lock:
        _jwks_cache[team_domain] = (now, keys)
    return keys


def clear_jwks_cache() -> None:
    with _jwks_lock:
        _jwks_cache.clear()


def emsa_pkcs1_v1_5_sha256(message: bytes, k_len: int) -> bytes:
    """EMSA-PKCS1-v1_5 encoding (RFC 8017 §9.2) for SHA-256: 0x00 0x01 PS(0xff..) 0x00 DigestInfo."""
    t = SHA256_DIGEST_INFO_PREFIX + hashlib.sha256(message).digest()
    if k_len < len(t) + 11:
        raise ValueError("RSA modulus too short for SHA-256 PKCS#1 v1.5")
    return b"\x00\x01" + b"\xff" * (k_len - len(t) - 3) + b"\x00" + t


def rsa_pkcs1_v1_5_sha256_verify(message: bytes, signature: bytes, n: int, e: int) -> bool:
    k_len = (n.bit_length() + 7) // 8
    if len(signature) != k_len:
        return False
    s = int.from_bytes(signature, "big")
    if s >= n:
        return False
    em = pow(s, e, n).to_bytes(k_len, "big")
    try:
        expected = emsa_pkcs1_v1_5_sha256(message, k_len)
    except ValueError:
        return False
    return hmac.compare_digest(em, expected)


def verify_jwt(
    token: str,
    keys: dict[str, tuple[int, int]],
    *,
    issuer: str,
    audience: str,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Verifies an RS256 JWT against `{kid: (n, e)}`. Returns claims or None (never raises)."""
    try:
        parts = token.strip().split(".")
        if len(parts) != 3:
            return None
        header = json.loads(b64url_decode(parts[0]))
        if not isinstance(header, dict) or header.get("alg") != "RS256":
            return None
        kid = str(header.get("kid") or "")
        if kid not in keys:
            return None
        n, e = keys[kid]
        signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
        if not rsa_pkcs1_v1_5_sha256_verify(signing_input, b64url_decode(parts[2]), n, e):
            return None
        claims = json.loads(b64url_decode(parts[1]))
        if not isinstance(claims, dict):
            return None
        ts = time.time() if now is None else now
        exp = claims.get("exp")
        if not isinstance(exp, (int, float)) or ts > float(exp) + CLOCK_SKEW_SEC:
            return None
        nbf = claims.get("nbf")
        if isinstance(nbf, (int, float)) and ts + CLOCK_SKEW_SEC < float(nbf):
            return None
        iat = claims.get("iat")
        if isinstance(iat, (int, float)) and ts + CLOCK_SKEW_SEC < float(iat):
            return None
        if str(claims.get("iss") or "").rstrip("/") != issuer.rstrip("/"):
            return None
        aud = claims.get("aud")
        aud_list = [aud] if isinstance(aud, str) else (list(aud) if isinstance(aud, list) else [])
        if audience not in [str(a) for a in aud_list]:
            return None
        return claims
    except Exception:
        return None


def _extract_token(request: Any) -> str:
    tok = ""
    try:
        tok = str(request.headers.get("Cf-Access-Jwt-Assertion") or "").strip()
        if not tok:
            tok = str(request.cookies.get("CF_Authorization") or "").strip()
    except Exception:
        tok = ""
    return tok


def verify_access_request(request: Any) -> dict[str, Any] | None:
    """
    Returns verified Cloudflare Access claims (including lower-cased `email`) or None.
    Returns None when Access is not configured, the token is missing, or verification fails.
    """
    if not access_configured():
        return None
    tok = _extract_token(request)
    if not tok:
        return None
    team = _team_domain()
    aud = _audience()
    iss = expected_issuer(team)
    keys = _get_signing_keys(team)
    claims = verify_jwt(tok, keys, issuer=iss, audience=aud)
    if claims is None:
        # Unknown kid may mean key rotation -> refetch once (bounded by JWKS endpoint cache semantics)
        try:
            kid = str(json.loads(b64url_decode(tok.split(".")[0])).get("kid") or "")
        except Exception:
            kid = ""
        if kid and kid not in keys:
            keys = _get_signing_keys(team, force=True)
            claims = verify_jwt(tok, keys, issuer=iss, audience=aud)
    if claims is None:
        return None
    email = str(claims.get("email") or "").strip().lower()
    return {**claims, "email": email}


def access_email_matches(request: Any, expected_email: str) -> tuple[bool, dict[str, Any] | None]:
    """(ok, claims). ok is True when Access is NOT configured (legacy behaviour) or the verified email matches."""
    if not access_configured():
        return True, None
    claims = verify_access_request(request)
    if not claims or not claims.get("email"):
        return False, claims
    return claims["email"] == (expected_email or "").strip().lower(), claims
