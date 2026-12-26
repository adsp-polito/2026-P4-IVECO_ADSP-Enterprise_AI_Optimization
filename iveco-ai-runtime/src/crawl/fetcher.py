"""Crawler worker (IVECO: Container App Crawler Worker): polite, security-gated HTTP fetcher.

Security
  - https only, allowlisted hosts only, DNS must resolve to public IPs (SSRF guard);
    every redirect hop is re-checked; no credentials in URLs
  - content-type allowlist + magic-byte check, max response size, timeouts
Politeness
  - robots.txt honoured (RFC 9309: 4xx -> allow all, 5xx / unreachable -> disallow all)
  - per-host minimum interval between requests, identifying User-Agent
Storage
  - content-addressed (sha256) files = Bronze layer; re-fetches use ETag / Last-Modified (304)
"""
from __future__ import annotations

import hashlib
import ipaddress
import socket
import time
import urllib.parse
import urllib.robotparser
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

import httpx

EXT = {"text/html": "html", "application/pdf": "pdf", "image/png": "png", "image/jpeg": "jpg",
       "image/webp": "webp", "image/gif": "gif", "application/xml": "xml", "text/xml": "xml",
       "text/plain": "txt"}
MAGIC = {"application/pdf": (b"%PDF",), "image/png": (b"\x89PNG",), "image/jpeg": (b"\xff\xd8",),
         "image/gif": (b"GIF8",), "image/webp": (b"RIFF",)}
REDIRECTS = {301, 302, 303, 307, 308}


class BlockedURL(Exception):
    """URL refused by a security or politeness rule."""


@dataclass
class Fetched:
    url: str
    final_url: str = ""
    status: int = 0
    content_type: str = ""
    size: int = 0
    sha256: str = ""
    path: str = ""
    fetched_at: str = ""
    elapsed_s: float = 0.0
    etag: str = ""
    last_modified: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.status in (200, 304) and not self.error

    def to_dict(self) -> dict:
        return asdict(self)


class Fetcher:
    def __init__(self, store: Path, user_agent: str, allow_hosts: list[str] | set[str],
                 min_interval_s: float = 2.0, timeout_s: float = 40.0, max_bytes: int = 25 << 20,
                 allowed_types: list[str] | set[str] | None = None, respect_robots: bool = True):
        self.store = Path(store)
        self.user_agent = user_agent
        self.allow_hosts = {h.lower() for h in allow_hosts}
        self.min_interval_s = min_interval_s
        self.max_bytes = max_bytes
        self.allowed_types = set(allowed_types or EXT)
        self.respect_robots = respect_robots
        self._last: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser] = {}
        self._dns_ok: set[str] = set()
        self.client = httpx.Client(timeout=timeout_s, follow_redirects=False,
                                   headers={"User-Agent": user_agent, "Accept-Language": "it,en;q=0.8"})

    # ------------------------------------------------------------------ guards
    def guard(self, url: str) -> str:
        u = urllib.parse.urlsplit(url)
        host = (u.hostname or "").lower()
        if u.scheme != "https":
            raise BlockedURL(f"scheme '{u.scheme}' not allowed: {url}")
        if u.username or u.password:
            raise BlockedURL("credentials in URL")
        if host not in self.allow_hosts:
            raise BlockedURL(f"host '{host}' not in allowlist")
        if host not in self._dns_ok:
            for info in socket.getaddrinfo(host, u.port or 443, proto=socket.IPPROTO_TCP):
                if not ipaddress.ip_address(info[4][0]).is_global:
                    raise BlockedURL(f"{host} resolves to non-public address {info[4][0]}")
            self._dns_ok.add(host)
        return host

    def _throttle(self, host: str) -> None:
        wait = self._last.get(host, 0.0) + self.min_interval_s - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last[host] = time.monotonic()

    def _get(self, url: str, headers: dict | None = None, max_bytes: int | None = None):
        """GET with manual redirects (each hop re-checked) and a hard size cap."""
        limit = max_bytes or self.max_bytes
        for _ in range(6):
            host = self.guard(url)
            self._throttle(host)
            with self.client.stream("GET", url, headers=headers or {}) as r:
                if r.status_code in REDIRECTS and "location" in r.headers:
                    url = urllib.parse.urljoin(url, r.headers["location"])
                    continue
                declared = int(r.headers.get("content-length") or 0)
                if declared > limit:
                    raise BlockedURL(f"response too large ({declared} bytes)")
                data = bytearray()
                for chunk in r.iter_bytes():
                    data += chunk
                    if len(data) > limit:
                        raise BlockedURL(f"response larger than {limit} bytes")
                return r, bytes(data), url
        raise BlockedURL("too many redirects")

    # ------------------------------------------------------------------ robots.txt
    def allowed_by_robots(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        u = urllib.parse.urlsplit(url)
        origin = f"{u.scheme}://{u.netloc}"
        rp = self._robots.get(origin)
        if rp is None:
            rp = urllib.robotparser.RobotFileParser()
            try:
                r, data, _ = self._get(origin + "/robots.txt", max_bytes=512_000)
                ctype = r.headers.get("content-type", "")
                if r.status_code == 200 and "text/plain" in ctype:
                    rp.parse(data.decode("utf-8", errors="replace").splitlines())
                elif r.status_code >= 500:
                    rp.disallow_all = True           # server error: assume complete disallow
                else:
                    rp.allow_all = True              # 4xx, or an HTML error page instead of robots.txt
            except BlockedURL:
                rp.allow_all = True                  # robots.txt redirects off-site: treated as unavailable
            except httpx.HTTPError:
                rp.disallow_all = True               # unreachable: assume complete disallow
            self._robots[origin] = rp
        return rp.can_fetch(self.user_agent, url)

    # ------------------------------------------------------------------ fetch
    def fetch(self, url: str, etag: str = "", last_modified: str = "") -> Fetched:
        res = Fetched(url=url, fetched_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        t0 = time.perf_counter()
        try:
            if not self.allowed_by_robots(url):
                raise BlockedURL("disallowed by robots.txt")
            headers = {}
            if etag:
                headers["If-None-Match"] = etag
            if last_modified:
                headers["If-Modified-Since"] = last_modified
            r, data, final = self._get(url, headers)
            res.final_url, res.status = final, r.status_code
            res.etag, res.last_modified = r.headers.get("etag", ""), r.headers.get("last-modified", "")
            if r.status_code == 304:
                return res
            if r.status_code != 200:
                res.error = f"HTTP {r.status_code}"
                return res
            ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
            if ctype not in self.allowed_types:
                raise BlockedURL(f"content-type '{ctype}' not allowed")
            if ctype in MAGIC and not data.startswith(MAGIC[ctype]):
                raise BlockedURL(f"content does not match declared type {ctype}")
            res.content_type, res.size = ctype, len(data)
            res.sha256 = hashlib.sha256(data).hexdigest()
            path = self.store / res.sha256[:2] / f"{res.sha256}.{EXT.get(ctype, 'bin')}"
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            res.path = str(path)
        except BlockedURL as e:
            res.error = f"blocked: {e}"
        except httpx.HTTPError as e:
            res.error = f"network: {type(e).__name__}: {e}"
        finally:
            res.elapsed_s = round(time.perf_counter() - t0, 3)
        return res

    def close(self) -> None:
        self.client.close()
