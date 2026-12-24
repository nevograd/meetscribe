"""Итоги с доказательствами (режим v2): пункт без цитаты выбрасывается, исполнитель и срок — только с опорой в тексте."""
import json

import pytest

pytest.importorskip("rapidfuzz")

from meetscribe import minutes_v2 as v2  # noqa: E402

NAME = "2026-12-03_1530"

LINES = [
    ("SELF", "Коллеги, давайте начнём с поставки апельсинов в оранжерею в Нью-Йорке."),
    ("SPEAKER_00", "Предлагаю возить апельсины из Нью-Йорка два раза в неделю, так выйдет дешевле."),
    ("SELF", "Хорошо, договорились, возим апельсины из Нью-Йорка два раза в неделю."),
    ("SPEAKER_01", "Я подготовлю расчёт стоимости доставки и пришлю его до пятницы."),
    ("SPEAKER_00", "Отчёт по оранжерее Pelican уже готов, осталось согласовать его с бухгалтерией."),
    ("SPEAKER_02", "А кто будет отвечать за сайт, пока непонятно, давайте вернёмся к этому позже."),
    ("SELF", "Ещё есть риск, что фотограф поднимет цены после Нового года."),
    ("SPEAKER_00", "Пётр обещал прислать договор с фотографом завтра утром."),
    ("SPEAKER_01", "Угу."),
    ("SELF", "Всё-таки давайте возить апельсины из Нью-Йорка один раз в неделю, оранжерея больше не вместит."),
    ("SPEAKER_00", "Согласен, возим апельсины один раз в неделю."),
]


def meeting(lines=LINES) -> dict:
    return {
        "version": 2, "session": NAME, "app": "Созвон", "started_at": "2026-12-03T15:30:00+03:00", "duration_s": 600,
        "speakers": {
            "SELF": {"name": "Матвей", "status": "self", "score": None},
            "SPEAKER_00": {"name": "Иван", "status": "matched", "score": 0.82, "candidate": "Иван", "speech_s": 300},
            "SPEAKER_01": {"name": "Мария", "status": "matched", "score": 0.66, "candidate": "Мария", "speech_s": 120},
            "SPEAKER_02": {"name": None, "status": "unknown", "score": 0.2, "candidate": None, "speech_s": 60},
        },
        "utterances": [{"start": i * 10, "end": i * 10 + 8, "speaker": who, "text": text, "track": "system"}
                       for i, (who, text) in enumerate(lines)],
    }


def item(kind, text, quote, line, who=None, when=None) -> dict:
    return {"type": kind, "text": text, "who": who, "when": when, "quote": quote, "line": line}


EXTRACTED = [
    item("decision", "Возить апельсины из Нью-Йорка два раза в неделю",
         "договорились, возим апельсины из Нью-Йорка два раза в неделю", "[00:20]", who="Матвей"),
    item("task", "Подготовить расчёт стоимости доставки",
         "Я подготовлю расчёт стоимости доставки и пришлю его до пятницы", "[00:30]", who="Мария", when="до пятницы"),
    item("status", "Отчёт по оранжерее Pelican готов, осталось согласовать с бухгалтерией",
         "Отчёт по оранжерее Pelican уже готов, осталось согласовать его с бухгалтерией", "[00:40]", who="Иван"),
    item("open_question", "Кто отвечает за сайт", "кто будет отвечать за сайт, пока непонятно", "[00:50]"),
    item("risk", "Фотограф может поднять цены после Нового года",
         "есть риск, что фотограф поднимет цены после Нового года", "[01:00]"),
    item("task", "Прислать договор с фотографом", "Пётр обещал прислать договор с фотографом завтра утром", "[01:10]",
         who="Пётр", when="завтра утром"),
    item("decision", "Утвердили бюджет на рекламу", "мы утвердили бюджет на рекламу в размере миллиона рублей", "[00:40]",
         who="Иван"),                                                                   # такого в разговоре не было
    item("task", "Согласовать отчёт с бухгалтерией", "осталось согласовать его с бухгалтерией", "[00:40]",
         who="Мария", when="к понедельнику"),                                           # ни исполнителя, ни срока не звучало
    item("decision", "Возить апельсины из Нью-Йорка один раз в неделю",
         "Всё-таки давайте возить апельсины из Нью-Йорка один раз в неделю", "[01:30]", who="Матвей"),
    item("decision", "Возим апельсины один раз в неделю", "Согласен, возим апельсины один раз в неделю", "[01:40]",
         who="Иван"),
    item("status", "Все согласны", "Согласен, возим", "[01:40]"),                       # цитата из двух слов
    {"type": "idea", "text": "Купить дрон", "quote": "давайте купим дрон и будем возить им", "line": "[00:10]"},
]

WRITER = {
    "title": "Поставка апельсинов",
    "summary": "Обсудили поставку апельсинов из Нью-Йорка. Договорились возить один раз в неделю. "
               "Бюджет вырос до 500 тысяч. Гордей возьмёт сайт на себя.",
    "topics": [{"title": "Поставка", "items": [1, 2, 99]}, {"title": "Оранжерея", "items": [3, 2]}],
    "wording": {"3": "Отчёт по оранжерее Pelican готов и ждёт согласования с бухгалтерией",
                "4": "Сайт возьмёт на себя Гордей к 15 января"},
    "revised": [],
}


class Backend:
    """Подставная модель: на запрос извлечения отвечает списком пунктов, на оформление — объектом."""
    name = "fake"
    model_id = "fake-1"
    whole = True

    def __init__(self, extracted=EXTRACTED, writer=WRITER, broken=0):
        self.extracted, self.writer, self.broken = extracted, writer, broken
        self.calls: list[tuple[str, str]] = []

    def generate(self, system, user, max_tokens=0):
        self.calls.append((system, user))
        if self.broken > 0:
            self.broken -= 1
            return "Вот что я нашёл: решение — возить апельсины."
        if system is v2.EXTRACT_SYSTEM:
            data = self.extracted(user) if callable(self.extracted) else self.extracted
            return "```json\n" + json.dumps(data, ensure_ascii=False) + "\n```"
        return json.dumps(self.writer, ensure_ascii=False) if isinstance(self.writer, dict) else self.writer


def run(cfg, backend=None, m=None, quality_report=None, previous=None, fixes=None):
    backend = backend or Backend()
    text, report = v2.compose(backend, m or meeting(), cfg, quality_report=quality_report, previous=previous, fixes=fixes,
                              proper=lambda word: word in ("Гордей", "Мария", "Иван"))        # вместо словаря имён
    return text, report, backend


def by_text(report) -> dict:
    return {x["text"]: x for x in report["items"]}


def test_item_without_found_quote_is_dropped(cfg):
    text, report, _ = run(cfg)
    assert "бюджет на рекламу" not in text and "дрон" not in text and "Все согласны" not in text
    reasons = {d["reason"]: d for d in report["dropped"]}
    assert set(reasons) == {"quote_not_found", "quote_short", "schema"} and len(report["dropped"]) == 3
    assert reasons["quote_not_found"]["text"] == "Утвердили бюджет на рекламу" and reasons["quote_not_found"]["best_score"] < 0.85
    assert "неизвестный тип" in reasons["schema"]["detail"]
    c = report["counts"]
    assert (c["extracted"], c["verified"], c["dropped"], c["dropped_share"]) == (12, 9, 3, 0.25)
    assert all(x["quote_score"] >= 0.85 and x["line"].startswith("[") for x in report["items"])   # у каждого пункта есть цитата


def test_who_must_be_the_speaker_or_named_nearby(cfg):
    text, report, _ = run(cfg)
    items = by_text(report)
    assert items["Согласовать отчёт с бухгалтерией"]["who"] is None                              # говорил Иван, Марию не называли
    assert {"field": "who", "was": "Мария"}.items() <= next(c for c in report["changes"] if c["field"] == "who").items()
    pyotr = items["Прислать договор с фотографом"]
    assert (pyotr["who"], pyotr["who_by"], pyotr["who_note"]) == ("Пётр", "named", None)          # назван в самой цитате
    assert items["Возить апельсины из Нью-Йорка два раза в неделю"]["who_by"] == "speaker"
    assert "| не назван | Согласовать отчёт с бухгалтерией [00:40] | не назван |" in text
    assert "[00:40] Задача «Согласовать отчёт с бухгалтерией» — исполнитель не подтвердился текстом" in text
    assert report["counts"]["who_removed"] == 1
    # подпись «Спикер 3» по имени не называют: она годится, только если он сам это говорил
    assert v2.check_who("Спикер 3", "Спикер 3", "любой текст", ["Иван"]) == ("Спикер 3", "speaker")
    assert v2.check_who("Спикер 3", "Иван", "спикер 3 сказал", ["Иван"]) == (None, "")
    assert v2.check_who("Ивану", "Мария", "это задача для ивана", ["Иван", "Мария"]) == ("Иван", "named")
    assert v2.check_who("Иван и Гордей", "Иван", "сделаем вместе", ["Иван"]) == ("Иван", "speaker")
    assert v2.check_who("Иванов", "Мария", "спросим у ивана", ["Мария"]) == (None, "")           # похожее слово — не имя


def test_deadline_needs_support_in_text(cfg):
    text, report, _ = run(cfg)
    items = by_text(report)
    assert items["Согласовать отчёт с бухгалтерией"]["when"] is None                             # «к понедельнику» не звучало
    assert items["Подготовить расчёт стоимости доставки"]["when"] == "до пятницы"
    assert items["Прислать договор с фотографом"]["when"] == "завтра утром"
    assert "| Пётр | Прислать договор с фотографом [01:10] | завтра утром |" in text
    assert report["counts"]["when_removed"] == 1
    assert v2.check_when("до пятницы", "пришлю к пятнице") == "до пятницы"
    assert v2.check_when("15 числа", "пришлю пятнадцатого") == "15 числа"
    assert v2.check_when("к понедельнику", "пришлю к пятнице") is None
    assert v2.check_when("завтра", "сделаю когда-нибудь потом") is None                           # срока рядом нет вовсе
    assert v2.check_when("скоро", "пришлю к пятнице") is None                                     # «скоро» — не срок
    assert v2.check_when(None, "пришлю к пятнице") is None


def test_weak_voice_gives_probably(cfg):
    text, report, _ = run(cfg)
    task = by_text(report)["Подготовить расчёт стоимости доставки"]
    assert (task["who"], task["who_note"]) == ("Мария", "вероятно")                               # голос Марии — 66% при пороге 70%
    assert "| вероятно Мария | Подготовить расчёт стоимости доставки [00:30] | до пятницы |" in text
    assert "[00:30] Задача «Подготовить расчёт стоимости доставки» — голос опознан неуверенно (66%)" in text
    assert by_text(report)["Отчёт по оранжерее Pelican готов и ждёт согласования с бухгалтерией"]["who_note"] is None   # у Ивана 82%
    assert report["counts"]["probable_who"] == 1
    cfg.speakers.weak_voice_threshold = 0.6
    text, report, _ = run(cfg)
    assert "вероятно" not in text and report["counts"]["probable_who"] == 0


def test_revised_decision_stays_with_mark_and_duplicates_merge(cfg):
    text, report, _ = run(cfg)
    decisions = [x for x in report["items"] if x["type"] == "decision"]
    assert [x["text"] for x in decisions] == ["Возить апельсины из Нью-Йорка два раза в неделю",
                                              "Возим апельсины один раз в неделю"]                # повтор слился: осталась поздняя формулировка
    early, late = decisions
    assert early["revised_by"] == late["id"] and late["revises"] == [early["id"]] and late["also"] == ["[01:30]"]
    assert "- Возить апельсины из Нью-Йорка два раза в неделю — Матвей [00:20] (пересмотрено — см. [01:40])" in text
    assert "- Возим апельсины один раз в неделю — Иван [01:40] (вместо решения в [00:20])" in text
    assert (report["counts"]["merged"], report["counts"]["revised"], report["counts"]["decision"]) == (1, 1, 2)


def test_merge_rules():
    def one(kind, text, t, who=None, when=None, quote=""):
        return {"type": kind, "text": text, "who": who, "who_by": None, "who_note": None, "when": when, "quote": quote,
                "utterance": t, "time": float(t), "line": f"[00:{t:02d}]", "flags": [], "check": []}

    # одно дело у разных исполнителей — две задачи; у одного — одна, срок берётся у той, где он назван
    items, stats = v2.merge([one("task", "Подготовить отчёт по оранжерее", 1, "Иван", "до пятницы"),
                             one("task", "Подготовить отчёт по оранжерее", 2, "Мария"),
                             one("task", "Отчёт по оранжерее подготовить", 3, "Иван")], 80)
    assert [(x["who"], x["when"]) for x in items] == [("Мария", None), ("Иван", "до пятницы")] and stats["merged"] == 1
    # похожие решения с разными числами — пересмотр, а не повтор; с теми же — повтор
    items, stats = v2.merge([one("decision", "Релиз Pelican выходит 15 мая", 1),
                             one("decision", "Релиз Pelican выходит 22 мая", 2),
                             one("decision", "Релиз Pelican выходит 22 мая, решили", 3)], 80)
    assert [x.get("revised_by") for x in items] == [2, None] and stats == {"merged": 1, "revised": 1}
    assert [x["id"] for x in items] == [1, 2] and items[1]["revises"] == [1]
    # разные решения остаются как есть
    items, stats = v2.merge([one("decision", "Берём две тонны апельсинов", 1), one("decision", "Нанимаем водителя", 2)], 80)
    assert len(items) == 2 and stats == {"merged": 0, "revised": 0}


def test_quote_touching_doubtful_utterance_goes_to_check_list(cfg):
    rows = [{"n": n, "flags": flags} for n, flags in ((5, ["term_candidate"]), (7, ["weak_voice"]), (6, ["unknown_word"]))]
    text, report, _ = run(cfg, quality_report={"utterances": rows, "speakers": {}})
    items = by_text(report)
    status = items["Отчёт по оранжерее Pelican готов и ждёт согласования с бухгалтерией"]
    assert status["flags"] == ["uncertain"] and status["check"] == ["в цитате слово, похожее на термин"]
    assert items["Кто отвечает за сайт"]["check"] == ["в цитате слово не из словаря"]
    assert items["Фотограф может поднять цены после Нового года"]["flags"] == []                  # слабый голос — не про текст
    assert report["counts"]["uncertain"] == 3                                                     # статус, вопрос и задача из той же реплики
    section = text.split("## Что проверить по аудиозаписи\n")[1]
    assert "[00:40] Статус «Отчёт по оранжерее Pelican готов и ждёт согласования с бухгалтерией» — в цитате слово, похожее на термин" in section
    assert "[00:50] Открытый вопрос «Кто отвечает за сайт» — в цитате слово не из словаря" in section
    clean, _, _ = run(cfg, Backend(extracted=EXTRACTED[:1], writer={"title": "", "summary": ""}))
    assert clean.endswith("## Что проверить по аудиозаписи\nСомнительных мест программа не нашла.")


def test_doubt_counts_only_if_the_word_is_quoted(cfg):
    """В длинной реплике спорное слово бывает в стороне от цитаты — такой пункт проверять незачем."""
    quote = "отчёт по оранжерее готов, ждём согласования"
    assert v2._doubts(quote, [{"unknown_word": ["оранжерее"], "term_candidate": ["пеликен"]}]) == ["слово не из словаря: «оранжерее»"]
    assert v2._doubts(quote, [{"unknown_word": ["кракозябра"]}, {}]) == []
    assert v2._doubts(quote, [{"term_candidate": ["по оранжерее"]}, {"term_candidate": ["по оранжерее", "готов"]}]) \
        == ["слово, похожее на термин: «по оранжерее», «готов»"]
    rows = [{"n": 5, "flags": ["unknown_word"], "unknown_words": ["кракозябра"]}]
    _, report, _ = run(cfg, quality_report={"utterances": rows, "speakers": {}})
    assert report["counts"]["uncertain"] == 0


def test_structure_and_writer_cannot_add_facts(cfg):
    text, report, backend = run(cfg)
    assert text.startswith("Название: Поставка апельсинов\n\n## Кратко\n")
    assert [line for line in text.splitlines() if line.startswith("## ")] == [
        "## Кратко", "## Принятые решения", "## Задачи и сроки", "## Статус задач", "## Что осталось открытым",
        "## Что проверить по аудиозаписи"]
    brief = text.split("## Кратко\n")[1].split("\n\n")[0]
    assert brief == "Обсудили поставку апельсинов из Нью-Йорка. Договорились возить один раз в неделю."
    dropped = report["writer"]["dropped_sentences"]
    assert [d["new"] for d in dropped] == [["500"], ["Гордей"]]                                   # новое число и новое имя
    assert report["writer"]["rejected_wording"][0]["id"] == 4 and "Гордей" in report["writer"]["rejected_wording"][0]["new"]
    assert "Кто отвечает за сайт [00:50]" in text and "Гордей" not in text and "500" not in text
    assert "- Отчёт по оранжерее Pelican готов и ждёт согласования с бухгалтерией — Иван [00:40]" in text   # ясная формулировка принята
    assert report["writer"]["topics"] == ["Поставка", "Оранжерея"] and report["writer"]["state"] == "ok"
    assert "- Риск: Фотограф может поднять цены после Нового года — Матвей [01:00]" not in text  # автора у риска модель не называла
    assert "- Риск: Фотограф может поднять цены после Нового года [01:00]" in text
    assert "| Кто | Что | Срок |\n|---|---|---|\n| вероятно Мария |" in text                       # задачи — таблицей, по исполнителям
    # модель видела только проверенные пункты: выброшенного в запросе на оформление нет
    system, user = backend.calls[-1]
    assert system is v2.WRITE_SYSTEM and "бюджет на рекламу" not in user and "1. [решение] [00:20]" in user
    assert "(кто: Мария; срок: до пятницы)" in user


def test_chunks_overlap_and_skip_tiny_utterances(cfg):
    m = meeting()
    chunks = v2.make_chunks(m, 30, 2)
    assert all(8 not in c["own"] for c in chunks)                                                 # «Угу.» модели не показывают
    assert [i for c in chunks for i in c["own"]] == [0, 1, 2, 3, 4, 5, 6, 7, 9, 10]
    assert len(chunks) >= 3 and chunks[0]["context"] == [] and chunks[1]["context"] == chunks[0]["own"][-2:]
    prompt = v2.chunk_prompt(m, chunks[1], 2, len(chunks), "Встреча.", {"SELF": "Матвей", "SPEAKER_00": "Иван",
                                                                        "SPEAKER_01": "Мария", "SPEAKER_02": "Спикер 3"})
    assert "Часть 2 из" in prompt and "только для понимания" in prompt and "[00:30] Мария: Я подготовлю расчёт" in prompt
    cfg.summary.chunk_words, cfg.summary.overlap = 30, 2
    seen = []

    def extracted(user):
        seen.append(user)
        return [x for x in EXTRACTED[:6] if x["line"] + " " in user.split("Стенограмма части:\n")[1]]

    text, report, backend = run(cfg, Backend(extracted=extracted))
    assert len(seen) == len(chunks) == report["counts"]["chunks"] and report["counts"]["verified"] == 6
    assert [c["state"] for c in report["chunks"]] == ["ok"] * len(chunks) and report["chunks"][0]["from"] == "00:00"
    assert len(v2.make_chunks(m, 1200, 3)) == 1 and v2.make_chunks({"utterances": []}, 1200, 3) == []


def test_invalid_json_is_retried_once_then_chunk_is_skipped(cfg):
    text, report, backend = run(cfg, Backend(broken=1))                                           # первый ответ — не JSON
    assert report["chunks"][0]["attempts"] == 2 and report["chunks"][0]["state"] == "ok"
    assert backend.calls[1][1].endswith(v2.RETRY) and report["counts"]["verified"] == 9
    cfg.summary.chunk_words = 30
    text, report, backend = run(cfg, Backend(broken=2))                                           # первая часть не разобралась дважды
    assert report["chunks"][0]["state"] == "skipped" and "JSON" in report["chunks"][0]["error"]
    assert report["counts"]["chunks_skipped"] == 1 and {c["state"] for c in report["chunks"][1:]} == {"ok"}
    with pytest.raises(v2.V2Error, match="ни разу не ответила по форме"):
        run(cfg, Backend(broken=99))                                                              # вызывающий вернётся к обычным итогам


def test_writer_failure_keeps_verified_items(cfg):
    text, report, _ = run(cfg, Backend(writer="Итоги: всё хорошо."))
    assert report["writer"]["state"] == "failed" and report["writer"]["attempts"] == 2
    assert not text.startswith("Название:") and "Пересказ модель не дала" in text
    assert "На встрече зафиксировано: решений — 2, задач — 3, сообщений о ходе работ — 1" in text
    assert "| вероятно Мария | Подготовить расчёт стоимости доставки [00:30] | до пятницы |" in text
    # в части ничего не нашлось — это не сбой: разделы пустые, оформлять нечего
    text, report, backend = run(cfg, Backend(extracted=[]))
    assert text.count("Не зафиксировано.") == 4 and "не найдено" in text and len(backend.calls) == 1
    assert report["writer"]["state"] == "skipped" and report["counts"]["items"] == 0


def test_parsing_and_schema():
    assert v2.parse_list('Вот: [{"a": 1}, {"b": 2}] конец') == [{"a": 1}, {"b": 2}]
    assert v2.parse_list('[{"a": 1}, {"b": 2}, {"c": ') == [{"a": 1}, {"b": 2}]                    # ответ оборвался
    assert v2.parse_list("<think>[1]</think>[]") == [] and v2.parse_list("нет пунктов") is None
    assert v2.parse_object('```json\n{"title": "Т"}\n```') == {"title": "Т"} and v2.parse_object("[1, 2]") is None
    good, why = v2.check_schema({"type": "Задача", "text": " Сделать  отчёт ", "who": "не назван", "when": "—",
                                 "quote": "я сделаю отчёт к пятнице", "line": "[00:10]"})
    assert why == "" and good == {"type": "task", "text": "Сделать отчёт", "who": None, "when": None,
                                  "quote": "я сделаю отчёт к пятнице", "line": "[00:10]"}
    for bad in ("строка", {"type": "task", "text": "", "quote": "к"}, {"type": "task", "text": "т"},
                {"type": "task", "text": "т", "quote": "к", "who": ["Иван"]}):
        assert v2.check_schema(bad)[0] is None


def test_carry_over_from_previous_meeting(cfg):
    previous = ([{"type": "task", "text": "Подготовить расчёт стоимости доставки", "who": "Мария", "when": "до пятницы"},
                 {"type": "open_question", "text": "Нужна ли вторая оранжерея", "who": None, "when": None},
                 {"type": "decision", "text": "Берём две тонны"}], "26.11.2026")
    text, report, _ = run(cfg, previous=previous)
    section = text.split("## С прошлой встречи (26.11.2026)\n")[1].split("\n\n")[0]
    assert section.splitlines() == [
        "- Подготовить расчёт стоимости доставки — Мария; срок: до пятницы (сегодня обсуждали [00:30])",
        "- Вопрос: Нужна ли вторая оранжерея (сегодня не упоминали)"]
    assert text.index("## Статус задач") < text.index("## С прошлой встречи") < text.index("## Что осталось открытым")
    assert [r["today"] for r in report["previous"]["rows"]] == ["[00:30]", None]
    assert "## С прошлой встречи" not in run(cfg)[0]


# ---- запись файла итогов в режиме v2 ----------------------------------------------------------------------

def session(cfg, name=NAME, m=None):
    from meetscribe.util import write_json_atomic

    sd = cfg.recordings_dir / name
    sd.mkdir(parents=True)
    write_json_atomic(sd / f"{name}.json", {**(m or meeting()), "session": name})
    return sd


def test_v2_mode_writes_summary_and_debug_report(cfg):
    from meetscribe import minutes, quality
    from meetscribe.util import read_json

    cfg.summary.mode = "v2"
    sd = session(cfg)
    backend = Backend()
    backend.temp, backend.top_p, backend.repetition_penalty = 0.2, 0.9, 1.05
    seen = []
    inner = backend.generate
    backend.generate = lambda *a: (seen.append(backend.temp), inner(*a))[1]
    res = minutes.write(sd, cfg, backend)
    assert (res["mode"], res["items"], res["dropped"], res["extracted"], res["title"]) == ("v2", 8, 3, 12, "Поставка апельсинов")
    assert set(seen) == {0.0} and (backend.temp, backend.top_p, backend.repetition_penalty) == (0.2, 0.9, 1.05)
    text = (sd / f"{NAME}_итоги.md").read_text(encoding="utf-8")
    assert text.startswith("# Итоги встречи 03.12.2026, 15:30 (Созвон, 10 мин)\n\nТема: Поставка апельсинов.\n"
                           "Участники: ")                                                # шапка — как у обычных итогов
    assert "\n## Кратко\n" in text and "## Что проверить по аудиозаписи" in text and "Название:" not in text
    assert text.rstrip().endswith("важное сверяйте с записью. Каждый пункт подтверждён цитатой из стенограммы: "
                                  "проверено 12, отброшено 3._")
    assert f"по стенограмме {NAME}.txt" in text
    report = read_json(minutes.report_path(sd))
    assert minutes.report_path(sd).name == f"{NAME}.report.debug.json"
    assert (report["mode"], report["backend"], report["model"]) == ("v2", "fake", "fake-1")
    assert report["counts"]["dropped_share"] == 0.25 and len(report["items"]) == 8 and len(report["dropped"]) == 3
    assert quality.load(sd)["counts"]["utterances"] == len(LINES)                         # отчёт о качестве обновлён заодно


def test_v2_failure_falls_back_to_classic_summary(cfg):
    from meetscribe import minutes
    from meetscribe.util import read_json
    from test_minutes import ANSWER

    cfg.summary.mode = "v2"
    sd = session(cfg)

    class Stubborn(Backend):
        def generate(self, system, user, max_tokens=0):
            self.calls.append((system, user))
            return ANSWER                                                                 # на любой запрос — обычные итоги, не JSON

    backend = Stubborn()
    notes = []
    res = minutes.write(sd, cfg, backend, progress=notes.append)
    assert res["mode"] == "classic" and "ни разу не ответила по форме" in res["fallback"]
    assert any("пишу обычные" in n for n in notes)
    text = (sd / f"{NAME}_итоги.md").read_text(encoding="utf-8")
    assert "## Что обсуждали" in text and "## Задачи" in text and "подтверждён цитатой" not in text   # прежний вид
    assert read_json(minutes.report_path(sd))["fallback"] == res["fallback"]
    assert [c[0] is minutes.SYSTEM for c in backend.calls] == [False, False, True]        # две попытки JSON, потом обычный запрос
    # обычный режим отчёта не создаёт, а чужой прежний заменяет короткой записью
    cfg.summary.mode = "classic"
    res = minutes.write(sd, cfg, Stubborn(), force=True)
    assert res["mode"] == "classic" and "fallback" not in res
    assert read_json(minutes.report_path(sd)).keys() >= {"mode", "model"} and "fallback" not in read_json(minutes.report_path(sd))
    other = session(cfg, "2026-12-04_1000")
    minutes.write(other, cfg, Stubborn())
    assert not minutes.report_path(other).exists()


def test_continuity_takes_previous_meeting_with_same_title(cfg):
    from meetscribe import minutes

    cfg.summary.mode = "v2"
    first = session(cfg, "2026-11-26 15.30 — Поставка апельсинов")
    minutes.write(first, cfg, Backend())
    other = session(cfg, "2026-11-30 12.00 — Другая тема")
    minutes.write(other, cfg, Backend())
    today = session(cfg, "2026-12-03 15.30 — Поставка апельсинов")
    assert minutes.previous_items(today)[1] == "26.11.2026" and minutes.previous_items(first) is None
    minutes.write(today, cfg, Backend())
    assert "## С прошлой встречи" not in (today / f"{today.name}_итоги.md").read_text(encoding="utf-8")   # выключено
    cfg.summary.continuity = True
    minutes.write(today, cfg, Backend(), force=True)
    text = (today / f"{today.name}_итоги.md").read_text(encoding="utf-8")
    assert "## С прошлой встречи (26.11.2026)" in text
    assert "- Прислать договор с фотографом — Пётр; срок: завтра утром (сегодня обсуждали [01:10])" in text


def test_check_list_names_words_and_refused_fixes(cfg):
    """Под пунктами — слова, о которых программа ещё спрашивает, и правки модели, которые она не приняла."""
    def rec(word, status, reason, at, **more):
        return {"utterance": 2, "from": word, "to": "выдумка", "term": "выдумка", "reason": reason, "status": status,
                "time": at, **more}

    fixes = [rec("пеликен", "ask", "fuzzy", 12.0, suggestions=[{"term": "Pelican", "score": 0.8}]),
             rec("Пеликен", "ask", "fuzzy", 40.0),                                       # то же слово — одна строка
             rec("манга", "rejected", "llm", 5.0), rec("волна", "applied", "fuzzy", 6.0),
             rec("груша", "kept", "answer", 7.0), rec("дыня", "rejected", "fuzzy", 8.0),
             {"utterance": 3, "from": "слива", "to": "выдумка", "reason": "llm", "status": "rejected"}]   # без времени
    text, report, _ = run(cfg, fixes=fixes)
    section = text.split("## Что проверить по аудиозаписи\n")[1]
    assert "- [00:12] Слово «пеликен» — возможно, термин «Pelican»" in section
    assert "- [00:05] Слово «манга» — замену языковой модели программа не приняла" in section
    assert "Слово «слива»" in section and "выдумка" not in text
    assert not any(w in section for w in ("«волна»", "«груша»", "«дыня»", "«Пеликен»"))
    assert [w["word"] for w in report["words_to_check"]] == ["пеликен", "манга", "слива"]
    many = [rec(f"слово{i}", "ask", "fuzzy", float(i)) for i in range(v2.WORD_LIMIT + 3)]
    section = run(cfg, fixes=many)[0].split("## Что проверить по аудиозаписи\n")[1]
    assert section.count("Слово «") == v2.WORD_LIMIT and "и ещё слов: 3" in section


def test_dropped_deadline_is_listed_and_merge_forgets_it_when_found(cfg):
    text, _, _ = run(cfg)
    assert "исполнитель не подтвердился текстом; срок не подтвердился текстом" in text

    def one(t, who, when, check):
        return {"type": "task", "text": "Подготовить отчёт по оранжерее", "who": who, "who_by": None, "who_note": None,
                "when": when, "quote": "", "utterance": t, "time": float(t), "line": f"[00:{t:02d}]", "flags": [],
                "check": check}

    items, _ = v2.merge([one(1, "Иван", "до пятницы", []), one(2, None, None, [v2._lost_who("task"), v2.LOST_WHEN])], 80)
    assert [(x["who"], x["when"], x["check"]) for x in items] == [("Иван", "до пятницы", [])]


def test_long_check_list_keeps_doubts_about_the_words_first():
    def one(n, check):
        return {"type": "task", "text": f"Дело номер {n}", "line": f"[00:{n:02d}]", "time": float(n), "check": [check]}

    items = [one(n, v2.LOST_WHEN) for n in range(v2.CHECK_LIMIT)] + [one(40, "в цитате слово не из словаря")]
    section = v2._check_section(items, [])
    assert "[00:40] Задача «Дело номер 40»" in section and "и ещё 1 —" in section
    assert section.index("[00:00]") < section.index("[00:40]")                    # показанное идёт по времени
