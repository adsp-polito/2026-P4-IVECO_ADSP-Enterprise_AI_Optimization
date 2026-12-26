"""Identity provider (IVECO: Entra ID + App Registration). A stand-in for the mock-up only.

Issues RS256 access tokens shaped like Entra ID v2 tokens (iss, aud, sub, oid, tid, name,
preferred_username, roles) for the synthetic users of config/identity.yaml, and publishes the
standard OpenID discovery document and JWKS, so the backends validate tokens exactly as they would
validate Entra ID tokens. Moving to Entra ID: the Front End signs in with MSAL (authorization code
+ PKCE) and the backends change OIDC_ISSUER, OIDC_AUDIENCE and OIDC_JWKS_URL; nothing else.

  GET  /identity/.well-known/openid-configuration
  GET  /identity/discovery/keys                  JWKS
  POST /identity/oauth2/token                    grant_type=password (form), synthetic users only
Protection: scrypt password hashes in Key Vault, constant-time checks, 5 failures -> 15 min lock
per user, rate limit at the gateway, 1-hour tokens, no refresh tokens. The signing key lives in Key
Vault ('identity-signing-key') and is created by `make bootstrap`.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import threading
import time
import uuid

import yaml
from fastapi import Form, HTTPException

from src.platform import config, secrets, telemetry
from src.platform.host import FunctionApp

app = FunctionApp("identity")
CFG = config.ROOT / "config" / "identity.yaml"
ISSUER = os.getenv("OIDC_ISSUER", "https://localhost:8443/identity")
TENANT = "iveco-mock"
LOCK_AFTER, LOCK_S = 5, 900
_fail: dict[str, list[float]] = {}
_flock = threading.Lock()


def settings() -> dict:
    return yaml.safe_load(CFG.read_text(encoding="utf-8"))


def _b64(n: int) -> str:
    return base64.urlsafe_b64encode(n.to_bytes((n.bit_length() + 7) // 8, "big")).rstrip(b"=").decode()


def _key():
    from cryptography.hazmat.primitives import serialization
    pem = secrets.get("identity-signing-key").replace("\\n", "\n").encode()
    priv = serialization.load_pem_private_key(pem, password=None)
    pub = priv.public_key().public_numbers()
    kid = hashlib.sha256(f"{pub.n}:{pub.e}".encode()).hexdigest()[:16]
    return priv, {"kty": "RSA", "use": "sig", "alg": "RS256", "kid": kid, "n": _b64(pub.n), "e": _b64(pub.e)}


# ----------------------------------------------------------------------------- passwords
def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return "scrypt$16384$8$1$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def check_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, dk = stored.split("$")
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(base64.b64decode(dk)))
        return hmac.compare_digest(got, base64.b64decode(dk))
    except Exception:
        return False


_DUMMY = hash_password("not-a-password", b"0" * 16)


def _locked(user: str) -> bool:
    with _flock:
        recent = [t for t in _fail.get(user, []) if time.time() - t < LOCK_S]
        _fail[user] = recent
        return len(recent) >= LOCK_AFTER


def _failed(user: str) -> None:
    with _flock:
        if len(_fail) > 10000:
            _fail.clear()
        _fail.setdefault(user, []).append(time.time())


# ----------------------------------------------------------------------------- endpoints
@app.api.get("/identity/.well-known/openid-configuration")
def discovery() -> dict:
    return {"issuer": ISSUER, "jwks_uri": f"{ISSUER}/discovery/keys", "token_endpoint": f"{ISSUER}/oauth2/token",
            "grant_types_supported": ["password"], "id_token_signing_alg_values_supported": ["RS256"],
            "response_types_supported": ["token"], "subject_types_supported": ["public"]}


@app.api.get("/identity/discovery/keys")
def jwks() -> dict:
    return {"keys": [_key()[1]]}


@app.api.post("/identity/oauth2/token")
def token(grant_type: str = Form(...), username: str = Form(..., max_length=100),
          password: str = Form(..., max_length=200), client_id: str = Form(...)) -> dict:
    import jwt
    s = settings()
    if grant_type != "password" or client_id != s["client_id"]:
        raise HTTPException(400, "unsupported_grant_type or invalid client")
    user = username.strip().lower()
    u = s["users"].get(user)
    if _locked(user):
        raise HTTPException(429, "too many failed attempts, try later")
    name = f"identity-pw-{user.replace('.', '-')}"
    stored = secrets.get(name, default="") if u else ""
    ok = check_password(password, stored or _DUMMY)          # same work for unknown users
    if u and not ok:                                         # the hash may have been reset since cached
        fresh = secrets.get(name, default="", fresh=True)
        if fresh != stored:
            stored, ok = fresh, check_password(password, fresh)
    if not (u and stored and ok):
        _failed(user)
        telemetry.event("identity.login_failed", user=user[:100])
        raise HTTPException(401, "invalid credentials")
    priv, jwk = _key()
    now = int(time.time())
    oid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"iveco-mock:{user}"))
    claims = {"iss": ISSUER, "aud": s["client_id"], "sub": oid, "oid": oid, "tid": TENANT, "ver": "2.0",
              "name": u["name"], "preferred_username": f"{user}@iveco-mock.local", "roles": u.get("roles", []),
              "iat": now, "nbf": now, "exp": now + int(s.get("token_ttl_s", 3600)), "jti": uuid.uuid4().hex}
    tok = jwt.encode(claims, priv, algorithm="RS256", headers={"kid": jwk["kid"]})
    telemetry.event("identity.login", user=user)
    return {"access_token": tok, "token_type": "Bearer", "expires_in": int(s.get("token_ttl_s", 3600))}
