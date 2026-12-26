"""Offline regression coverage for automatic TVWiki hostname rotation."""
import re
import tvwiki_source as source
from sync_catalog import migrate_tvwiki_hosts
from sync_tvwiki_recent import parse_page
from sync_tvwiki_episodes import parse_episodes, valid_work_url
from sync_tvwiki_kor import valid_movie_url, work_id

def listing(host, route="movie", count=20):
    return '<div id="list_type"><ul>' + ''.join(
        '<li><div class="box"><a href="https://%s/%s/%d/%d" class="title2">작품 %d</a></div></li>'
        % (host, route, 36700 + n, 406700000 + n, n)
        for n in range(count)
    ) + '</ul></div>'

assert source.index_host_from_markup(listing("tvwiki70.net")) == "tvwiki70.net"
assert source.trusted_host("tvwiki27.site")
assert source.parsed_tvwiki_link("https://tvwiki27.site/drama/124/555", "drama")
assert not source.trusted_host("tvwiki27.site.evil.test")
assert source.index_host_from_markup(listing("tvwiki27.site")) == "tvwiki27.site"
assert "tvwiki28.site" in source.probe_host_candidates("tvwiki27.site")
assert source.index_host_from_markup(listing("tvwiki70.net", count=4)) == ""
assert source.index_host_from_markup(listing("untrusted.example")) == ""
assert not source.trusted_host("tvwiki70.net.evil.example")
assert not source.trusted_host("login.tvwiki70.net")
assert not source.trusted_host("tvwiki0.net")
assert source.parsed_tvwiki_link("https://tvwiki69.net/drama/234/567", "drama")
assert not source.parsed_tvwiki_link("http://tvwiki70.net/drama/234/567")
assert not source.parsed_tvwiki_link("https://tvwiki70.net/drama/234/random")

# Old index page still returns HTTP 200 but its actual title anchors point
# to a different domain, which must be independently checked before use.
was = source._download
try:
    calls = []
    def fake_download(url, route=None, timeout=20):
        calls.append(url)
        if "tvwiki61.net" in url:
            return listing("tvwiki70.net"), "tvwiki61.net"
        if "tvwiki70.net" in url:
            return listing("tvwiki70.net"), "tvwiki70.net"
        raise AssertionError("Unexpected probe " + url)
    source._ACTIVE_HOST = None
    source._download = fake_download
    assert source.discover_host("tvwiki61.net") == "tvwiki70.net"
    assert len(calls) == 2, calls
finally:
    source._download = was
# When the previous domains are dead rather than redirected, successor
# discovery must still find a verified current public metadata list.
source._ACTIVE_HOST = None
assert "tvwiki70.net" in source.probe_host_candidates("tvwiki61.net")
try:
    calls = []
    def simulated_offline(url, route=None, timeout=20):
        calls.append(url)
        if "tvwiki70.net" in url:
            return listing("tvwiki70.net"), "tvwiki70.net"
        raise source.urllib.error.URLError("Old hostname is offline")
    source._download = simulated_offline
    assert source.discover_host("tvwiki61.net") == "tvwiki70.net"
    assert len(calls) >= 2
finally:
    source._download = was
source.activate_host("tvwiki70.net")

assert valid_work_url("https://tvwiki61.net/drama/7/9") == "https://tvwiki70.net/drama/7/9"
assert valid_movie_url("https://tvwiki61.net/kor_movie/35812/406792475") == "https://tvwiki70.net/kor_movie/35812/406792475"
assert work_id("https://tvwiki61.net/kor_movie/35812/406792475") == "35812"
assert parse_page(listing("tvwiki70.net", "drama"), "드라마", "drama")[0]["tvwikiPage"].startswith("https://tvwiki70.net/")
ent = listing("tvwiki70.net", "ent")
assert len(parse_page(ent, "예능", "ent")) == 20
sample = {"items": [{
    "id": "tvwiki-drama-7", "category": "드라마",
    "tvwikiPage": "https://tvwiki61.net/drama/7/9",
    "tvwikiEpisodeCheckedAt": "2026-11-30T01:00:00+00:00",
    "episodes": [
        {"number": 1, "pageUrl": "https://tvwiki61.net/drama/7/8"},
        {"number": 2, "pageUrl": "https://tvwiki61.net/drama/7/9"},
    ]
}]}
count = migrate_tvwiki_hosts(sample)
assert count == 3, count
assert sample["items"][0]["episodes"][0]["number"] == 1
assert sample["items"][0]["episodes"][1]["pageUrl"] == "https://tvwiki70.net/drama/7/9"
assert sample["items"][0]["tvwikiEpisodeCheckedAt"] == ""
assert sample["tvwikiSourceHost"] == "tvwiki70.net"
assert migrate_tvwiki_hosts(sample) == 0

body = '<div id="other_list"><ul>' + ''.join(
    '<li><a href="https://tvwiki70.net/drama/7/%d" class="title on ep-link">가상 드라마 %d화</a></li>'
    % (406700000 + n, n) for n in (1, 2, 3)
) + '</ul></div>'
episodes = parse_episodes(body, "7", "drama")
assert [ep["number"] for ep in episodes] == [1, 2, 3], episodes
assert episodes[-1]["pageUrl"] == "https://tvwiki70.net/drama/7/406700003"
print("TVWiki auto-host detection, migration, new titles and episodes: OK")
