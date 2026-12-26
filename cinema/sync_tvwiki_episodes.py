#!/usr/bin/env python3
"""Refresh public TVWiki drama and entertainment episode index links without video downloads.

Only publicly visible list links from #other_list are accepted. Stops on
access refusal/rate limits and keeps all previously validated episode links.
Newly updated or unscanned dramas are processed first; older series rotate.
"""
from __future__ import annotations

import datetime as dt
import html
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request

import tvwiki_source as source

LOG = logging.getLogger("cinema.tvwiki.episodes")
URL_RE = re.compile(r"^https://tvwiki[1-9][0-9]{0,2}\.(?:net|site)/(?P<route>drama|ent)/(?P<work_id>\d+)(?:/(?P<episode_id>\d+))?$")
LIST_RE = re.compile(r'<div\s+id=["\']other_list["\'][^>]*>[\s\S]*?<ul[^>]*>([\s\S]*?)</ul>', re.I)
ANCHOR_RE = re.compile(
    r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*class=["\'][^"\']*\btitle\b[^"\']*\bep-link\b[^"\']*["\'][^>]*>([\s\S]*?)</a>',
    re.I,
)
NUMBER_RE = re.compile(r"(?<!\d)(\d{1,4})\s*(?:화|회)(?!\d)")
MAX_EPISODES = 400
MAX_SCANS = 80  # keep each 30-minute update bounded and fair
MIN_GAP_SECONDS = 0.65
RECENT_CHECK_MINUTES = 30
OLDER_CHECK_HOURS = 24


class SourceBlocked(Exception):
    pass


def valid_work_url(url):
    parsed = source.parsed_tvwiki_link(url)
    if not parsed or parsed[1].group("route") not in ("drama", "ent"):
        return ""
    return source.canonical_link(url)


def fetch_page(url):
    canonical = valid_work_url(url)
    if not canonical:
        raise ValueError("Not a verified TVWiki episode page")
    route = URL_RE.fullmatch(canonical).group("route")
    try:
        return source.get_detail(canonical, route)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 429):
            raise SourceBlocked("Source declined metadata access: HTTP " + str(exc.code)) from exc
        raise



def parse_episodes(source, work_id, route="drama"):
    """Return exact public episode links, or None if the source has no episode list."""
    section = LIST_RE.search(source)
    if not section:
        return None
    episodes = {}
    for anchor in ANCHOR_RE.finditer(section.group(1)):
        href = valid_work_url(html.unescape(anchor.group(1)))
        match = URL_RE.fullmatch(href) if href else None
        if not match or match.group("route") != route or match.group("work_id") != str(work_id) or not match.group("episode_id"):
            continue
        label = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", anchor.group(2)))).strip()
        number_match = NUMBER_RE.search(label)
        if not number_match:
            continue  # Never invent numbers for specials or unnumbered entries.
        number = int(number_match.group(1))
        if not 1 <= number <= 9999:
            continue
        episodes[number] = {"number": number, "label": f"{number}화", "pageUrl": href}
    return [episodes[n] for n in sorted(episodes)][-MAX_EPISODES:]


def _dt_iso(value):
    try:
        return dt.datetime.fromisoformat(str(value or ""))
    except (ValueError, TypeError):
        return None


def sync_episodes_for_category(catalog, category, route, timestamp=None):
    items = catalog.get("items") or []
    stamp = timestamp or dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    now = _dt_iso(stamp)
    if not now:
        raise ValueError("Invalid episode sync timestamp")
    eligible = []
    for item in items:
        if item.get("category") != category:
            continue
        url = valid_work_url(item.get("tvwikiPage"))
        # Some manual records contain episode links but no tvwikiPage.
        if not url:
            for episode in item.get("episodes") or []:
                url = valid_work_url(episode.get("pageUrl"))
                if url:
                    break
        if not url:
            continue
        matched = URL_RE.fullmatch(url)
        if matched is None or matched.group("route") != route:
            continue
        work_id = matched.group("work_id")
        is_recent = isinstance(item.get("tvwikiRank"), int) and item["tvwikiRank"] < 90
        last = _dt_iso(item.get("tvwikiEpisodeCheckedAt"))
        diff = (now - last).total_seconds() if last else float("inf")
        new_head = item.get("tvwikiEpisodeLastPage") != url
        need = new_head or diff >= (60 * RECENT_CHECK_MINUTES if is_recent else 3600 * OLDER_CHECK_HOURS)
        if need:
            eligible.append((0 if is_recent and new_head else 1 if is_recent else 2,
                             last or dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc),
                             item, url, work_id))
    eligible.sort(key=lambda x: (x[0], x[1], x[4]))
    # Preserve room for older programs; otherwise the 90 frequently updated
    # recent shows can starve thousands of old titles forever.
    recent_queue = [x for x in eligible if x[0] < 2]
    older_queue = [x for x in eligible if x[0] >= 2]
    scan_queue = recent_queue[:MAX_SCANS // 2] + older_queue[:MAX_SCANS // 2]
    if len(scan_queue) < MAX_SCANS:
        remaining = recent_queue[MAX_SCANS // 2:] + older_queue[MAX_SCANS // 2:]
        scan_queue += remaining[:MAX_SCANS - len(scan_queue)]
    inspected = changed = new_count = errors = skipped_unstructured = 0
    refusal = ""
    consecutive_errors = 0
    stalled = False
    for _, _, item, url, work_id in scan_queue:
        if inspected:
            time.sleep(MIN_GAP_SECONDS)
        try:
            raw = fetch_page(url)
            current = parse_episodes(raw, work_id, route=route)
        except SourceBlocked as exc:
            refusal = str(exc)
            LOG.warning("Stopping TVWiki episode sync after source refusal: %s", refusal)
            break
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
            errors += 1
            consecutive_errors += 1
            LOG.warning("TVWiki episode index unavailable for %s: %s", item.get("title"), exc)
            if consecutive_errors >= 6:
                stalled = True
                LOG.warning("Stopping episode scans after six consecutive source failures; existing links preserved")
                break
            continue
        consecutive_errors = 0
        inspected += 1
        item["tvwikiEpisodeCheckedAt"] = stamp
        item["tvwikiEpisodeLastPage"] = url
        if current is None:
            skipped_unstructured += 1
            continue
        existing = item.get("episodes") if isinstance(item.get("episodes"), list) else []
        combined = {
            int(ep["number"]): ep for ep in existing
            if isinstance(ep, dict) and isinstance(ep.get("number"), int)
            and 0 < ep["number"] < 10000
            and valid_work_url(ep.get("pageUrl"))
        }
        before = set(combined)
        modified = False
        for ep in current:
            old = combined.get(ep["number"])
            if old is None or old.get("pageUrl") != ep["pageUrl"]:
                combined[ep["number"]] = ep
                modified = True
        if modified:
            item["episodes"] = [combined[n] for n in sorted(combined)][-MAX_EPISODES:]
            changed += 1
            new_count += len(set(combined) - before)
            LOG.info("TVWiki %s %s: %s total verified episodes, +%s new",
                     category, item.get("title"), len(item["episodes"]), len(set(combined) - before))
    result = {
        "status": "blocked" if refusal else "partial" if (errors or stalled) else "ok",
        "checkedAt": stamp, "detailPagesChecked": inspected,
        "titlesWithEpisodeChanges": changed,
        "newEpisodes": new_count,
        "episodeScanQueue": max(0, len(eligible) - inspected),
        "parseWithoutEpisodeList": skipped_unstructured,
        "fetchErrors": errors,
        "reason": refusal or ("Consecutive metadata detail failures" if stalled else ""),
        "note": "Public TVWiki program episode links are checked; no media files or DRM bypass."
    }
    catalog["tvwikiEntEpisodeSync" if category == "예능" else "tvwikiEpisodeSync"] = result
    LOG.info("TVWiki %s episode sync: %s pages checked, %s titles updated, +%s episodes, queue %s, errors %s",
             category, inspected, changed, new_count, result["episodeScanQueue"], errors)
    return result


def sync_drama_episodes(catalog, timestamp=None):
    return sync_episodes_for_category(catalog, "드라마", "drama", timestamp=timestamp)


def sync_ent_episodes(catalog, timestamp=None):
    return sync_episodes_for_category(catalog, "예능", "ent", timestamp=timestamp)

