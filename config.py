import logging
import os
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

log = logging.getLogger("pushups-bot")

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHAT_ID = int(os.environ["CHAT_ID"])
TIMEZONE = ZoneInfo(os.getenv("TIMEZONE", "Europe/Moscow"))
DAILY_GOAL = int(os.getenv("DAILY_GOAL", "4"))
DB_PATH = os.getenv("DB_PATH", "data/pushups.db")

# Граница «логического дня» в ЛИЧНОМ поясе участника. Кружок, посланный
# после DAY_CUTOFF_HOUR, относится к сегодня; до — к предыдущему дню.
#
# Cutoff = 5 покрывает оба реальных сценария чата:
#   - добивка нормы ночью (00–05) засчитывается за «вчера»;
#   - ранняя тренировка (05–09) засчитывается за «сегодня».
# История значения: 9 (ломало утренних) → 3 (ломало ночных) → 6 → 5.
# Переход 6→5 безопасен: в окне 05:00–08:00 не слал никто.
DAY_CUTOFF_HOUR = int(os.getenv("DAY_CUTOFF_HOUR", "5"))

# Час, в который бот публикует ежедневную сводку за предыдущий логический
# день. Отделён от DAY_CUTOFF_HOUR, чтобы пост приходил в удобное время
# (09:00 МСК), а граница дня могла быть раньше.
SUMMARY_HOUR = int(os.getenv("SUMMARY_HOUR", "9"))

TG_API_ID = os.getenv("TG_API_ID")
TG_API_HASH = os.getenv("TG_API_HASH")
TG_PHONE = os.getenv("TG_PHONE")
BACKFILL_SINCE = os.getenv("BACKFILL_SINCE", "2026-04-01")

# Опциональный прокси для исходящих запросов к api.telegram.org.
# Нужен когда VPS в РФ и провайдер режет TLS до Telegram. Примеры значений:
#   http://user:pass@host:port
#   https://user:pass@host:port
#   socks5://user:pass@host:port   (требует: pip install "httpx[socks]")
# Если переменная не задана — прокси не используется.
TG_PROXY_URL = os.getenv("TG_PROXY_URL") or None


def _parse_user_id_set(raw: str) -> frozenset[int]:
    """Parse comma-separated user_id list from env. Ignores blanks and bad ints."""
    out: set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.add(int(part))
        except ValueError:
            pass
    return frozenset(out)


# Юзеры, которых бот игнорит в публичных подсчётах: не появляются в утренней
# сводке, в /top, и их стрики не обновляются (так что не «провисают»).
# Кружки в БД продолжают писаться, личный /stats показывает их данные как есть.
# Формат: "123,456,789".
EXCLUDED_USER_IDS: frozenset[int] = _parse_user_id_set(os.getenv("EXCLUDED_USER_IDS", ""))

# Дата старта текущего «сезона» — с неё начинается отсчёт стрика под новыми
# правилами (1 пропуск/месяц прощается, 2-й обнуляет). Кружки в БД до этой
# даты остаются, но в стрик не влияют. best_streak (all-time рекорд) при
# пересчёте сохраняется как пол.
SEASON_START = date.fromisoformat(os.getenv("SEASON_START", "2026-06-01"))

# Каждые FREEZE_EVERY дней подряд участник зарабатывает один день заморозки.
# Заморозка тратится на пропуск автоматически — после того, как исчерпана
# бесплатная месячная амнистия. Смысл: право на отдых достаётся тем, кто
# набрал длинную серию, и его нельзя получить, не сделав работу.
FREEZE_EVERY = int(os.getenv("FREEZE_EVERY", "30"))

# Вехи, за которые выдаются постоянные медали. Считаются от best_streak,
# поэтому остаются с человеком навсегда — отдых их не отнимает.
MILESTONES: tuple[int, ...] = tuple(
    int(x) for x in os.getenv("MILESTONES", "30,50,100,150,200,365").split(",") if x.strip()
)

# Разовый подарок сезона. В указанный день стрик каждого участника
# поднимается до его личного рекорда, день засчитывается выполненным, а
# месячная амнистия обновляется — иначе у тех, кто её уже потратил,
# подарок сгорел бы на первом же пропуске.
# Это часть правил, а не правка в БД: состояние пересобирается реплеем,
# поэтому разовый UPDATE затёрло бы следующим же пересчётом.
# Пустое значение — подарка нет.
_gift = os.getenv("STREAK_GIFT_DATE", "").strip()
STREAK_GIFT_DATE: date | None = date.fromisoformat(_gift) if _gift else None

# Разовая выдача заморозок всем участникам (день рождения чата и т.п.).
# Начисляются в указанный день ДО обработки пропуска этого дня, поэтому
# могут спасти серию прямо в дату подарка. В отличие от STREAK_GIFT_DATE
# прибавляют фиксированную величину и не читают накопленное состояние,
# так что обратной связи и самораздувания здесь быть не может.
_fgift = os.getenv("FREEZE_GIFT_DATE", "").strip()
FREEZE_GIFT_DATE: date | None = date.fromisoformat(_fgift) if _fgift else None
FREEZE_GIFT_AMOUNT = int(os.getenv("FREEZE_GIFT_AMOUNT", "0"))

# Пауза серии на время болезни или травмы. Дни внутри паузы не оцениваются,
# поэтому серия не растёт и не рвётся. Ограничителей два: годовой бюджет и
# запрет уходить в паузу глубоко задним числом — иначе это превращается в
# кнопку «отменить» уже потерянную серию.
PAUSE_BUDGET_DAYS = int(os.getenv("PAUSE_BUDGET_DAYS", "30"))
PAUSE_BACKDATE_DAYS = int(os.getenv("PAUSE_BACKDATE_DAYS", "3"))


def to_local_day(dt: datetime, tz: ZoneInfo | None = None) -> date:
    """Сопоставить момент времени логическому дню по правилу cutoff.

    `tz` — пояс, в котором считается день. По умолчанию общий TIMEZONE;
    для кружка надо передавать пояс его автора.
    """
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (dt.astimezone(tz or TIMEZONE) - timedelta(hours=DAY_CUTOFF_HOUR)).date()


def current_local_day(tz: ZoneInfo | None = None) -> date:
    return to_local_day(datetime.now(timezone.utc), tz)


# --- Claude в чате -----------------------------------------------------------
# Бот отвечает через Claude API, когда его упоминают или отвечают на его
# сообщение. Без ключа функция выключена целиком — CI и локальный запуск
# работают как раньше.
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY") or None
CLAUDE_MODEL = os.getenv("AI_MODEL", "claude-sonnet-5-5")
CLAUDE_EFFORT = os.getenv("AI_EFFORT", "medium")
# Цены модели, $ за миллион токенов. При смене модели — поменять и их,
# иначе дневная планка в долларах будет считаться по чужому прайсу.
CLAUDE_PRICE_IN = float(os.getenv("AI_PRICE_IN", "2"))
CLAUDE_PRICE_OUT = float(os.getenv("AI_PRICE_OUT", "10"))
# Две защиты от разных рисков: лимит на человека — от одного шутника,
# планка в долларах — от всей компании сразу. Сутки — по TIMEZONE.
CLAUDE_DAILY_USD = float(os.getenv("AI_DAILY_USD", "3"))
CLAUDE_USER_DAILY = int(os.getenv("AI_USER_DAILY", "15"))
# Сколько последних сообщений чата видит Claude. Хранятся только в памяти.
CLAUDE_CONTEXT_MESSAGES = int(os.getenv("AI_CONTEXT_MESSAGES", "30"))
