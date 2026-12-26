#!/usr/bin/env python3
"""One validated TVWiki hostname for public-index metadata, not video streams.

The TVWiki domain changes frequently. A working old index can still return 200
while all its title links point at a newer hostname, so checking the response
URL alone is insufficient. Detect a candidate from actual public movie-list
links, independently verify that candidate's own list, and reuse it for the
rest of this sync. All content parsing remains strictly route/ID validated.
"""
from __future__ import annotations

import collections
import html
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request

LOG = logging.getLogger("cinema.tvwiki.source")
HOST_RE = re.compile(r"^tvwiki(?:[1-9][0-9]{0,2})\.(?:net|site)$", re.I)
ROUTES = frozenset(("movie", "kor_movie", "drama", "old_drama", "ent"))
TITLE_LINK = re.compile(
    r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*class=["\'][^"\']*\btitle2\b[^"\']*["\']',
    re.I,
)
LIST_SECTION = re.compile(r'<div\s+id=["\']list_type["\'][^>]*>(.*?)</ul>', re.I | re.S)
USER_AGENT = "Mozilla/5.0 (compatible; BRO-CINEMA-PublicIndexSync/2.0)"
MAX_BODY = 1_200_000
_ACTIVE_HOST: str | None = None


def trusted_host(name):
    return isinstance(name, str) and bool(HOST_RE.fullmatch(name.lower()))


def parsed_tvwiki_link(value, expected_route=None):
    try:
        u = urllib.parse.urlsplit(html.unescape(str(value or "")))
        if (u.scheme != "https" or not trusted_host(u.hostname) or u.username
                or u.password or u.port not in (None, 443)):
            return None
        m = re.fullmatch(
            r"/(?P<route>movie|kor_movie|drama|old_drama|ent)/"
            r"(?P<work>\d+)(?:/(?P<episode>\d+))?/?",
            u.path,
        )
        if not m or (expected_route and m.group("route") != expected_route):
            return None
        return u, m
    except (ValueError, TypeError):
        return None


def canonical_link(value, route=None, host=None):
    parsed = parsed_tvwiki_link(value, route)
    if not parsed:
        return ""
    u, _ = parsed
    target = host or _ACTIVE_HOST or u.hostname
    if not trusted_host(target):
        return ""
    return "https://" + target + u.path.rstrip("/")


def canonical_asset(value, host=None):
    try:
        u = urllib.parse.urlsplit(str(value or ""))
        if u.scheme != "https" or not trusted_host(u.hostname):
            return value
        target = host or _ACTIVE_HOST or u.hostname
        return urllib.parse.urlunsplit(("https", target, u.path, u.query, ""))
    except (ValueError, TypeError):
        return value


class _SafeHostRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlsplit(newurl)
        if parsed.scheme != "https" or not trusted_host(parsed.hostname):
            raise ValueError("TVWiki redirected outside trusted domain pattern")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_SafeHostRedirect())


def _download(url, expected_route=None, timeout=20):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not trusted_host(parsed.hostname):
        raise ValueError("Unexpected TVWiki source host")
    if expected_route and parsed.path != "/" + expected_route and not parsed_tvwiki_link(url, expected_route):
        raise ValueError("Unexpected TVWiki source route")
    request = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "ko-KR,ko;q=0.9",
    })
    with _OPENER.open(request, timeout=timeout) as response:
        final = urllib.parse.urlsplit(response.geturl())
        if final.scheme != "https" or not trusted_host(final.hostname):
            raise ValueError("Unexpected TVWiki redirect")
        if expected_route and final.path != "/" + expected_route and not parsed_tvwiki_link(response.geturl(), expected_route):
            raise ValueError("Unexpected TVWiki path after redirect")
        data = response.read(MAX_BODY + 1)
        if len(data) > MAX_BODY:
            raise ValueError("TVWiki metadata page exceeds size limit")
        return data.decode(response.headers.get_content_charset() or "utf-8", errors="replace"), final.hostname


def index_host_from_markup(body, route="movie"):
    """Find the dominant actual title-link hostname; never trust page text."""
    section = LIST_SECTION.search(body)
    if not section:
        return ""
    links = TITLE_LINK.findall(section.group(1))
    found = []
    for raw in links[:60]:
        parsed = parsed_tvwiki_link(raw, route)
        if parsed:
            found.append(parsed[0].hostname)
    if len(found) < 10:
        return ""
    ranked = collections.Counter(found).most_common(1)
    winner, amount = ranked[0]
    return winner if amount >= 10 and amount * 10 >= len(found) * 8 else ""


def activate_host(value):
    """Set a verified host for one run; tests may inject a fake trusted host."""
    global _ACTIVE_HOST
    if not trusted_host(value):
        raise ValueError("Not a valid TVWiki domain")
    _ACTIVE_HOST = value.lower()
    return _ACTIVE_HOST


def current_host():
    return _ACTIVE_HOST or discover_host()


def probe_host_candidates(previous=None):
    """First inspect previously confirmed domains, then nearby successor domains.

    Domain numbering is a discovery *candidate* only, never proof or a
    generated media link. A candidate becomes active only after its own public
    movie index verifies consistent real title links.
    """
    seeds = [previous, os.getenv("TVWIKI_SOURCE_HOST"), "tvwiki27.site", "tvwiki61.net", "tvwiki60.net"]
    ordered = []
    seen = set()

    def add(name):
        if trusted_host(name) and name not in seen:
            ordered.append(name)
            seen.add(name)

    for seed in seeds:
        add(seed)
    # Each suffix uses a separate numeric progression. A move from .net
    # to .site may restart numbering (e.g. tvwiki80.net -> tvwiki27.site).
    # A candidate is never accepted without live public index validation.
    for suffix_type in ("site", "net"):
        numbers = [int(m.group(1)) for name in ordered
                   if (m := re.fullmatch(
                       r"tvwiki(\d+)\." + suffix_type, name))]
        if not numbers:
            continue
        latest = max(numbers)
        for suffix in range(latest + 1, min(999, latest + 24) + 1):
            add("tvwiki" + str(suffix) + "." + suffix_type)
    return ordered


def discover_host(previous=None):
    """Detect actual TVWiki domain, including when historical host is offline."""
    global _ACTIVE_HOST
    if _ACTIVE_HOST:
        return _ACTIVE_HOST
    candidates = probe_host_candidates(previous)
    failures = []
    for candidate in candidates:
        try:
            source_html, _ = _download(
                "https://" + candidate + "/movie?sst=subidx&page=1", "movie",
                timeout=5,
            )
            discovered = index_host_from_markup(source_html)
            if not discovered:
                raise ValueError("No consistent host in movie-list links")
            verification, final_host = _download(
                "https://" + discovered + "/movie?sst=subidx&page=1", "movie",
                timeout=9,
            )
            if final_host != discovered or index_host_from_markup(verification) != discovered:
                raise ValueError("New hostname could not be independently verified")
            _ACTIVE_HOST = discovered
            LOG.info("TVWiki active public metadata domain: %s (probe %s)", discovered, candidate)
            return discovered
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            failures.append(candidate + ": " + str(exc)[:100])
            if isinstance(exc, urllib.error.HTTPError) and exc.code in (401, 403, 429):
                # Respect source refusal; never scan for alternatives to
                # circumvent an access restriction.
                break
    raise RuntimeError("TVWiki hostname discovery failed; prior catalog must be retained. " +
                       " | ".join(failures[:4]))


def get_index(route, page=1, max_pages=250):
    if route not in ROUTES or not 1 <= page <= max_pages:
        raise ValueError("Unsupported TVWiki route/page")
    host = current_host()
    url = "https://" + host + "/" + route + "?" + urllib.parse.urlencode(
        {"sst": "subidx", "page": page}
    )
    body, final_host = _download(url, route)
    if final_host != host:
        raise ValueError("TVWiki hostname changed during sync: recheck on next run")
    if page == 1:
        if index_host_from_markup(body, route) != host:
            raise ValueError("TVWiki metadata listing changed its hostname")
    else:
        # Last page may contain fewer than ten items; still validate its
        # trusted route/host and never accept a different domain's links.
        section = LIST_SECTION.search(body)
        urls = TITLE_LINK.findall(section.group(1)) if section else []
        if not urls or any(
            not parsed_tvwiki_link(u, route) or
            parsed_tvwiki_link(u, route)[0].hostname != host for u in urls
        ):
            raise ValueError("TVWiki metadata listing has invalid source links")
    return body


def get_detail(value, route):
    url = canonical_link(value, route=route, host=current_host())
    if not url:
        raise ValueError("Unrecognized TVWiki detail URL")
    body, final_host = _download(url, route, timeout=9)
    if final_host != current_host():
        raise ValueError("TVWiki hostname changed during detail scan")
    return body
