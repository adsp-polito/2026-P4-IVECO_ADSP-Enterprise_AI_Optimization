"""Raw files (IVECO: Blob Storage, Dedicated Services). The Bronze layer is mirrored here.

    BLOB_BACKEND=azure  container AZURE_CONTAINER (default iveco-raw); connection string from the
                        secret 'azure-storage-connection-string'. Default when KEY_VAULT_NAME is set.
    BLOB_BACKEND=none   local files only (offline tests).
Content-addressed blobs never change, so they are uploaded once (overwrite=False).
"""
from __future__ import annotations

import os
from pathlib import Path

_container = None


def backend() -> str:
    return os.getenv("BLOB_BACKEND") or ("azure" if os.getenv("KEY_VAULT_NAME") else "none")


def _client():
    global _container
    if _container is None:
        from azure.storage.blob import BlobServiceClient
        from src.platform import secrets
        svc = BlobServiceClient.from_connection_string(secrets.get("azure-storage-connection-string"))
        _container = svc.get_container_client(os.getenv("AZURE_CONTAINER", "iveco-raw"))
    return _container


def upload(local: Path, blob_name: str, overwrite: bool = False) -> bool:
    """True if uploaded, False if it already existed (or Blob Storage is not configured)."""
    if backend() != "azure":
        return False
    from azure.core.exceptions import ResourceExistsError
    try:
        with open(local, "rb") as f:
            _client().upload_blob(blob_name, f, overwrite=overwrite)
        return True
    except ResourceExistsError:
        return False
