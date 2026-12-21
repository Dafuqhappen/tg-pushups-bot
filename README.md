# TG push-ups bot

**English** · [Русский](README.ru.md)

[![CI](https://github.com/Dafuqhappen/tg-pushups-bot/actions/workflows/ci.yml/badge.svg)](https://github.com/Dafuqhappen/tg-pushups-bot/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![python-telegram-bot](https://img.shields.io/badge/python--telegram--bot-22.x-26A5E4)
![SQLite](https://img.shields.io/badge/storage-SQLite-003B57)
![License](https://img.shields.io/badge/license-MIT-green)

A Telegram bot for a chat with a daily fitness challenge. Members post video
notes (round videos) with their sets: pull-ups, push-ups, squats, planks. The
bot counts them, tracks streaks, posts a summary of the previous day every
morning, and sends motivational quotes during the day.

Running in production since April 2026 in a chat of about 15 people.

Sample morning summary (the bot talks to the chat in Russian):

```
📅 итоги 15.09.2026

✅ норму взяли: Алиса, Борис
🫵 100% — real push ups bro.

стрики:
• Алиса — 104 🔥 🏅30·50·100 (рекорд 104, всего 412)
• Борис — 46 🔥 🏅30 (рекорд 55, всего 287)

не дотянули:
• Галина — 3/4   🔥 75% — один кружок до нормы, надо добить.

• Дмитрий — 1/4   🌱 25% нормы — уже что-то. Завтра соберись.

⚡ ходят стабильно (хотя бы один кружок в день):
• Галина — 25 дней подряд
• Дмитрий — 7 дней подряд

🧊 Виктор — стрик сохранён, списан день отдыха (осталось дней отдыха: 2)

🏅 веха взята: Алиса — 100 дней подряд!

правила — /rules · своя статистика — /stats
```

## Features

- **Automatic counting.** Listens for `video_note` messages in the configured
  chat and writes each one to SQLite. Forwarded video notes count too.
- **Logical day instead of calendar day.** A day runs from `DAY_CUTOFF_HOUR` to
  the same hour the next day. Otherwise a goal finished at 1 a.m. would land in
  "tomorrow" and break the streak. See [Logical day](#logical-day).
- **Streaks with amnesty and freezes.** One miss per month is forgiven for
  free. After that, rest days earned by a long streak are spent. See
  [Streak rules](#streak-rules).
- **Milestone medals.** 30 / 50 / 100 / 200 / 365 days in a row give a
  permanent badge. It is computed from the best streak, so resting does not
  take it away. This is a direct answer to burnout: someone with a long streak
  can rest without losing recognition.
- **Separate activity counter.** Days in a row with at least one video note,
  regardless of the daily goal. It exists so that the effort of people who
  show up every day but fall short of the goal is not displayed as zero.
- **Three posts a day:** the summary at `SUMMARY_HOUR` (09:00) plus quotes at
  15:00 and 21:00. Quotes do not repeat until the whole pool of 200 has been
  used. Used quotes are stored in the DB, so the cycle survives restarts.
- **Quiet mode.** A member can ask not to be shown in public stats.
  `EXCLUDED_USER_IDS` removes them from the summary and `/top`. Their video
  notes are still recorded and their personal `/stats` still works.
- **Network resilience.** Scheduled sends are retried with exponential backoff
  (up to 30 attempts, 60 s cap between them). See
  [Resilience on an unfriendly network](#resilience-on-an-unfriendly-network).
- **Claude in the chat.** Mention the bot or reply to one of its messages and
  Claude (Sonnet 5.5) answers. You can talk about anything. Numbers about
  video notes come from the same functions as `/top` and `/stats`, so Claude
  cannot disagree with the commands. The tools are read-only. Context is the
  latest chat messages, kept in memory only. There are per-person limits and a
  daily dollar cap for the whole chat. Usage is written to the `claude_usage`
  table. Without `ANTHROPIC_API_KEY` the feature is off.

## Stack

| | |
|---|---|
| Language | Python 3.11+ (3.14 in production) |
| Telegram | `python-telegram-bot[job-queue]` 22.x, long polling + APScheduler |
| Storage | SQLite via the standard library `sqlite3` |
| History import | `Telethon`, a one-off backfill under a user account |
| Deploy | systemd user unit on a VPS, no root |

There are no external services, brokers or ORMs. The bot runs as one process
with one DB file.

## Quick start

```bash
git clone https://github.com/Dafuqhappen/tg-pushups-bot.git
cd tg-pushups-bot
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env      # fill in BOT_TOKEN and CHAT_ID
.venv/bin/python bot.py
```

What you need on the Telegram side:

1. Create a bot with [@BotFather](https://t.me/BotFather) and get the token.
2. Turn off privacy mode: `/setprivacy` → `Disable`. Without this the bot
   cannot see regular messages in a group.
3. Add the bot to the chat, write something there, and take `chat.id` from
   `https://api.telegram.org/bot<TOKEN>/getUpdates`. For supergroups it looks
   like `-100…`.

## Configuration

Everything is set through `.env` (see `.env.example`).

| Key | Default | Description |
|------|--------|----------|
| `BOT_TOKEN` | none, **required** | Token from @BotFather |
| `CHAT_ID` | none, **required** | Chat ID, like `-100…` |
| `TIMEZONE` | `Europe/Moscow` | Time zone for schedules and day boundaries |
| `DAILY_GOAL` | `4` | How many video notes make the daily goal |
| `DAY_CUTOFF_HOUR` | `5` | Hour at which the logical day ends |
| `SUMMARY_HOUR` | `9` | Hour the summary is posted |
| `SEASON_START` | `2026-06-01` | Date from which streaks are counted |
| `FREEZE_EVERY` | `30` | Days in a row needed to earn one rest day |
| `MILESTONES` | `30,50,100,150,200,365` | Milestones that award medals |
| `STREAK_GIFT_DATE` | empty | Date of the one-time gift: streaks are raised to the best streak |
| `FREEZE_GIFT_DATE` / `FREEZE_GIFT_AMOUNT` | empty | One-time grant of freezes to all members on the given day |
| `EXCLUDED_USER_IDS` | empty | Comma-separated IDs for quiet mode |
| `DB_PATH` | `data/pushups.db` | Path to the SQLite file |
| `TG_PROXY_URL` | empty | Proxy to Telegram, if the provider blocks it |
| `TG_API_ID` / `TG_API_HASH` / `TG_PHONE` | empty | Needed only for the backfill |
| `BACKFILL_SINCE` | `2026-04-01` | Date from which to pull history |
| `ANTHROPIC_API_KEY` | empty | Claude API key. Without it the bot does not answer mentions |
| `AI_MODEL` / `AI_EFFORT` | `claude-sonnet-5-5` / `medium` | Model and reasoning effort |
| `AI_PRICE_IN` / `AI_PRICE_OUT` | `2` / `10` | Model prices, $ per million tokens. The cap is computed from them |
| `AI_DAILY_USD` | `3` | Daily Claude spending cap for the whole chat |
| `AI_USER_DAILY` | `15` | Claude questions per person per day |
| `AI_CONTEXT_MESSAGES` | `30` | How many recent chat messages Claude sees |

There are no secrets in the repository: `.env`, `*.session` and `*.db` are in
`.gitignore` and have never been in the commit history.

## Chat commands

| Command | What it does |
|---|---|
| `/stats` | Personal stats: today, streak and best streak, medals, activity, season counters, how many rest days are available |
| `/top` | Table of members by streak, with medals |
| `/rules` | The current rules. The text is built from the same constants the bot runs on, so it cannot disagree with the behavior |
| `/pause` | Pause the streak during illness. `/pause 14 reason` to go on pause, `/pause` for the remaining budget, `/pause stop` to return early. A start date (`04.11.2026`) can go in any position |
| `/timezone` | Show or change your time zone. Takes a city (`Нячанг`) or an IANA name. An optional second argument is the date, in the format `12.10.2026`, from which the zone applies |

## How it works

### Logical day

The naive approach, counting video notes by calendar date, breaks on real
people. One person finishes the goal at 00:30, another trains at 07:00 before
work. Both consider that "today's" workout, and `date()` does not.

So the day is shifted: everything sent before `DAY_CUTOFF_HOUR` belongs to the
previous day.

```python
def to_local_day(dt: datetime) -> date:
    return (dt.astimezone(TIMEZONE) - timedelta(hours=DAY_CUTOFF_HOUR)).date()
```

The value was tuned by complaints from the chat. We started with `9` (it broke
things for people who train in the morning before work), tried `3` (it broke
things for people who finish the goal at night), and settled on `6`, which
covers both cases.

`SUMMARY_HOUR` is deliberately separate from `DAY_CUTOFF_HOUR`: the day closes
early, and the summary comes out at 09:00, when someone will actually read it.

### Personal time zones

The day boundary is computed **in the time zone of the video note's author**.
Without this, the same moment means different things to different members. For
someone in Moscow, 02:00 is deep night of yesterday. For someone in Vietnam,
it is 06:00 in the morning of today. Any single cutoff cheats one side.

Telegram does not provide a time zone: the `User` object simply has no such
field, and `language_code` is useless (`ru` is the same for Moscow and
Vladivostok). So members set their zone themselves with `/timezone`.

The bot stores not one value per person but **periods**: "from this date, this
zone". People move, and a video note from July must be counted in the zone the
person was in then. Without this, changing the zone rewrites the past. A check
on real data showed that moving someone to another zone retroactively would
have dropped a hundred-day streak to seven, because that person used to stop
at 4/4 following the bot's readings under the old rule.

`/timezone` immediately recalculates the member's already saved video notes.
`local_date` is set once, at write time, so otherwise a zone change would only
affect the future.

### Streak rules

Counted from `SEASON_START`. Each member's season starts on their **first day
with the goal met**. Idle time before that is ignored. Otherwise someone who
joined the challenge on the 10th would start with the amnesty already spent.

A completed day grows the streak. A miss spends resources in order:

1. **Free monthly miss.** One per calendar month.
2. **Accumulated freeze day.** One for every `FREEZE_EVERY` days in a row. They
   accumulate and do not expire.
3. If nothing is left, the streak resets to zero.

While there is no streak, misses spend nothing: there is nothing to protect.
Without this rule, idle time at the start of a month burned the amnesty before
the person came back to training, and it did not work where it was needed.

`best_streak` and `best_activity_streak` are all-time records and only grow.
Medals are derived from the best streak, so they stay forever.

A separate **activity streak** is counted too: days in a row with at least one
video note. It lives its own life and does not depend on the goal.

### One-time season gift

`STREAK_GIFT_DATE` sets the day on which every member's streak is raised to
their personal best, the day is counted as completed, and the monthly miss is
refreshed. After that everything works as usual: the number has to be extended.

Refreshing the amnesty is not cosmetic. By the time of the gift, most members
have already spent their monthly miss. Without the reset, the gifted streak
would burn at the first miss, so the gift would work exactly backwards.

No milestone is announced on that day on purpose: the number was received, not
earned.

The gift is implemented as a rule, not a one-off `UPDATE`. State is rebuilt by
replay, so an edit made directly in the table would be overwritten by the next
recount.

### Replay instead of increment

State is not accumulated one day at a time. It is **rebuilt from `video_notes`
every time** by the pure function `streak_rules.replay`. The `streaks` table is
a cache for fast reads. The source of truth is always `video_notes`.

This was done after the incremental version diverged from itself twice. The
live daily job and the offline recount contained the same logic twice, and a
fix in one place did not reach the other. Now it is physically the same code.
A side benefit: if the bot misses a day or a week, the next run restores the
state on its own.

The cost is about 1700 in-memory operations per run with 16 members and a
hundred-day season, which is a few milliseconds.

The rules and personal zones are covered by dependency-free tests (plain
`assert`s). CI runs them and `ruff` on every push:

```bash
.venv/bin/python -m tests.test_streak_rules
.venv/bin/python -m tests.test_timezones
```

### Resilience on an unfriendly network

The bot originally lived on a VPS in Russia, where the provider cut TLS to
`api.telegram.org` in windows of 10 to 40 minutes. The diagnosis was not
obvious. An already established long-poll connection kept working, so the bot
**received** video notes and looked alive. But scheduled `send_message` calls,
which need a fresh TCP connection, silently died on timeout, and summaries
were lost.

What remains in the code:

- `_send_with_retry`: exponential backoff capped at 60 s, up to 30 attempts
  (about 36 minutes of patience). It retries only on `TimedOut` /
  `NetworkError`.
- Increased `HTTPXRequest` timeouts. Long polling gets a separate instance with
  a `read_timeout` larger than the polling interval.
- Optional `TG_PROXY_URL`.
- `scripts/send_missed_summary.py`: resend a summary if the scheduled one still
  did not go out.

What really solved the problem was moving to a VPS outside Russia. The
mechanisms above stay as insurance. Raising `connect_timeout` made no sense:
during a block, SYN packets are dropped, and waiting longer only makes each
failure slower.

### History import

The Bot API does not return messages sent before the bot was added to the chat.
`scripts/backfill.py` pulls them in through Telethon under a user account.

```bash
.venv/bin/python -m scripts.backfill         # asks for a Telegram login code on first run
.venv/bin/python -m scripts.recount_streaks  # recount streaks with the imported data
```

> **Gotcha.** Telethon under a user account returns `first_name` from the
> caller's point of view, which means **names from your address book**, not the
> names people set for themselves. So `scripts/backfill.py` calls
> `db.upsert_user(..., update_first_name=False)` and does not overwrite the
> names of members already known.

## Structure

```
bot.py               entry point: handlers + three daily jobs
handlers.py          video_note handling, /stats, /top, /rules, /timezone commands
claude_chat.py       Claude in the chat: tools, limits, reply on mention
scheduler.py         builds the summary + sends with retries
db.py                SQLite: users, video_notes, streaks, used_quotes, time zones
config.py            reads .env, logical day
streak_rules.py      streak rules: pure replay, no DB access
timezones.py         per-member time zones, stored as periods
quotes.py            quote pool + picking without repeats
tests/               tests for streak rules and time zones
scripts/             maintenance scripts, run by hand from the repo root
```

Utility scripts (`.venv/bin/python -m scripts.<name>`, not part of the bot):

```
backfill             one-off history import via Telethon
preview_summary      preview a day's summary without sending anything
recount_streaks      recount streaks from scratch from the DB
migrate_cutoff       recompute local_date after changing DAY_CUTOFF_HOUR
send_missed_summary  send the summary if the scheduled one failed
inspect_streak       diagnostics: users, streaks, recent video notes
june_counts          diagnostics: daily breakdown per member for a month
april_finale         month recap with a ranking and "fun facts"
announce_gift        one-off season gift announcement to the chat
```

## Deploy

The bot runs as a regular user, without root, as a systemd user unit.

```bash
loginctl enable-linger $USER   # so the unit survives logout and reboot
mkdir -p ~/.config/systemd/user
```

`~/.config/systemd/user/pushups-bot.service`:

```ini
[Unit]
Description=TG push-ups bot
After=network-online.target

[Service]
Type=simple
WorkingDirectory=%h/tg-pushups-bot
ExecStart=%h/tg-pushups-bot/.venv/bin/python bot.py
Restart=on-failure
RestartSec=5

NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=%h/tg-pushups-bot
PrivateTmp=true
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
MemoryMax=256M

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now pushups-bot
journalctl --user -u pushups-bot -f
```

Production use is about 35 MB of RAM, so the cheapest VPS is enough.

## License

MIT. See [LICENSE](LICENSE).
