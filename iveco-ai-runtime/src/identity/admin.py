"""Administration of the identity stand-in (run in the 'tools' container, which reads Key Vault).

    python -m src.identity.admin init-key              # RSA-2048 signing key -> Key Vault (once)
    python -m src.identity.admin set-password <user>   # random password, printed once; hash -> Key Vault
"""
from __future__ import annotations

import secrets as pysecrets
import sys

from src.identity.app import hash_password, settings
from src.platform import secrets


def init_key() -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    if secrets.get("identity-signing-key", default=""):
        print("signing key already in Key Vault (rotate: delete the secret first)")
        return
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    secrets.put("identity-signing-key", pem)
    print("signing key stored in Key Vault: identity-signing-key")


def set_password(user: str) -> None:
    user = user.strip().lower()
    if user not in settings()["users"]:
        sys.exit(f"unknown user {user}; users are listed in config/identity.yaml")
    password = pysecrets.token_urlsafe(12)
    secrets.put(f"identity-pw-{user.replace('.', '-')}", hash_password(password))
    print(f"{user}: {password}   (shown once; only the scrypt hash is stored)")


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "init-key":
        init_key()
    elif len(sys.argv) == 3 and sys.argv[1] == "set-password":
        set_password(sys.argv[2])
    else:
        sys.exit(__doc__)
