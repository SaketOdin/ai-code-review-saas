"""Fetch the diff of a public GitHub pull request.

SSRF-safe by construction: the user supplies only owner/repo/number (validated by a strict
regex in ``parse_pr_url``); the URL is built here against a fixed host. Redirects are
followed only to GitHub's own diff host.
"""

from __future__ import annotations

import re

import httpx

from app.ports import Cache

PR_URL_RE = re.compile(
    r"^https://github\.com/(?P<owner>[A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/"
    r"(?!\.{1,2}/)(?P<repo>[A-Za-z0-9._-]{1,100})/pull/(?P<number>\d{1,7})/?(?:[#?].*)?$"
)
_ALLOWED_HOSTS = {"github.com", "patch-diff.githubusercontent.com"}


class PullRequestFetchError(Exception):
    pass


def parse_pr_url(url: str) -> tuple[str, str, int]:
    m = PR_URL_RE.match(url.strip())
    if not m:
        raise PullRequestFetchError("expected a URL like https://github.com/<owner>/<repo>/pull/<number>")
    return m.group("owner"), m.group("repo"), int(m.group("number"))


class GitHubDiffFetcher:
    def __init__(self, cache: Cache, timeout_s: float = 10.0, max_bytes: int = 2_000_000,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._cache = cache
        self._timeout = timeout_s
        self._max_bytes = max_bytes
        self._transport = transport

    async def fetch_pr_diff(self, owner: str, repo: str, number: int) -> str:
        key = f"ghdiff:{owner}/{repo}#{number}"
        cached = await self._cache.get(key)
        if cached is not None:
            return cached
        url = f"https://github.com/{owner}/{repo}/pull/{number}.diff"
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport,
                                     follow_redirects=False,
                                     headers={"Accept": "text/plain", "User-Agent": "ai-code-review-saas"}) as c:
            resp = await c.get(url)
            hops = 0
            while resp.is_redirect and hops < 3:
                nxt = httpx.URL(resp.headers.get("location", ""))
                if nxt.host not in _ALLOWED_HOSTS or nxt.scheme != "https":
                    raise PullRequestFetchError("unexpected redirect target")
                resp = await c.get(nxt)
                hops += 1
            if resp.status_code == 404:
                raise PullRequestFetchError("pull request not found (only public repositories are supported)")
            if resp.status_code != 200:
                raise PullRequestFetchError(f"GitHub returned HTTP {resp.status_code}")
            if len(resp.content) > self._max_bytes:
                raise PullRequestFetchError("pull request diff is too large")
            body = resp.text
        await self._cache.set(key, body, ttl_s=300)
        return body
