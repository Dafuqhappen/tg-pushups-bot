import logging
from datetime import time

from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    filters,
)
from telegram.request import HTTPXRequest

import claude_chat
import db
from config import BOT_TOKEN, CHAT_ID, SUMMARY_HOUR, TG_PROXY_URL, TIMEZONE
from handlers import cmd_pause, cmd_rules, cmd_stats, cmd_timezone, cmd_top, on_video_note
from scheduler import post_daily_summary, post_motivational_quote

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("pushups-bot")


async def _daily_job(context):
    await post_daily_summary(context.bot)


async def _motivational_job(context):
    await post_motivational_quote(context.bot)


def main() -> None:
    db.init_db()

    # VPS sometimes fails to open fresh outbound TCP to api.telegram.org for
    # several seconds at a time. Default PTB connect_timeout is 5s, which is
    # too tight. Bump all timeouts; scheduler.py also retries on TimedOut.
    # При выставленном TG_PROXY_URL весь трафик идёт через прокси (нужно для
    # RU-VPS, где провайдер блокирует TLS до Telegram).
    common_kwargs: dict = dict(
        connect_timeout=20.0,
        read_timeout=20.0,
        write_timeout=20.0,
        pool_timeout=20.0,
    )
    if TG_PROXY_URL:
        common_kwargs["proxy"] = TG_PROXY_URL
        log.info("using proxy for outbound Telegram traffic")

    request = HTTPXRequest(**common_kwargs)
    # Long-poll request needs a longer read_timeout than the poll timeout
    # itself (Telegram holds the connection ~10s, httpx must wait longer).
    get_updates_kwargs = {**common_kwargs, "read_timeout": 35.0}
    get_updates_request = HTTPXRequest(**get_updates_kwargs)

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .request(request)
        .get_updates_request(get_updates_request)
        .build()
    )

    app.add_handler(MessageHandler(filters.VIDEO_NOTE, on_video_note))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("top", cmd_top))
    app.add_handler(CommandHandler("rules", cmd_rules))
    app.add_handler(CommandHandler("timezone", cmd_timezone))
    app.add_handler(CommandHandler("pause", cmd_pause))
    # Отдельная группа: этот хендлер видит каждое текстовое сообщение
    # (копит контекст для Claude) и не конкурирует с командами и кружками.
    # block=False — ответ Claude идёт десятки секунд и не должен держать
    # очередь апдейтов.
    app.add_handler(
        MessageHandler(
            filters.Chat(CHAT_ID) & (filters.TEXT | filters.CAPTION) & ~filters.COMMAND,
            claude_chat.on_chat_text,
            block=False,
        ),
        group=1,
    )
    log.info("claude in chat: %s", "on" if claude_chat.ENABLED else "off (no ANTHROPIC_API_KEY)")

    app.job_queue.run_daily(
        _daily_job,
        time=time(hour=SUMMARY_HOUR, minute=0, tzinfo=TIMEZONE),
        name="daily_summary",
    )

    app.job_queue.run_daily(
        _motivational_job,
        time=time(hour=15, minute=0, tzinfo=TIMEZONE),
        name="motivational_quote_15",
    )
    app.job_queue.run_daily(
        _motivational_job,
        time=time(hour=21, minute=0, tzinfo=TIMEZONE),
        name="motivational_quote_21",
    )

    log.info("bot started")
    app.run_polling(allowed_updates=["message"])


if __name__ == "__main__":
    main()
