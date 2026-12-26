"""API keys of 3rd-party applications (Core API Integration). Run in the 'tools' container.

    python -m src.integration.keys create <app> --project tech-qa [--rate 30]   # key printed once
    python -m src.integration.keys list
    python -m src.integration.keys revoke <app>
Only the SHA-256 of a key is stored (table 'apikeys'); a lost key is revoked and a new one created.
"""
from __future__ import annotations

import argparse

from src.platform import auth, config, tables


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create")
    c.add_argument("app")
    c.add_argument("--project", action="append", required=True)
    c.add_argument("--rate", type=int, default=30, help="requests per minute")
    sub.add_parser("list")
    r = sub.add_parser("revoke")
    r.add_argument("app")
    a = ap.parse_args()
    t = tables.table(config.table_name("apikeys"))
    if a.cmd == "create":
        for p in a.project:
            config.project(p)                     # unknown project -> error
        key = auth.new_api_key()
        t.upsert({"PartitionKey": "key", "RowKey": auth.hash_key(key), "app": a.app, "projects": a.project,
                  "rate_per_min": a.rate, "enabled": True, "created_at": tables.now_iso()})
        print(f"{a.app}: {key}   (shown once; only its SHA-256 is stored)")
    elif a.cmd == "list":
        for e in t.query("key", top=1000):
            print(f"{e['app']:20} enabled={e.get('enabled')} projects={e.get('projects')} rate={e.get('rate_per_min')}/min "
                  f"created={e.get('created_at')} hash={e['RowKey'][:12]}...")
    else:
        n = 0
        for e in t.query("key", top=1000):
            if e["app"] == a.app and e.get("enabled", True):
                t.upsert({"PartitionKey": "key", "RowKey": e["RowKey"], "enabled": False, "revoked_at": tables.now_iso()})
                n += 1
        print(f"revoked {n} key(s) of {a.app}")


if __name__ == "__main__":
    main()
