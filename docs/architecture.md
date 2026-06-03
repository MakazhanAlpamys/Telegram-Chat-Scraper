# Architecture

The scraper is a three-stage pipeline. Each stage is a separate script
that reads the previous stage's output and writes JSON for the next one,
so any stage can be re-run independently.

```
┌─────────────────────────┐    ┌──────────────────────┐    ┌──────────────────────┐
│ 1. discover_tgstat.py   │    │ 2. verify_chats.py   │    │ 3. fetch_users.py    │
│                         │    │                      │    │                      │
│ Crawl tgstat.com/ru     │ ─► │ Confirm via t.me     │ ─► │ Telethon (MTProto)   │
│ /ratings/chats/<cat>    │    │ preview pages:       │    │ for each verified    │
│                         │    │  - exists?           │    │ supergroup:          │
│ → candidates with       │    │  - megagroup?        │    │  - recent            │
│   username, size        │    │  - real member count │    │  - aggressive        │
│                         │    │                      │    │  - messages          │
│                         │    │ Filter by min size,  │    │ Merge by user.id     │
│                         │    │ sort by activity     │    │ across modes & chats │
└─────────────────────────┘    └──────────────────────┘    └──────────────────────┘
        ▼                              ▼                              ▼
  chats_<cat>.json              verified_chats.json             users.json
```

## Why this pipeline

tgstat is good at one thing — telling you *which chats exist by topic*.
It is unreliable at exact member counts, and it does not (and cannot)
expose participant lists.

`t.me` previews are the authoritative source for current membership
counts and whether a username is a group or a broadcast channel.
Broadcast channels are a dead-end here: Telegram protocol does not
disclose their subscribers to anyone, including the channel admin.

Once a real supergroup is confirmed, MTProto's `iter_participants` and
`iter_messages` are the only API surfaces that return participant data,
and they have to be addressed through a user-authenticated client (the
Bot API does not return chat members).

## The three collection modes in detail

### `recent`
Calls `iter_participants(entity, limit=N)` with no search filter.
Telegram returns the `ChannelParticipantsRecent` set, hard-capped at
~100-200 entries for large public groups. Useful as a baseline; never
sufficient on its own.

### `aggressive`
Iterates `iter_participants(entity, search=prefix)` over a prefix set
(`a-z`, `а-я`, `0-9`). Each prefix returns its own ~200 entries. The
union covers a much larger slice of the membership — typically 3 000 –
8 000 unique users from a 100 k group. Throttled with a small delay
between prefixes to stay below Telegram's anti-abuse threshold.

### `messages`
Walks `iter_messages(entity, limit=M)` and collects unique `sender_id`s.
This yields the active speakers — users who posted in the recent M
messages — which is often more interesting than the membership snapshot.

The three sets overlap. Merging happens by `user.id` and the resulting
record carries a `sources` array (`["recent", "search:a", "from_message"]`)
so you can tell where each user came from.

## Rate-limit handling

- A `FloodWaitError` is caught per-prefix and sleeps up to 60 seconds
  before continuing. Saved progress is not lost.
- Prefix iteration has a 0.25 s pause between requests.
- The chat is joined via `JoinChannelRequest` before iteration, since
  member iteration on a public group typically requires membership.

## Anti-abuse posture

This pipeline only **reads** public data through documented Telegram
APIs. It does not message, invite, or add anyone. The output JSON is
designed for analysis (audience research, market sizing, content
strategy), not for outreach. Mass-DMing or mass-inviting the collected
users will get the calling account banned by Telegram's spam filters
very quickly.
