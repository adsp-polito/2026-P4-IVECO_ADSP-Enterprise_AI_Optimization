"""Secrets (IVECO: Key Vault, read with a Managed Identity).

    SECRETS_BACKEND=keyvault  Azure Key Vault KEY_VAULT_NAME; the token comes from the VM's managed
                              identity, values stay in memory and are never written to disk.
                              Default when KEY_VAULT_NAME is set.
    SECRETS_BACKEND=env       environment variables: offline tests, and the Crawler Worker, which
                              must not reach Key Vault and gets only its two queue-scoped keys.

Names use the Key Vault form ('litellm-master-key'); the environment form is upper case with '_'
('LITELLM_MASTER_KEY'). Values are cached for SECRETS_TTL_S (default 900 s), so a rotated secret
is picked up without a restart.
"""
from __future__ import annotations

import os
import threading
import time

_TTL = float(os.getenv("SECRETS_TTL_S", "900"))
_cache: dict[str, tuple[float, str]] = {}
_lock = threading.Lock()
_client = None


class MissingSecret(KeyError):
    pass


def backend() -> str:
    return os.getenv("SECRETS_BACKEND") or ("keyvault" if os.getenv("KEY_VAULT_NAME") else "env")


def env_name(name: str) -> str:
    return name.upper().replace("-", "_")


def _vault():
    global _client
    if _client is None:
        from azure.identity import ManagedIdentityCredential
        from azure.keyvault.secrets import SecretClient
        cred = ManagedIdentityCredential(client_id=os.getenv("AZURE_CLIENT_ID") or None)
        _client = SecretClient(f"https://{os.environ['KEY_VAULT_NAME']}.vault.azure.net", cred)
    return _client


def get(name: str, default: str | None = None, fresh: bool = False) -> str:
    """fresh=True skips the cache (e.g. a password check that failed against a cached hash)."""
    now = time.monotonic()
    with _lock:
        hit = _cache.get(name)
        if hit and now - hit[0] < _TTL and not fresh:
            return hit[1]
    if backend() == "env":
        value = os.getenv(env_name(name))
    else:
        from azure.core.exceptions import ResourceNotFoundError
        try:
            value = _vault().get_secret(name).value
        except ResourceNotFoundError:
            value = None
    if not value:
        if default is not None:
            return default
        raise MissingSecret(name)
    with _lock:
        _cache[name] = (now, value)
    return value


def put(name: str, value: str) -> None:
    """Write a secret (admin tools only: identity keys, function keys)."""
    if backend() == "env":
        os.environ[env_name(name)] = value
    else:
        _vault().set_secret(name, value)
    with _lock:
        _cache[name] = (time.monotonic(), value)
