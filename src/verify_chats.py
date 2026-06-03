"""
Verify Telegram chat candidates by checking t.me preview pages.

tgstat's catalog is often outdated or polluted. This script checks each
candidate against the authoritative source — Telegram's own t.me preview —
to confirm:
    - the username actually exists
    - the resource is a GROUP (megagroup), not a broadcast channel
      (broadcast channels do not expose member lists)
    - current member and online counts

Input:  --candidates <file.json> with a list under "chats" (from
        discover_tgstat) OR a list under "candidates" of raw usernames.
        Additional seed usernames can be passed via --seed.

Output: data/verified_chats.json — only valid groups with members above
        the threshold, sorted by activity.

Usage:
    python -m src.verify_chats --candidates data/chats_tech.json \\
                               --min-members 1000 \\
                               --seed seeds.txt
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass, asdict, field
from pathlib import Path

import cloudscraper
from bs4 import BeautifulSoup

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


@dataclass
class ChatInfo:
    username: str
    title: str | None = None
    description: str | None = None
    members: int = 0
    online: int = 0
    is_group: bool = False
    tme_status: str | None = None
    extra: dict = field(default_factory=dict)


def make_scraper() -> cloudscraper.CloudScraper:
    scraper = cloudscraper.create_scraper(
        browser={"browser": "chrome", "platform": "windows", "mobile": False}
    )
    scraper.headers.update({
        "User-Agent": USER_AGENT,
        "Accept-Language": "en-US,en;q=0.9",
    })
    return scraper


def check_tme(scraper: cloudscraper.CloudScraper, username: str) -> ChatInfo:
    info = ChatInfo(username=username)
    try:
        response = scraper.get(f"https://t.me/{username}", timeout=15, allow_redirects=True)
    except Exception as exc:
        info.tme_status = f"error:{exc}"
        return info
    if response.status_code != 200:
        info.tme_status = f"http_{response.status_code}"
        return info

    soup = BeautifulSoup(response.text, "lxml")
    title_el = soup.find(class_="tgme_page_title")
    desc_el = soup.find(class_="tgme_page_description")
    extra_el = soup.find(class_="tgme_page_extra")

    if title_el:
        info.title = title_el.get_text(" ", strip=True)
    if desc_el:
        info.description = desc_el.get_text(" ", strip=True)[:300]
    if extra_el:
        text = extra_el.get_text(" ", strip=True)
        info.tme_status = text

        match = re.search(r"([\d\s]+)\s*(?:members|subscribers|подписч|участ)", text, re.IGNORECASE)
        if match:
            digits = re.sub(r"\D", "", match.group(1))
            info.members = int(digits) if digits else 0

        match = re.search(r"([\d\s]+)\s*online", text, re.IGNORECASE)
        if match:
            digits = re.sub(r"\D", "", match.group(1))
            info.online = int(digits) if digits else 0

        info.is_group = "online" in text.lower() or "members" in text.lower()

    return info


def extract_usernames_from_text(text: str) -> set[str]:
    return {match.group(1) for match in re.finditer(r"@([A-Za-z][A-Za-z0-9_]{3,31})", text or "")}


def load_candidates(args: argparse.Namespace) -> list[str]:
    usernames: list[str] = []

    if args.candidates:
        data = json.loads(Path(args.candidates).read_text(encoding="utf-8"))
        for entry in data.get("chats", data.get("candidates", [])):
            if isinstance(entry, str):
                usernames.append(entry)
            elif isinstance(entry, dict) and entry.get("username"):
                usernames.append(entry["username"])
                if args.expand_descriptions and entry.get("description"):
                    usernames.extend(extract_usernames_from_text(entry["description"]))

    if args.seed:
        seed_text = Path(args.seed).read_text(encoding="utf-8")
        usernames.extend(
            line.strip().lstrip("@")
            for line in seed_text.splitlines()
            if line.strip() and not line.strip().startswith("#")
        )

    # dedupe preserving order
    seen = set()
    return [u for u in usernames if not (u.lower() in seen or seen.add(u.lower()))]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidates", help="JSON file with chats/candidates list")
    parser.add_argument("--seed", help="text file with extra usernames (one per line)")
    parser.add_argument("--expand-descriptions", action="store_true",
                        help="also pull @usernames mentioned in chat descriptions")
    parser.add_argument("--min-members", type=int, default=1000)
    parser.add_argument("--output", default="data/verified_chats.json")
    parser.add_argument("--delay", type=float, default=0.15)
    args = parser.parse_args()

    usernames = load_candidates(args)
    if not usernames:
        print("No candidates. Provide --candidates and/or --seed.")
        return 1
    print(f"Checking {len(usernames)} candidates via t.me ...")

    scraper = make_scraper()
    results: list[ChatInfo] = []
    for i, username in enumerate(usernames, 1):
        info = check_tme(scraper, username)
        results.append(info)
        flag = "GROUP" if info.is_group else "----"
        title = (info.title or "")[:35]
        print(f"  [{i:>3}/{len(usernames)}] {flag} @{info.username:30s} "
              f"members={info.members:>7}  online={info.online:>5}  {title}")
        time.sleep(args.delay)

    verified = [
        r for r in results
        if r.is_group and r.members >= args.min_members
    ]
    verified.sort(key=lambda r: (r.online, r.members), reverse=True)

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps({
            "scraped_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "min_members": args.min_members,
            "total_checked": len(results),
            "total_verified": len(verified),
            "groups": [asdict(r) for r in verified],
            "all_checked": [asdict(r) for r in results],
        }, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(f"\nVerified groups ({len(verified)}/{len(results)}) -> {out_path}")
    for r in verified[:20]:
        title = (r.title or "")[:40]
        print(f"  @{r.username:30s}  members={r.members:>7}  online={r.online:>5}  | {title}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
