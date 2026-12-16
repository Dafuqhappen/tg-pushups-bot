"""Claude в групповом чате.

Бот отвечает через Claude API, когда его упоминают (@бот) или отвечают на
его сообщение. Цифры про активности Claude берёт только из инструментов,
а инструменты отдают те же тексты, что и команды /top, /stats, /rules —
поэтому ответ Claude не может разойтись с командами.

Инструменты только читают. Записывать кружки, паузы и серии Claude не
может — иначе его можно уговорить «засчитать вчерашний кружок».

Последние сообщения чата живут только в памяти процесса и в базу не
пишутся: переписка друзей не оседает на диске. После рестарта бот просто
забывает прошлый разговор.
"""

import asyncio
import logging
import re
from collections import deque
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import anthropic
from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import ContextTypes

import db
import handlers
from config import (
    ANTHROPIC_API_KEY,
    CHAT_ID,
    CLAUDE_CONTEXT_MESSAGES,
    CLAUDE_DAILY_USD,
    CLAUDE_EFFORT,
    CLAUDE_MODEL,
    CLAUDE_PRICE_IN,
    CLAUDE_PRICE_OUT,
    CLAUDE_USER_DAILY,
    DAILY_GOAL,
    EXCLUDED_USER_IDS,
    PAUSE_BUDGET_DAYS,
    TIMEZONE,
    current_local_day,
)

log = logging.getLogger("pushups-bot")

ENABLED = ANTHROPIC_API_KEY is not None

# Запрос + до трёх раундов инструментов. Обычному вопросу хватает одного.
MAX_ROUNDS = 4
MAX_TOKENS = 4000
HISTORY_MAX_DAYS = 93
TELEGRAM_LIMIT = 4000

# Серверный fallback Anthropic: если модель откажет по фильтрам безопасности,
# тот же запрос повторит модель, рекомендованная для этой категории отказа.
FALLBACK_BETA = "server-side-fallback-2026-07-01"

# Первый абзац — персона, остальное — механика.
SYSTEM_PROMPT = "\n\n".join([
    "Ты бро в чате друзей, которые каждый день отжимаются, подтягиваются, "
    "приседают, стоят планки и шлют кружки их ежедневных достижений. "
    "Отвечай коротко, по-русски, с юмором, без markdown. Цифры про "
    "активности бери только из инструментов, не выдумывай. Можно обсуждать "
    "что угодно.",
    f"Кружок — видеосообщение с упражнением, норма — {DAILY_GOAL} кружка в "
    "день. Серии, медали, заморозки и паузы считает бот по правилам "
    "(инструмент rules).",
    "Тебе приходят последние сообщения чата и вопрос, обращённый к тебе. "
    "Отвечай на вопрос; переписку используй как контекст. Если инструмент "
    "не дал нужных цифр — так и скажи, не додумывай.",
    "Пиши обычным текстом: Telegram не показывает разметку. Обычно хватает "
    "1–4 предложений; длиннее — когда просят.",
])

TOOLS = [
    {
        "name": "top",
        "description": (
            "Таблица участников: текущая серия дней с нормой, медали, рекорд "
            "серии, всего кружков. Здесь же точные имена участников для "
            "других инструментов."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "stats",
        "description": (
            "Подробная статистика одного участника: сегодня, серия и рекорд, "
            "медали, активность, итоги сезона, кружки за всё время, "
            "заморозки, месячный пропуск, пауза и остаток бюджета пауз."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Имя или @ник участника, как в таблице top.",
                }
            },
            "required": ["name"],
        },
    },
    {
        "name": "history",
        "description": (
            "Сколько кружков участник присылал по дням за период, "
            f"не длиннее {HISTORY_MAX_DAYS} дней. Даты — ГГГГ-ММ-ДД, включительно."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Имя или @ник участника."},
                "date_from": {"type": "string", "description": "Начало, ГГГГ-ММ-ДД."},
                "date_to": {"type": "string", "description": "Конец, ГГГГ-ММ-ДД."},
            },
            "required": ["name", "date_from", "date_to"],
        },
    },
    {
        "name": "day",
        "description": "Кто сколько кружков прислал за один день. Дата — ГГГГ-ММ-ДД.",
        "input_schema": {
            "type": "object",
            "properties": {"date": {"type": "string", "description": "ГГГГ-ММ-ДД."}},
            "required": ["date"],
        },
    },
    {
        "name": "rules",
        "description": (
            "Правила чата: норма, границы дня, серия, месячный пропуск, "
            "заморозки, медали, активность, пауза, часовые пояса, команды."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
]


class ToolError(Exception):
    """Ошибка, которую стоит показать модели как результат инструмента."""


# --- чат -----------------------------------------------------------------------


class ChatBuffer:
    """Последние сообщения чата — контекст для Claude. Только в памяти."""

    def __init__(self, size: int) -> None:
        self._items: deque[tuple[str, str]] = deque(maxlen=size)

    def add(self, name: str, text: str) -> None:
        self._items.append((name, text))

    def render(self) -> str:
        return "\n".join(f"{name}: {text}" for name, text in self._items)


BUFFER = ChatBuffer(CLAUDE_CONTEXT_MESSAGES)


def display_name(user) -> str:
    return user.first_name or (f"@{user.username}" if user.username else f"id{user.id}")


def is_addressed(text: str, reply_to_user_id: int | None, bot_username: str, bot_id: int) -> bool:
    """Обращаются ли к боту: упоминание @бот или ответ на его сообщение."""
    if reply_to_user_id == bot_id:
        return True
    return f"@{bot_username}".casefold() in text.casefold()


def strip_mention(text: str, bot_username: str) -> str:
    return re.sub(rf"@{re.escape(bot_username)}\b", "", text, flags=re.IGNORECASE).strip()


# --- инструменты -------------------------------------------------------------------


def _norm(s: str) -> str:
    return s.strip().lstrip("@").casefold().replace("ё", "е")


def _people() -> list[tuple[int, str, str | None]]:
    out = []
    for u in db.all_users():
        if u["user_id"] in EXCLUDED_USER_IDS:
            continue
        name = u["first_name"] or (f"@{u['username']}" if u["username"] else f"id{u['user_id']}")
        out.append((u["user_id"], name, u["username"]))
    return out


def find_user(query: str) -> tuple[int, str]:
    """Найти участника по имени или нику. Терпит падежи: «Сони» → «Соня»."""
    q = _norm(query)
    people = _people()
    if not q:
        raise ToolError("пустое имя")

    exact = [
        (uid, name)
        for uid, name, username in people
        if _norm(name) == q or (username and _norm(username) == q)
    ]
    if len(exact) == 1:
        return exact[0]

    # Падеж меняет окончание: сравниваем по основе без последней буквы.
    def stem(s: str) -> str:
        return s[:-1] if len(s) > 3 else s

    # Плюс начало имени («Мар» → Марк и Марта): так неоднозначность
    # всплывёт ошибкой, а не тихо выберет первого попавшегося.
    fuzzy = [
        (uid, name)
        for uid, name, _ in people
        if q.startswith(stem(_norm(name))) or (len(q) >= 3 and _norm(name).startswith(q))
    ]
    if len(fuzzy) == 1:
        return fuzzy[0]

    names = ", ".join(name for _, name, _ in people)
    if len(fuzzy) > 1 or len(exact) > 1:
        both = ", ".join(name for _, name in (exact or fuzzy))
        raise ToolError(f"под «{query}» подходят несколько: {both}. Уточни имя.")
    raise ToolError(f"участника «{query}» нет. Есть: {names}")


def _parse_date(raw: str) -> date:
    try:
        return date.fromisoformat(str(raw).strip())
    except ValueError:
        raise ToolError(f"не понял дату «{raw}», нужен формат ГГГГ-ММ-ДД") from None


def _tool_stats(name: str) -> str:
    uid, display = find_user(name)
    today = current_local_day()
    left = PAUSE_BUDGET_DAYS - handlers.pause_days_used(uid, today.year)
    return (
        handlers.build_stats_text(uid, display)
        + f"\n🤕 бюджет пауз на {today.year}: осталось {left} из {PAUSE_BUDGET_DAYS} дн."
    )


def _tool_history(name: str, date_from: str, date_to: str) -> str:
    uid, display = find_user(name)
    start, end = _parse_date(date_from), _parse_date(date_to)
    if end < start:
        start, end = end, start
    if (end - start).days + 1 > HISTORY_MAX_DAYS:
        raise ToolError(f"период длиннее {HISTORY_MAX_DAYS} дней, разбей на части")
    counts = db.counts_between(uid, start, end)
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    total = sum(counts.values())
    passed = sum(1 for d in days if counts.get(d, 0) >= DAILY_GOAL)
    lines = [
        f"{display}, {start:%d.%m.%Y}–{end:%d.%m.%Y}: всего {total} кружков, "
        f"дней с нормой {passed} из {len(days)}"
    ]
    lines += [f"{d:%d.%m}: {counts.get(d, 0)}" for d in days]
    return "\n".join(lines)


def _tool_day(day_raw: str) -> str:
    day = _parse_date(day_raw)
    rows = [r for r in db.counts_for_day(day) if r["user_id"] not in EXCLUDED_USER_IDS]
    lines = [f"{day:%d.%m.%Y}, норма {DAILY_GOAL}:"]
    for r in rows:
        name = r["first_name"] or (f"@{r['username']}" if r["username"] else f"id{r['user_id']}")
        lines.append(f"{name}: {r['count']}")
    return "\n".join(lines)


def run_tool(name: str, args: dict) -> str:
    """Выполнить инструмент. ToolError — ошибка, понятная модели."""
    if name == "top":
        return handlers.build_top_text()
    if name == "stats":
        return _tool_stats(args.get("name", ""))
    if name == "history":
        return _tool_history(args.get("name", ""), args.get("date_from", ""), args.get("date_to", ""))
    if name == "day":
        return _tool_day(args.get("date", ""))
    if name == "rules":
        return handlers.build_rules_text()
    raise ToolError(f"нет инструмента {name}")


# --- запрос к Claude -----------------------------------------------------------------


@dataclass
class Reply:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def cost_usd(self) -> float:
        return (self.input_tokens * CLAUDE_PRICE_IN + self.output_tokens * CLAUDE_PRICE_OUT) / 1e6


def _add_usage(reply: Reply, usage) -> None:
    # Кэш мы не включаем, но если поля придут — считаем их по полной цене
    # входа: планка в долларах лучше завысится, чем занизится.
    reply.input_tokens += (
        (usage.input_tokens or 0)
        + (getattr(usage, "cache_creation_input_tokens", 0) or 0)
        + (getattr(usage, "cache_read_input_tokens", 0) or 0)
    )
    reply.output_tokens += usage.output_tokens or 0


def build_user_message(question: str, asker: str, transcript: str, today: date, replied: str | None) -> str:
    parts = [
        f"Сегодня {today:%d.%m.%Y} ({today:%Y-%m-%d}).",
        "",
        "Последние сообщения чата:",
        transcript or "(пусто)",
        "",
    ]
    if replied:
        parts.append(f"{asker} отвечает на сообщение — {replied}")
    parts.append(f"Вопрос от {asker}: {question or '(позвали без вопроса)'}")
    return "\n".join(parts)


async def answer(client, user_message: str) -> Reply:
    """Цикл запрос → инструменты → ответ. Возвращает текст и расход токенов."""
    reply = Reply(text="")
    messages: list = [{"role": "user", "content": user_message}]
    for _ in range(MAX_ROUNDS):
        response = await client.beta.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=MAX_TOKENS,
            system=SYSTEM_PROMPT,
            tools=TOOLS,
            messages=messages,
            output_config={"effort": CLAUDE_EFFORT},
            betas=[FALLBACK_BETA],
            fallbacks="default",
        )
        _add_usage(reply, response.usage)

        if response.stop_reason == "refusal":
            reply.text = "Тут я пас 🙅"
            return reply

        if response.stop_reason != "tool_use":
            reply.text = "".join(b.text for b in response.content if b.type == "text").strip()
            if not reply.text:
                reply.text = "Хм, слов нет 🤷"
            return reply

        # История только дописывается: ответ модели целиком, затем результаты.
        messages.append({"role": "assistant", "content": response.content})
        results = []
        for block in response.content:
            if block.type != "tool_use":
                continue
            try:
                content = await asyncio.to_thread(run_tool, block.name, block.input or {})
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": content})
            except ToolError as e:
                results.append(
                    {"type": "tool_result", "tool_use_id": block.id, "content": str(e), "is_error": True}
                )
        messages.append({"role": "user", "content": results})

    reply.text = "Запутался в цифрах, спроси попроще 😅"
    return reply


_client: anthropic.AsyncAnthropic | None = None


def _get_client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic(api_key=ANTHROPIC_API_KEY, timeout=90.0, max_retries=2)
    return _client


# --- хендлер ---------------------------------------------------------------------------


def limit_message(day: date, user_id: int) -> str | None:
    """Текст отказа, если лимит исчерпан, иначе None."""
    if db.claude_spent(day) >= CLAUDE_DAILY_USD:
        return "На сегодня мой бюджет кончился 💸 Продолжим завтра."
    if db.claude_requests(day, user_id) >= CLAUDE_USER_DAILY:
        return f"Ты сегодня уже задал {CLAUDE_USER_DAILY} вопросов, дай другим 😄 Продолжим завтра."
    return None


async def _keep_typing(bot, chat_id: int, stop: asyncio.Event) -> None:
    # Статус «печатает…» живёт ~5 секунд — обновляем, пока Claude думает.
    while not stop.is_set():
        try:
            await bot.send_chat_action(chat_id, ChatAction.TYPING)
        except Exception:
            pass
        try:
            await asyncio.wait_for(stop.wait(), 4.5)
        except asyncio.TimeoutError:
            pass


async def on_chat_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    if msg is None or msg.chat_id != CHAT_ID or msg.from_user is None:
        return
    text = msg.text or msg.caption
    if not text:
        return

    user = msg.from_user
    name = display_name(user)
    bot = context.bot
    reply_to = msg.reply_to_message
    reply_to_id = reply_to.from_user.id if reply_to and reply_to.from_user else None

    transcript = BUFFER.render()
    BUFFER.add(name, text)

    if user.is_bot or not is_addressed(text, reply_to_id, bot.username, bot.id):
        return
    if not ENABLED:
        return

    day = datetime.now(TIMEZONE).date()
    refusal = limit_message(day, user.id)
    if refusal:
        await msg.reply_text(refusal)
        return

    replied = None
    if reply_to and (reply_to.text or reply_to.caption):
        who = "бот" if reply_to_id == bot.id else display_name(reply_to.from_user)
        replied = f"{who}: {reply_to.text or reply_to.caption}"

    user_message = build_user_message(
        strip_mention(text, bot.username), name, transcript, current_local_day(), replied
    )

    stop = asyncio.Event()
    typing = asyncio.create_task(_keep_typing(bot, msg.chat_id, stop))
    reply = Reply(text="")
    try:
        reply = await answer(_get_client(), user_message)
    except anthropic.APIError as e:
        log.warning("claude request failed: %r", e)
        reply.text = "Что-то я завис 🥴 Попробуй чуть позже."
    finally:
        stop.set()
        await typing

    db.record_claude_usage(day, user.id, reply.input_tokens, reply.output_tokens, reply.cost_usd)
    log.info(
        "claude answer: in=%d out=%d cost=$%.4f",
        reply.input_tokens,
        reply.output_tokens,
        reply.cost_usd,
    )
    await msg.reply_text(reply.text[:TELEGRAM_LIMIT])
    BUFFER.add("бот", reply.text)
