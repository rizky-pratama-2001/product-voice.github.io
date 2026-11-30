"""Build Jekyll briefing data from public RSS, with a last-good snapshot per feed."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
import json
import os
from pathlib import Path
from textwrap import shorten
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree


FEEDS = {
    "bea": (
        "https://apps.bea.gov/rss/rss.xml",
        "U.S. Bureau of Economic Analysis",
        "Economy",
        {"www.bea.gov", "bea.gov", "apps.bea.gov"},
    ),
    "fed": (
        "https://www.federalreserve.gov/feeds/press_monetary.xml",
        "Federal Reserve",
        "Monetary policy",
        {"www.federalreserve.gov", "federalreserve.gov"},
    ),
}
MAX_BYTES = 2 * 1024 * 1024
ITEM_LIMIT = 6


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def clean_text(value):
    parser = PlainText()
    parser.feed(value)
    parser.close()
    return " ".join(" ".join(parser.parts).split())


def recent_items(items):
    by_link = {}
    for item in sorted(items, key=lambda item: item["published"], reverse=True):
        by_link.setdefault(item["url"], item)
    return list(by_link.values())[:ITEM_LIMIT]


def parse_feed(xml, source, topic, allowed_hosts):
    items = []
    for entry in ElementTree.fromstring(xml).findall("./channel/item"):
        title = clean_text(entry.findtext("title", default=""))
        link = entry.findtext("link", default="").strip()
        try:
            url = urlsplit(link)
            date = parsedate_to_datetime(entry.findtext("pubDate", default=""))
        except (TypeError, ValueError, OverflowError):
            continue
        if not title or url.scheme != "https" or url.hostname not in allowed_hosts or url.username:
            continue
        published = date.replace(tzinfo=date.tzinfo or timezone.utc).astimezone(timezone.utc)
        summary = clean_text(entry.findtext("description", default=""))
        items.append({
            "title": title,
            "date": date.date().isoformat(),
            "published": published.isoformat(),
            "topic": topic,
            "source": source,
            "summary": shorten(summary, width=210, placeholder="…") if summary != title else "",
            "url": url._replace(fragment="").geturl(),
        })
    return recent_items(items)


def fetch_feed(feed):
    url, source, topic, allowed_hosts = feed
    request = Request(url, headers={"User-Agent": "RizkyPratamaBlog-Briefing/1.0 (RSS reader)"})
    try:
        with urlopen(request, timeout=12) as response:
            xml = response.read(MAX_BYTES + 1)
        if len(xml) > MAX_BYTES:
            raise ValueError("RSS exceeds the size limit")
        items = parse_feed(xml, source, topic, allowed_hosts)
        if items:
            print(f"{source}: fetched {len(items)} items.")
            return items
        print(f"Warning: {source} supplied no valid articles. Using cached articles if available.")
    except (OSError, URLError, ValueError, ElementTree.ParseError) as exc:
        print(f"Warning: {source} is unavailable ({exc}). Using cached articles if available.")
    return []


def read_cache(path):
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(cached, dict):
            return {
                key: items for key, items in cached.items()
                if key in FEEDS and isinstance(items, list)
                and all(isinstance(item, dict) and {"published", "url"} <= item.keys() for item in items)
            }
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        print(f"Warning: could not read the briefing cache ({exc}).")
    return {}


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    cached = read_cache(args.cache)
    with ThreadPoolExecutor(max_workers=len(FEEDS)) as pool:
        fetched = list(pool.map(fetch_feed, FEEDS.values()))
    current = {
        key: items or cached.get(key, [])
        for key, items in zip(FEEDS, fetched)
    }
    changed = any(current.values()) and current != cached
    if changed:
        write_json(args.cache, current)
    items = recent_items(item for entries in current.values() for item in entries)
    write_json(args.output, {"items": items})
    print(f"Briefing: {len(items)} cards." if items else "Briefing: using manual Jekyll fallback data.")
    if output_file := os.environ.get("GITHUB_OUTPUT"):
        with open(output_file, "a", encoding="utf-8") as output:
            output.write(f"cache_changed={str(changed).lower()}\n")


if __name__ == "__main__":
    main()
