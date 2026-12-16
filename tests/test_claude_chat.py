"""Тесты Claude в чате. Запуск: python -m tests.test_claude_chat

Без сети и без ключа: Claude подменяется фейковым клиентом, база — временная.
Проверяем то, что решает наш код: кому бот отвечает, что видят инструменты,
как считаются деньги и лимиты и как цикл передаёт результаты инструментов.
"""

import asyncio
import os
import tempfile
from datetime import date, datetime, timezone
from types import SimpleNamespace as NS

_tmp = tempfile.mkdtemp()
os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("CHAT_ID", "-100")
os.environ["DB_PATH"] = os.path.join(_tmp, "test.db")
os.environ["EXCLUDED_USER_IDS"] = "3"
os.environ["AI_USER_DAILY"] = "2"
os.environ["AI_DAILY_USD"] = "1"

import claude_chat as cc  # noqa: E402
import db  # noqa: E402

failures = []


def check(name, got, want):
    if got != want:
        failures.append(f"{name}: получили {got!r}, ожидали {want!r}")


def raises(name, fn, needle):
    try:
        fn()
    except cc.ToolError as e:
        if needle not in str(e):
            failures.append(f"{name}: ошибка {e!r} без «{needle}»")
        return
    failures.append(f"{name}: ожидали ToolError")


# --- база ---------------------------------------------------------------------

db.init_db()
db.upsert_user(1, "sonya", "Соня")
db.upsert_user(2, "gosha", "Гоша")
db.upsert_user(3, "zoya", "Зоя")  # тихий режим
db.upsert_user(4, "mark", "Марк")
db.upsert_user(5, "marta", "Марта")

_mid = 0


def note(uid, d, n):
    global _mid
    for _ in range(n):
        _mid += 1
        db.record_video_note(_mid, uid, datetime(d.year, d.month, d.day, 12, tzinfo=timezone.utc), d)


note(1, date(2026, 11, 1), 4)
note(1, date(2026, 11, 2), 2)
note(1, date(2026, 11, 3), 5)
note(3, date(2026, 11, 1), 4)

# --- кому отвечаем --------------------------------------------------------------

check("упоминание", cc.is_addressed("эй @PushupsBroBot кто сильнее?", None, "pushupsbrobot", 99), True)
check("ответ боту", cc.is_addressed("а почему?", 99, "pushupsbrobot", 99), True)
check("ответ другу", cc.is_addressed("а почему?", 1, "pushupsbrobot", 99), False)
check("просто текст", cc.is_addressed("бот красавчик", None, "pushupsbrobot", 99), False)
check("вырезать упоминание", cc.strip_mention("@pushupsbrobot кто сильнее?", "pushupsbrobot"), "кто сильнее?")

buf = cc.ChatBuffer(2)
for i in range(3):
    buf.add("Гоша", f"m{i}")
check("буфер держит последние N", buf.render(), "Гоша: m1\nГоша: m2")

# --- инструменты ----------------------------------------------------------------

check("имя точно", cc.find_user("Соня"), (1, "Соня"))
check("имя в падеже", cc.find_user("Сони"), (1, "Соня"))
check("ё и регистр", cc.find_user("соня"), (1, "Соня"))
check("ник с @", cc.find_user("@gosha"), (2, "Гоша"))
raises("тихий режим не находится", lambda: cc.find_user("Зоя"), "нет")
raises("неизвестный", lambda: cc.find_user("Федя"), "нет")
raises("неоднозначно", lambda: cc.find_user("Мар"), "несколько")

hist = cc.run_tool("history", {"name": "Соня", "date_from": "2026-11-03", "date_to": "2026-11-01"})
check("история: итог и норма", hist.splitlines()[0],
      "Соня, 01.11.2026–03.11.2026: всего 11 кружков, дней с нормой 2 из 3")
check("история: дни подряд", hist.splitlines()[1:], ["01.11: 4", "02.11: 2", "03.11: 5"])
raises("история: длинный период", lambda: cc.run_tool(
    "history", {"name": "Соня", "date_from": "2026-01-01", "date_to": "2026-12-31"}), "длиннее")
raises("кривая дата", lambda: cc.run_tool("day", {"date": "1 ноября"}), "ГГГГ-ММ-ДД")

day = cc.run_tool("day", {"date": "2026-11-01"})
check("день: Соня есть", "Соня: 4" in day, True)
check("день: тихий режим скрыт", "Зоя" in day, False)
check("топ: тихий режим скрыт", "Зоя" in cc.run_tool("top", {}), False)
check("статистика: бюджет пауз", "бюджет пауз" in cc.run_tool("stats", {"name": "Соня"}), True)
raises("нет инструмента", lambda: cc.run_tool("delete_all", {}), "нет инструмента")

# --- цикл запросов ----------------------------------------------------------------


def text_block(t):
    return NS(type="text", text=t)


def tool_block(name, args, id_="t1"):
    return NS(type="tool_use", name=name, input=args, id=id_)


def resp(stop, content, i=100, o=10):
    return NS(stop_reason=stop, content=content, usage=NS(input_tokens=i, output_tokens=o))


class FakeClient:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []
        self.beta = NS(messages=NS(create=self._create))

    async def _create(self, **kw):
        # Копия списка: цикл дописывает messages после вызова.
        self.calls.append({**kw, "messages": list(kw["messages"])})
        return self._responses.pop(0)


fake = FakeClient([
    resp("tool_use", [tool_block("stats", {"name": "Сони"}), tool_block("stats", {"name": "Федя"}, "t2")]),
    resp("end_turn", [text_block("Соня рулит 💪")], i=300, o=40),
])
r = asyncio.run(cc.answer(fake, "кто сильнее?"))
check("ответ — текст модели", r.text, "Соня рулит 💪")
check("токены суммируются", (r.input_tokens, r.output_tokens), (400, 50))
check("цена: $2/$10 за MTok", round(r.cost_usd, 6), round((400 * 2 + 50 * 10) / 1e6, 6))
results = fake.calls[1]["messages"][-1]["content"]
check("результаты инструментов по id", [x["tool_use_id"] for x in results], ["t1", "t2"])
check("статистика уехала в модель", "Соня" in results[0]["content"], True)
check("ошибка помечена is_error", results[1].get("is_error"), True)
check("fallback включён", fake.calls[0]["fallbacks"], "default")
check("effort из настроек", fake.calls[0]["output_config"], {"effort": "medium"})

r = asyncio.run(cc.answer(FakeClient([resp("refusal", [])]), "?"))
check("отказ модели", r.text, "Тут я пас 🙅")

loop = FakeClient([resp("tool_use", [tool_block("top", {})]) for _ in range(cc.MAX_ROUNDS)])
r = asyncio.run(cc.answer(loop, "?"))
check("раунды ограничены", (len(loop.calls), r.text.startswith("Запутался")), (cc.MAX_ROUNDS, True))

# --- лимиты -------------------------------------------------------------------------

D = date(2026, 12, 16)
check("лимит: свободно", cc.limit_message(D, 1), None)
db.record_claude_usage(D, 1, 100, 10, 0.01)
db.record_claude_usage(D, 1, 100, 10, 0.01)
check("лимит на человека", "вопросов" in (cc.limit_message(D, 1) or ""), True)
check("другому можно", cc.limit_message(D, 2), None)
db.record_claude_usage(D, 2, 100, 10, 1.0)
check("дневной бюджет на всех", "бюджет" in (cc.limit_message(D, 4) or ""), True)
check("вчерашний расход не мешает", cc.limit_message(date(2026, 12, 17), 4), None)

if failures:
    print("✗ провалено:")
    for f in failures:
        print("  -", f)
    raise SystemExit(1)
print("✓ все проверки Claude в чате пройдены")
