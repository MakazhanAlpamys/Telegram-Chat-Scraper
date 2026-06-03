"""
Collect public members of Telegram supergroups via MTProto (Telethon).

Supports three collection modes that can be combined:

    recent      Default iter_participants. Fast but Telegram caps the result
                at ~100-200 entries for large public groups (anti-scraping).

    aggressive  Iterates iter_participants with search prefixes
                (a-z, а-я, 0-9). Each prefix returns up to ~200 unique
                entries — yields thousands of unique users for a 100k group.

    messages    Walks iter_messages and collects unique sender_ids.
                Returns ACTIVE participants (those who posted recently).

For a single chat all three modes can be run and merged. For multiple
chats the script merges across chats too, tagging each user with the
list of chats they were found in.

Credentials are taken from environment or a local credentials JSON.
Get your api_id / api_hash at https://my.telegram.org

Usage:
    python -m src.fetch_users --chat Python --mode all --limit 10000
    python -m src.fetch_users --chats-file data/verified_chats.json \\
                              --mode all --limit 10000
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import string
import sys
import time
from dataclasses import dataclass, asdict, field
from pathlib import Path

from telethon import TelegramClient
from telethon.errors import (
    ChannelPrivateError,
    ChatAdminRequiredError,
    FloodWaitError,
    SessionPasswordNeededError,
    UsernameNotOccupiedError,
)
from telethon.tl.functions.channels import JoinChannelRequest
from telethon.tl.types import (
    Channel,
    User,
    UserStatusEmpty,
    UserStatusLastMonth,
    UserStatusLastWeek,
    UserStatusOffline,
    UserStatusOnline,
    UserStatusRecently,
)

HERE = Path(__file__).resolve().parent.parent
CREDS_PATH = HERE / "tg_creds.json"
SESSION_NAME = str(HERE / "tg_session")
DEFAULT_OUTPUT = HERE / "data" / "users.json"

SEARCH_PREFIXES = (
    list(string.ascii_lowercase)
    + list("абвгдежзиклмнопрстуфхцчшщыэюя")
    + list(string.digits)
)


@dataclass
class TgUser:
    id: int
    username: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    phone: str | None = None
    is_bot: bool = False
    is_premium: bool = False
    lang_code: str | None = None
    status: str | None = None
    last_seen: str | None = None
    chats: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# Credentials                                                                  #
# --------------------------------------------------------------------------- #

def load_credentials() -> tuple[int, str, str]:
    """Load (api_id, api_hash, phone) from env, file, or interactive prompt."""
    api_id = os.getenv("TG_API_ID")
    api_hash = os.getenv("TG_API_HASH")
    phone = os.getenv("TG_PHONE")
    if api_id and api_hash and phone:
        return int(api_id), api_hash, phone

    if CREDS_PATH.exists():
        data = json.loads(CREDS_PATH.read_text(encoding="utf-8"))
        return int(data["api_id"]), data["api_hash"], data["phone"]

    print("First run. Get api_id / api_hash at https://my.telegram.org")
    api_id = int(input("api_id: ").strip())
    api_hash = input("api_hash: ").strip()
    phone = input("phone (+1234567890): ").strip()
    CREDS_PATH.write_text(json.dumps({
        "api_id": api_id, "api_hash": api_hash, "phone": phone,
    }), encoding="utf-8")
    print(f"  saved to {CREDS_PATH}")
    return api_id, api_hash, phone


# --------------------------------------------------------------------------- #
# Helpers                                                                      #
# --------------------------------------------------------------------------- #

def humanize_status(status) -> tuple[str | None, str | None]:
    if status is None or isinstance(status, UserStatusEmpty):
        return None, None
    if isinstance(status, UserStatusOnline):
        return "online", status.expires.isoformat() if status.expires else None
    if isinstance(status, UserStatusOffline):
        return "offline", status.was_online.isoformat() if status.was_online else None
    if isinstance(status, UserStatusRecently):
        return "recently", None
    if isinstance(status, UserStatusLastWeek):
        return "last_week", None
    if isinstance(status, UserStatusLastMonth):
        return "last_month", None
    return type(status).__name__, None


def make_record(user: User, source: str, chat_username: str) -> TgUser:
    status, last_seen = humanize_status(user.status)
    return TgUser(
        id=user.id,
        username=user.username,
        first_name=user.first_name,
        last_name=user.last_name,
        phone=user.phone,
        is_bot=bool(user.bot),
        is_premium=bool(getattr(user, "premium", False)),
        lang_code=getattr(user, "lang_code", None),
        status=status,
        last_seen=last_seen,
        chats=[chat_username],
        sources=[source],
    )


def merge_into(base: dict[int, TgUser], record: TgUser) -> None:
    if record.id not in base:
        base[record.id] = record
        return
    existing = base[record.id]
    for chat in record.chats:
        if chat not in existing.chats:
            existing.chats.append(chat)
    for source in record.sources:
        if source not in existing.sources:
            existing.sources.append(source)


# --------------------------------------------------------------------------- #
# Collectors                                                                   #
# --------------------------------------------------------------------------- #

async def collect_recent(client, entity, chat: str, limit: int,
                         out: dict[int, TgUser]) -> int:
    before = len(out)
    async for user in client.iter_participants(entity, limit=limit):
        if isinstance(user, User):
            merge_into(out, make_record(user, "recent", chat))
            if (len(out) - before) % 100 == 0:
                print(f"    recent: +{len(out) - before}")
    return len(out) - before


async def collect_aggressive(client, entity, chat: str, limit: int,
                             out: dict[int, TgUser]) -> int:
    before = len(out)
    seen_local: set[int] = set()
    for i, prefix in enumerate(SEARCH_PREFIXES, 1):
        if len(seen_local) >= limit:
            break
        prev = len(seen_local)
        try:
            async for user in client.iter_participants(entity, search=prefix, limit=200):
                if isinstance(user, User) and user.id not in seen_local:
                    seen_local.add(user.id)
                    merge_into(out, make_record(user, f"search:{prefix}", chat))
                    if len(seen_local) >= limit:
                        break
        except FloodWaitError as exc:
            wait = min(exc.seconds, 60)
            print(f"    flood wait {wait}s")
            await asyncio.sleep(wait)
        except Exception as exc:
            print(f"    '{prefix}' error: {exc}")
        if i % 10 == 0:
            print(f"    aggressive [{i:>2}/{len(SEARCH_PREFIXES)}]  +{len(seen_local) - prev}  local={len(seen_local)}")
        await asyncio.sleep(0.25)
    return len(out) - before


async def collect_from_messages(client, entity, chat: str, msg_limit: int,
                                out: dict[int, TgUser]) -> int:
    before = len(out)
    scanned = 0
    seen_local: set[int] = set()
    async for message in client.iter_messages(entity, limit=msg_limit):
        scanned += 1
        if not message.sender_id or message.sender_id in seen_local:
            continue
        sender = await message.get_sender()
        if isinstance(sender, User):
            seen_local.add(sender.id)
            merge_into(out, make_record(sender, "from_message", chat))
        if scanned % 500 == 0:
            print(f"    messages scanned={scanned}  found={len(seen_local)}")
    return len(out) - before


# --------------------------------------------------------------------------- #
# Per-chat orchestration                                                       #
# --------------------------------------------------------------------------- #

async def process_chat(client, target: str, modes: list[str], limit: int,
                       msg_limit: int, out: dict[int, TgUser]) -> dict:
    print(f"\n=== @{target} ===")
    try:
        entity = await client.get_entity(target)
    except (UsernameNotOccupiedError, ValueError) as exc:
        print(f"  not found: {exc}")
        return {"chat": target, "status": "not_found"}

    is_broadcast = bool(getattr(entity, "broadcast", False))
    is_megagroup = bool(getattr(entity, "megagroup", False))
    if is_broadcast and not is_megagroup:
        print("  broadcast channel — skipping (Telegram hides subscribers)")
        return {"chat": target, "status": "broadcast"}

    if isinstance(entity, Channel):
        try:
            await client(JoinChannelRequest(entity))
        except Exception:
            pass

    stats: dict = {"chat": target, "title": getattr(entity, "title", target),
                   "is_megagroup": is_megagroup, "modes": {}}

    try:
        if "recent" in modes:
            t = time.time()
            added = await collect_recent(client, entity, target, limit, out)
            stats["modes"]["recent"] = {"added": added,
                                        "elapsed": round(time.time() - t, 1)}
        if "aggressive" in modes:
            t = time.time()
            added = await collect_aggressive(client, entity, target, limit, out)
            stats["modes"]["aggressive"] = {"added": added,
                                            "elapsed": round(time.time() - t, 1)}
        if "messages" in modes:
            t = time.time()
            added = await collect_from_messages(client, entity, target, msg_limit, out)
            stats["modes"]["messages"] = {"added": added,
                                          "elapsed": round(time.time() - t, 1)}
    except (ChannelPrivateError, ChatAdminRequiredError) as exc:
        print(f"  no access: {exc}")
        stats["status"] = f"no_access: {exc}"
    return stats


# --------------------------------------------------------------------------- #
# Entrypoint                                                                   #
# --------------------------------------------------------------------------- #

MODE_GROUPS = {
    "recent": ["recent"],
    "aggressive": ["aggressive"],
    "messages": ["messages"],
    "all": ["recent", "aggressive", "messages"],
}


def load_targets(args: argparse.Namespace) -> list[str]:
    if args.chat:
        return [args.chat.lstrip("@")]
    if args.chats_file:
        data = json.loads(Path(args.chats_file).read_text(encoding="utf-8"))
        return [
            g["username"]
            for g in data.get("groups", data.get("chats", []))
            if g.get("username")
        ]
    raise SystemExit("Provide --chat or --chats-file")


async def main_async(args: argparse.Namespace) -> int:
    api_id, api_hash, phone = load_credentials()
    targets = load_targets(args)
    modes = MODE_GROUPS[args.mode]

    print(f"Targets: {len(targets)}  modes: {modes}  limit={args.limit}  msg_limit={args.msg_limit}")

    client = TelegramClient(SESSION_NAME, api_id, api_hash)
    await client.connect()
    if not await client.is_user_authorized():
        await client.send_code_request(phone)
        code = input("Code from Telegram: ").strip()
        try:
            await client.sign_in(phone, code)
        except SessionPasswordNeededError:
            password = getpass.getpass("2FA password: ")
            await client.sign_in(password=password)

    merged: dict[int, TgUser] = {}
    per_chat: list[dict] = []
    started = time.time()

    for target in targets:
        stats = await process_chat(client, target, modes,
                                   args.limit, args.msg_limit, merged)
        per_chat.append(stats)

    elapsed = round(time.time() - started, 1)
    out_path = Path(args.output or DEFAULT_OUTPUT)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps({
            "scraped_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "targets": targets,
            "modes": modes,
            "elapsed_sec": elapsed,
            "total_unique": len(merged),
            "per_chat": per_chat,
            "users": [asdict(u) for u in merged.values()],
        }, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )

    print("\n=== SUMMARY ===")
    for stat in per_chat:
        print(f"  @{stat.get('chat'):30s} {stat.get('modes') or stat.get('status')}")
    print(f"  total unique: {len(merged)}  ({elapsed}s)")
    print(f"  -> {out_path}")

    await client.disconnect()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--chat", help="single chat username (e.g. Python)")
    src.add_argument("--chats-file", help="JSON with verified groups list")
    parser.add_argument("--mode", choices=list(MODE_GROUPS.keys()), default="aggressive")
    parser.add_argument("--limit", type=int, default=10000, help="max users per chat per mode")
    parser.add_argument("--msg-limit", type=int, default=3000, help="messages to scan in messages mode")
    parser.add_argument("--output", help="output JSON path (default: data/users.json)")
    args = parser.parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
