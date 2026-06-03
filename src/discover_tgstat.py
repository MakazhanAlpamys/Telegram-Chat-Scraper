"""
Discover Telegram chats by category from tgstat.com.

Fetches the public catalog at tgstat.com/ru/ratings/chats/<category>
and saves a JSON list of chats with their username, title, and member
count, sorted by size.

Categories observed to work:
    tech, education, blogs

Usage:
    python -m src.discover_tgstat --category tech --limit 50

Output:
    data/chats_<category>.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from urllib.parse import urljoin

import cloudscraper
from bs4 import BeautifulSoup

BASE_URL = "https://tgstat.com"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


@dataclass
class Chat:
    username: str
    title: str
    members: int | None
    url: str
    tgstat_url: str


def parse_members(text: str) -> int | None:
    match = re.search(r"([\d\s ]{1,15})\s*участник", text)
    if not match:
        return None
    digits = re.sub(r"\D", "", match.group(1))
    return int(digits) if digits else None


def extract_chats(soup: BeautifulSoup) -> list[Chat]:
    chats: dict[str, Chat] = {}

    for anchor in soup.find_all("a", href=True):
        match = re.search(r"/chat/@([A-Za-z0-9_]{3,32})", anchor["href"])
        if not match:
            continue
        username = match.group(1)
        if username.lower() in chats:
            continue

        block = (
            anchor.find_parent(class_=re.compile(r"(peer-item|chat|row|card)"))
            or anchor.parent
        )
        text = block.get_text(" ", strip=True) if block else anchor.get_text(" ", strip=True)
        members = parse_members(text)

        title = ""
        for line in re.split(r"\s{2,}|\n", text):
            line = line.strip()
            if line and "участник" not in line and not re.fullmatch(r"[\d\s]+", line):
                title = line[:80]
                break

        chats[username.lower()] = Chat(
            username=username,
            title=title,
            members=members,
            url=f"https://t.me/{username}",
            tgstat_url=f"https://tgstat.com/ru/chat/@{username}",
        )

    return list(chats.values())


def discover(category: str, limit: int) -> list[Chat]:
    url = urljoin(BASE_URL, f"/ru/ratings/chats/{category}?sort=members")
    scraper = cloudscraper.create_scraper(
        browser={"browser": "chrome", "platform": "windows", "mobile": False}
    )
    scraper.headers.update({
        "User-Agent": USER_AGENT,
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
    })

    print(f"GET {url}")
    response = scraper.get(url, timeout=30)
    if response.status_code != 200:
        raise SystemExit(f"HTTP {response.status_code}")

    soup = BeautifulSoup(response.text, "lxml")
    chats = extract_chats(soup)
    chats.sort(key=lambda c: c.members or 0, reverse=True)
    return chats[:limit]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--category", default="tech",
                        help="tgstat category slug (tech, education, blogs)")
    parser.add_argument("--limit", type=int, default=50,
                        help="max chats to keep")
    parser.add_argument("--output", default=None,
                        help="output path (default: data/chats_<category>.json)")
    args = parser.parse_args()

    chats = discover(args.category, args.limit)
    out_path = Path(args.output or f"data/chats_{args.category}.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps({
            "source": f"{BASE_URL}/ru/ratings/chats/{args.category}",
            "category": args.category,
            "scraped_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "total": len(chats),
            "chats": [asdict(c) for c in chats],
        }, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(f"Saved {len(chats)} chats -> {out_path}")
    for chat in chats[:10]:
        members = f"{chat.members:>10,}" if chat.members else "        ??"
        print(f"  @{chat.username:30s} {members}  {chat.title}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
