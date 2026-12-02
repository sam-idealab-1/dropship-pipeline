"""Small JSON-over-HTTP helper: cookies, retries with backoff, and a clear error when a site blocks us."""
from __future__ import annotations

import http.cookiejar
import json
import time
import urllib.error
import urllib.request

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
RETRY_STATUSES = {429, 500, 502, 503, 504}


class BlockedError(RuntimeError):
    """The site answered with a verification/CAPTCHA page instead of data.

    The program stops when this happens. It does not try to get around it.
    """


class HttpClient:
    def __init__(self, base_headers: dict | None = None, retries: int = 3, backoff: float = 2.0, timeout: float = 30):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.base_headers = {"User-Agent": USER_AGENT, "Accept": "application/json, text/plain, */*", **(base_headers or {})}
        self.retries = retries
        self.backoff = backoff
        self.timeout = timeout

    def request_json(self, method: str, url: str, body: dict | None = None, headers: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        hdrs = {**self.base_headers, **(headers or {})}
        if data is not None:
            hdrs.setdefault("Content-Type", "application/json")
        for attempt in range(self.retries + 1):
            req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
            try:
                with self.opener.open(req, timeout=self.timeout) as resp:
                    raw = resp.read()
            except urllib.error.HTTPError as e:
                if e.code in RETRY_STATUSES and attempt < self.retries:
                    time.sleep(self.backoff * 2**attempt)
                    continue
                raise
            except (urllib.error.URLError, TimeoutError):
                if attempt < self.retries:
                    time.sleep(self.backoff * 2**attempt)
                    continue
                raise
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                snippet = raw[:200].decode("utf-8", "replace")
                raise BlockedError(
                    f"Expected JSON from {url} but got something else, probably a verification page: {snippet!r}"
                ) from None
        raise RuntimeError("unreachable")
