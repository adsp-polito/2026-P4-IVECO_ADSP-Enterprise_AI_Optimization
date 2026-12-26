"""Authentication and authorization at every entry point.

Function keys (service to service; IVECO: Azure Functions keys). Header 'x-functions-key'. As with
    the named keys of a Function App, every caller has its own key per target app, in Key Vault as
    'fnkey-<app>--<caller>' (allowed callers: config/platform.yaml). The callee knows which caller
    matched; that name goes to the audit log.
User tokens (IVECO: Entra ID). 'Authorization: Bearer <JWT>' (RS256) checked against the issuer's
    JWKS, with issuer, audience and expiry: OIDC_ISSUER, OIDC_AUDIENCE, OIDC_JWKS_URL. Moving to
    Entra ID changes only these three values; Entra app roles arrive in the same 'roles' claim.
API keys (3rd-party apps; IVECO: Core API Integration). Header 'x-api-key'; only the SHA-256 is
    stored (table 'apikeys'), with the app's projects and rate limit.
RBAC: token roles -> permissions in config/platform.yaml (KBs, upload, admin).
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets as pysecrets
import threading
import time
from dataclasses import dataclass

from fastapi import Header, HTTPException

from src.platform import config, secrets, tables, telemetry


# ----------------------------------------------------------------------------- function keys
def function_key(app: str, caller: str) -> str:
    return secrets.get(f"fnkey-{app}--{caller}")


def require_function_key(app: str):
    """FastAPI dependency: returns the name of the calling app, or 401."""
    def dep(x_functions_key: str = Header(default="")) -> str:
        if x_functions_key:
            for caller in config.callers(app):
                try:
                    expected = function_key(app, caller)
                except secrets.MissingSecret:
                    continue
                if hmac.compare_digest(x_functions_key.encode(), expected.encode()):
                    return caller
        raise HTTPException(401, "invalid function key")
    return dep


# ----------------------------------------------------------------------------- user tokens
@dataclass
class Principal:
    sub: str
    name: str
    username: str
    roles: list[str]
    kbs: list[str]
    upload: bool
    admin: bool


_jwks_client = None
_static_jwks = None


def set_static_jwks(jwks: dict | None) -> None:
    """Offline tests: trust this JWKS instead of fetching OIDC_JWKS_URL."""
    global _static_jwks
    _static_jwks = jwks


def _signing_key(token: str):
    import jwt
    global _jwks_client
    if _static_jwks is not None:
        kid = jwt.get_unverified_header(token).get("kid")
        for k in jwt.PyJWKSet.from_dict(_static_jwks).keys:
            if k.key_id == kid:
                return k.key
        raise jwt.InvalidTokenError("unknown kid")
    if _jwks_client is None:
        _jwks_client = jwt.PyJWKClient(os.environ["OIDC_JWKS_URL"], cache_keys=True, lifespan=3600, timeout=10)
    return _jwks_client.get_signing_key_from_jwt(token).key


def verify_token(token: str) -> dict:
    import jwt
    return jwt.decode(token, _signing_key(token), algorithms=["RS256"], audience=os.environ["OIDC_AUDIENCE"],
                      issuer=os.environ["OIDC_ISSUER"], leeway=30,
                      options={"require": ["exp", "iat", "iss", "aud", "sub"]})


def require_user(authorization: str = Header(default="")) -> Principal:
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "missing bearer token", headers={"WWW-Authenticate": "Bearer"})
    try:
        claims = verify_token(token)
    except Exception as e:
        telemetry.event("auth.token_rejected", reason=type(e).__name__)
        raise HTTPException(401, "invalid token", headers={"WWW-Authenticate": "Bearer"}) from None
    roles = [r for r in claims.get("roles", []) if isinstance(r, str)]
    p = config.permissions(roles)
    return Principal(claims["sub"], claims.get("name", ""), claims.get("preferred_username", ""), roles,
                     p["kbs"], p["upload"], p["admin"])


# ----------------------------------------------------------------------------- API keys
def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def new_api_key() -> str:
    return "ivk_" + pysecrets.token_urlsafe(32)


@dataclass
class ClientApp:
    name: str
    projects: list[str]
    rate_per_min: int
    key_hash: str


class RateLimiter:
    """Fixed window per key: Redis (REDIS_URL) shared by all replicas, else in-process."""

    def __init__(self):
        self._mem: dict[str, int] = {}
        self._lock = threading.Lock()
        self._redis = None

    def allow(self, key: str, limit: int, window_s: int = 60) -> bool:
        bucket = f"rl:{key}:{int(time.time() // window_s)}"
        url = os.getenv("REDIS_URL")
        if url:
            try:
                if self._redis is None:
                    import redis
                    self._redis = redis.Redis.from_url(url, socket_timeout=2)
                n = self._redis.incr(bucket)
                if n == 1:
                    self._redis.expire(bucket, window_s * 2)
                return n <= limit
            except Exception as e:           # limiter down: serve, but leave a trace
                telemetry.event("ratelimit.unavailable", error=type(e).__name__)
                return True
        with self._lock:
            if len(self._mem) > 10000:
                self._mem.clear()
            self._mem[bucket] = self._mem.get(bucket, 0) + 1
            return self._mem[bucket] <= limit


limiter = RateLimiter()


def require_api_key(x_api_key: str = Header(default="")) -> ClientApp:
    if not x_api_key.startswith("ivk_") or len(x_api_key) > 100:
        raise HTTPException(401, "invalid API key")
    h = hash_key(x_api_key)
    e = tables.table(config.table_name("apikeys")).get("key", h)
    if not e or not e.get("enabled", True):
        raise HTTPException(401, "invalid API key")
    rate = int(e.get("rate_per_min", 30))
    if not limiter.allow(h[:16], rate):
        raise HTTPException(429, "rate limit exceeded", headers={"Retry-After": "60"})
    return ClientApp(e.get("app", "?"), list(e.get("projects") or []), rate, h)
