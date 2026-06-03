# Telegram Chat Scraper

A three-stage Python pipeline for **audience research** on public
Telegram supergroups:

1. **Discover** thematic chats via the [tgstat.com](https://tgstat.com)
   catalog.
2. **Verify** each candidate against the authoritative `t.me` preview
   (exists? group? how big?).
3. **Fetch** public participants through Telethon (MTProto) using three
   complementary modes that overlap and merge into a single deduplicated
   dataset.

The output is a JSON document per chat (or batch) with the user `id`,
`username`, names, language code, last-seen status, and the list of
sources each user was found through.

> **Built for analysis, not outreach.** This tool reads public Telegram
> data through documented APIs. It does **not** message, invite, or add
> anyone. Doing so with the collected dataset will get your account
> banned by Telegram's spam filter — see [Ethics & ToS](#ethics--tos).

---

## Why this exists

Public Telegram communities are a goldmine for audience research —
who is interested in NLP, who is hiring DevOps, where the active
Python conversations happen — but the data is scattered and Telegram
itself does not provide a clean way to list members programmatically.

The Bot API does not return chat members at all. tgstat shows
anonymized statistics. The only API surface that exposes participants
is MTProto, and only for groups, and only with a user-authenticated
client. And large public groups are deliberately rate-capped to ~200
entries per default request, so a naive `iter_participants` call gives
a tiny, useless sample.

This project handles each of those constraints explicitly and
documents which steps work, which do not, and why.

---

## Pipeline

```
1. discover_tgstat.py   →   chats_<category>.json    (candidates from tgstat)
2. verify_chats.py      →   verified_chats.json      (confirmed via t.me)
3. fetch_users.py       →   users.json               (participants via MTProto)
```

Each stage is a standalone script — re-run the last stage on a new
target without redoing the earlier ones. See
[`docs/architecture.md`](docs/architecture.md) for the full design.

---

## Quick start

```bash
git clone https://github.com/<you>/telegram-chat-scraper.git
cd telegram-chat-scraper
python -m venv .venv && source .venv/bin/activate   # or .venv\Scripts\activate on Windows
pip install -r requirements.txt
```

Get your Telegram API credentials at <https://my.telegram.org>
(API development tools → create application — it is free, no quotas).
Either export them as environment variables or let the script prompt
you on first run:

```bash
export TG_API_ID=1234567
export TG_API_HASH=0123456789abcdef0123456789abcdef
export TG_PHONE=+10000000000
```

### Stage 1 — discover

```bash
python -m src.discover_tgstat --category tech --limit 50
```

Writes `data/chats_tech.json` — top tech chats from tgstat sorted by
member count.

### Stage 2 — verify

```bash
python -m src.verify_chats --candidates data/chats_tech.json \
                           --min-members 1000
```

Hits each `t.me/<username>` page, confirms the chat is a public
supergroup of sufficient size, writes `data/verified_chats.json`.

### Stage 3 — fetch users

Single chat, all three collection modes:

```bash
python -m src.fetch_users --chat Python --mode all --limit 10000
```

Batch over every group from stage 2:

```bash
python -m src.fetch_users --chats-file data/verified_chats.json \
                          --mode all --limit 10000
```

Writes `data/users.json` (or `--output <path>`).

---

## Collection modes

`fetch_users.py --mode` accepts:

| Mode         | What it does                                              | Typical yield (100k group) |
|--------------|-----------------------------------------------------------|----------------------------|
| `recent`     | Default `iter_participants` — Telegram caps the response  | 100 – 200                  |
| `aggressive` | Iterates `iter_participants(search=<prefix>)` over `a-z`, `а-я`, `0-9` | 3 000 – 8 000   |
| `messages`   | Walks `iter_messages` and collects unique `sender_id`s    | 500 – 2 000 (active users) |
| `all`        | Runs all three and merges by `user.id`                    | union of the above         |

Why all three? They overlap but each catches users the others miss.
`recent` returns who Telegram considers "most active *now*". `aggressive`
walks the full username/name space. `messages` finds people who *spoke*
recently, regardless of whether their `recent` flag is set. The merge
gives the strongest available coverage of a public group.

See [`docs/architecture.md`](docs/architecture.md) for the rate-limit
handling, prefix set, and how `FloodWaitError` is recovered.

---

## Output schema

```json
{
  "scraped_at": "2026-05-27 20:33:10",
  "targets": ["natural_language_processing"],
  "modes": ["recent", "aggressive", "messages"],
  "total_unique": 6950,
  "per_chat": [
    {
      "chat": "natural_language_processing",
      "title": "Natural Language Processing",
      "is_megagroup": true,
      "modes": {
        "recent":     {"added": 198,  "elapsed": 6.2},
        "aggressive": {"added": 6643, "elapsed": 134.8},
        "messages":   {"added": 109,  "elapsed": 46.4}
      }
    }
  ],
  "users": [
    {
      "id": 100000001,
      "username": "example_user_1",
      "first_name": "Alex",
      "last_name": null,
      "is_bot": false,
      "is_premium": true,
      "lang_code": "en",
      "status": "recently",
      "last_seen": null,
      "chats": ["natural_language_processing"],
      "sources": ["recent", "search:a", "from_message"]
    }
  ]
}
```

Sample documents live under [`examples/`](examples/).

---

## What is and is not possible

| Source         | Member list? | Why                                                    |
|----------------|-------------:|--------------------------------------------------------|
| Bot API        | ❌           | `getChatMembers` does not exist for non-admin bots     |
| tgstat.com     | ❌           | Only anonymized aggregate stats are published          |
| t.me preview   | ❌           | Shows total count and a few message previews only     |
| MTProto group  | ✅ (capped)   | Up to ~10 000 entries per group across all modes      |
| MTProto channel (broadcast) | ❌ | Telegram protocol hides subscribers from everyone, including the channel owner |

Broadcast channels like `@durov` or `@github` will be skipped
automatically — `fetch_users.py` reports `broadcast — skipping`. The
right target is always a **supergroup** (`megagroup=true`).

---

## Ethics & ToS

Telegram allows reading public groups through MTProto — that's how
every official Telegram client works. **What gets accounts banned is
what you *do* with the collected data:**

| Action                                  | Outcome                                              |
|-----------------------------------------|------------------------------------------------------|
| Mass-DM cold messages to collected users | `PeerFloodError` → spam ban within ~50 messages    |
| Mass-invite collected users to your channel | `addChatUser` blocked → account ban; ~80% of users refuse the invite anyway via privacy settings |
| Selling / publishing the user list       | ToS violation + data-protection law in most regions |
| Aggregate analysis (sizing, topics, language mix) | Standard audience research, no issue       |

This repository ships **only the read pipeline**. Do not add invite or
messaging code on top of it — that is what spammers do, and Telegram is
very good at detecting it.

---

## Project layout

```
.
├── src/
│   ├── discover_tgstat.py     # stage 1
│   ├── verify_chats.py        # stage 2
│   └── fetch_users.py         # stage 3
├── docs/
│   └── architecture.md
├── examples/
│   ├── sample_chats.json
│   └── sample_users.json
├── requirements.txt
├── .env.example
├── LICENSE                    # MIT
└── README.md
```

---

## Stack

- [Telethon](https://docs.telethon.dev/) — MTProto client
- [cloudscraper](https://pypi.org/project/cloudscraper/) — bypasses
  the Cloudflare challenge tgstat sits behind
- [BeautifulSoup4](https://www.crummy.com/software/BeautifulSoup/) +
  [lxml](https://lxml.de/) — HTML parsing

---

## License

MIT. See [`LICENSE`](LICENSE).
