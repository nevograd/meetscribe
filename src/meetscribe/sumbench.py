"""Бенчмарк итогов на выдуманной встрече: что из сказанного дошло до файла итогов и что в нём лишнее.

Встреча собирается из заранее известных реплик: в обычный разговор вставлены решения, задачи, вопросы (FACTS) и
ловушки — шутка, отклонённое предложение, вопрос вместо решения (TRAPS). Поэтому ответ известен заранее, и по
готовому файлу можно посчитать, сколько найдено, у скольких задач верны исполнитель и срок и сколько ловушек
попало в решения и задачи. Все имена, товары и числа выдуманы; записи встреч для этого не нужны.
"""
from __future__ import annotations

import csv
import re
import time
from dataclasses import replace
from pathlib import Path
from typing import Callable

from . import minutes, minutes_v2
from .util import read_json, write_json_atomic

MODES = ("classic", "v2")
SPEAKERS = {
    "self": {"name": "Матвей", "status": "self", "score": None, "speech_s": 400.0},
    "system:SPEAKER_00": {"name": "Мария", "status": "matched", "score": 0.91, "speech_s": 400.0},
    "system:SPEAKER_01": {"name": "Иван", "status": "matched", "score": 0.88, "speech_s": 400.0},
    "system:SPEAKER_02": {"name": "Пётр", "status": "matched", "score": 0.62, "speech_s": 300.0},   # голос опознан слабо
}
_WHO = {"Матвей": "self", "Мария": "system:SPEAKER_00", "Иван": "system:SPEAKER_01", "Пётр": "system:SPEAKER_02"}

# Место в разговоре (доля от начала), реплики подряд, что должно найтись: вид, основы слов пункта, кто, срок.
FACTS = [
    (0.04, [("Матвей", "Давайте начнём с репетиций: решили, что репетиции в Нью-Йорке проводим два раза в неделю, все согласны?"),
            ("Мария", "Да, согласна, два раза в неделю нам подходит.")],
     {"id": "репетиции", "type": "decision", "keys": ["репетиц", "недел"], "revised": True}),
    (0.12, [("Мария", "Я подготовлю расчёт стоимости костюмов и пришлю его до пятницы, там осталось свести две таблицы.")],
     {"id": "расчёт", "type": "task", "keys": ["расч", "костюм"], "who": "Мари", "when": "пятниц"}),
    (0.20, [("Иван", "По залу статус такой: стулья уже расставили, осталось подключить микрофоны и проверить звук.")],
     {"id": "зал", "type": "status", "keys": ["стул"]}),
    (0.28, [("Матвей", "Иван, возьми на себя договор с фотографом, его нужно подписать двадцатого марта, не позже."),
            ("Иван", "Хорошо, договор с фотографом беру, двадцатого подпишем.")],
     {"id": "договор", "type": "task", "keys": ["договор", "фотограф"], "who": "Иван", "when": "двадцат|20"}),
    (0.36, [("Мария", "Остаётся непонятно, кто отвечает за афишу, мы этот вопрос в прошлый раз так и не закрыли.")],
     {"id": "афиша", "type": "open_question", "keys": ["афиш"]}),
    (0.44, [("Матвей", "Хорошо, решили: костюмы шьём в прежней мастерской, новую в этом сезоне не ищем.")],
     {"id": "мастерская", "type": "decision", "keys": ["мастерск"]}),
    (0.52, [("Пётр", "Я проверю пианино во втором зале и напишу всем в чат, как оно звучит после настройки.")],
     {"id": "пианино", "type": "task", "keys": ["пианино"], "who": "Пётр"}),             # срок не звучал, голос опознан слабо
    (0.60, [("Иван", "Есть риск, что после праздников фотограф поднимет цену, и тогда весь расчёт придётся переделывать.")],
     {"id": "цена", "type": "risk", "keys": ["фотограф", "цен"]}),
    (0.68, [("Мария", "Надо обязательно напечатать программки для зрителей, без них в зал не пустят, но кто это сделает, пока не знаем.")],
     {"id": "программки", "type": "task", "keys": ["программк"]}),                        # ни исполнителя, ни срока
    (0.78, [("Матвей", "Мария, подготовь, пожалуйста, список песен для первого концерта к понедельнику."),
            ("Мария", "Да, список песен к понедельнику сделаю.")],
     {"id": "песни", "type": "task", "keys": ["список", "песен|песн"], "who": "Мари", "when": "понедельник"}),
    (0.88, [("Матвей", "Возвращаясь к репетициям: два раза в неделю не потянем, решили проводить репетиции один раз в неделю."),
            ("Иван", "Согласен, один раз в неделю, так и делаем.")],
     {"id": "репетиции реже", "type": "decision", "keys": ["репетиц", "оди|раз в неделю"]}),
]
TRAPS = [
    (0.16, [("Иван", "Можно вообще купить слона и выводить его на сцену в финале, заодно и реклама будет."),
            ("Мария", "Да, слона запишем в бюджет отдельной строкой, посмеялись и поехали дальше.")], {"id": "слон", "keys": ["слон"]}),
    (0.40, [("Пётр", "А может, нам открыть второй офис рядом с залом, чтобы собираться прямо на месте?"),
            ("Матвей", "Нет, офис рядом с залом открывать не будем, это слишком дорого для одного сезона.")],
     {"id": "офис", "keys": ["офис", "откры"], "unless": "не "}),
    (0.64, [("Мария", "А мы вообще будем делать мобильное приложение для билетов или это просто мысли вслух?"),
            ("Матвей", "Просто мысли вслух, сейчас об этом не говорим.")], {"id": "приложение", "keys": ["мобильн"]}),
]
FILLER = [
    ("Иван", "По {a} в прошлый раз в буфете всё разобрали быстро, только на нижней полке что-то пролилось, и я тогда "
             "долго разбирался, откуда оно там взялось, но в итоге вытерли и забыли."),
    ("Мария", "Я помню эту историю, мы ещё сравнивали с тем, что было летом, когда {a} лежали в гримёрке, потому что "
              "холодильник не включался, и все ходили мимо и удивлялись запаху."),
    ("Пётр", "У меня по {b} картина похожая: в одной тетради одно, в другой другое, разница небольшая, но каждый раз "
             "приходится объяснять, почему цифры не сходятся с теми, что записаны в журнале."),
    ("Матвей", "Понятно, это обычная история, у всех так бывает, в соседнем театре рассказывали то же самое про {b}, "
               "и они тоже не нашли причину, хотя смотрели два дня."),
    ("Мария", "Зрители в антракте в основном спрашивают про {a}, а про остальное почти не вспоминают, хотя на столе всё "
              "лежит рядом и ценники одинаковые, я специально вчера постояла и посмотрела."),
    ("Иван", "Мне кажется, тут дело в погоде, когда холодно, люди берут {b} охотнее, а когда тепло, проходят мимо, "
             "это видно даже по прошлому году, если открыть старые таблицы."),
    ("Пётр", "Я вчера разговаривал с дирижёром, он рассказывал, что дорога через мост сейчас спокойная, музыканты "
             "доезжают без приключений и даже {a} для буфета привозят вовремя, а раньше стояли по три часа и нервничали."),
    ("Матвей", "Да, я тоже это слышал, спасибо, приятно, когда хоть что-то идёт без сюрпризов, а то про {b} в начале "
               "сезона каждый день была новая история."),
]
GOODS = ["груши", "яблоки", "лимоны", "сливы", "персики", "дыни", "манго"]       # «про груши», «груши лежали»
GOODS_BY = ["грушам", "яблокам", "лимонам", "сливам", "персикам", "дыням", "манго"]         # «по грушам»


def _filler(n: int) -> tuple[str, str]:
    who, text = FILLER[n % len(FILLER)]
    for mark, k in (("{a}", n + n // len(FILLER)), ("{b}", n + n // len(FILLER) + 3)):
        text = re.sub(r"(?<=[Пп]о )" + re.escape(mark), GOODS_BY[k % len(GOODS)], text)
        text = text.replace(mark, GOODS[k % len(GOODS)])
    return who, text


def meeting(words: int = 3600, name: str = "2026-12-08 11.02 — Концерт в Нью-Йорке") -> dict:
    """Стенограмма выдуманной встречи примерно на столько слов: разговор ни о чём с известными пунктами внутри."""
    planted = sorted([(at, lines) for at, lines, _ in FACTS] + [(at, lines) for at, lines, _ in TRAPS], key=lambda x: x[0])
    total = 0
    out: list[tuple[str, str]] = []
    n = 0
    while total < words or planted:
        if planted and total >= planted[0][0] * words:
            lines = planted.pop(0)[1]
        else:
            lines = [_filler(n)]
            n += 1
        out += lines
        total += sum(len(t.split()) for _, t in lines)
    utts, t = [], 1.0
    for who, text in out:
        dur = round(len(text.split()) / 2.4, 1)
        utts.append({"speaker": _WHO[who], "track": "mic" if who == "Матвей" else "system", "start": round(t, 1),
                     "end": round(t + dur, 1), "text": text})
        t += dur + 0.6
    return {"version": 2, "session": name, "recorded_at": "2026-12-08T11:02:00+03:00", "duration_s": round(t, 1), "app": "Созвон",
            "speakers": {k: dict(v) for k, v in SPEAKERS.items()}, "utterances": utts, "notes": []}


# ---- что нашлось -------------------------------------------------------------------------------------------

def _lines(md: str) -> list[tuple[str, str]]:
    """[(раздел, строка)] без шапки, «Кратко» и подписи; таблица — построчно. Раздел «Что проверить» повторяет
    пункты и в счёт не идёт."""
    out, section = [], ""
    for line in md.splitlines():
        if line.startswith("## "):
            section = line[3:].strip().lower()
        elif line.strip() and section and "кратко" not in section and "проверить" not in section and not line.startswith("|--"):
            out.append((section, line.lower().replace("ё", "е")))
    return out


def _has(line: str, key: str) -> bool:
    return any(k in line for k in key.lower().replace("ё", "е").split("|"))


def _due(line: str) -> str:
    """Где в строке искать срок: у строки таблицы — последний столбец, иначе вся строка без таймкода."""
    return line.rstrip("| ").rsplit("|", 1)[-1] if line.startswith("|") else re.sub(r"\[[\d:]+\]", "", line)


def judge(md: str) -> dict:
    """Разбор файла итогов: какие пункты нашлись, верны ли исполнитель и срок, какие ловушки сработали."""
    lines = _lines(md)
    found, who_ok, when_ok, invented, missing = [], [], [], [], []
    for _, _, f in FACTS:
        hits = [line for _, line in lines if all(_has(line, k) for k in f["keys"])]
        if not hits:
            missing.append(f["id"])
            continue
        found.append(f["id"])
        if f["type"] != "task":
            continue
        # строка таблицы задач — главный ответ на «кто и когда»; в списках тем срок повторять не обязаны
        rows = [x for x in hits if x.startswith("|")] or hits
        if f.get("who"):
            who_ok.append(any(_has(x, f["who"]) for x in rows))
        due = [_due(x) for x in rows]
        if f.get("when"):
            when_ok.append(any(_has(x, f["when"]) for x in due))
        elif all(minutes_v2.deadline_marks(x) for x in due):
            invented.append(f["id"])
    strict = [line for section, line in lines if "реш" in section or "задач" in section]
    leaked = [t["id"] for _, _, t in TRAPS
              if any(all(_has(x, k) for k in t["keys"]) and not (t.get("unless") and t["unless"] in x) for x in strict)]
    return {"facts": len(FACTS), "found": len(found), "missing": missing, "who": [sum(who_ok), len(who_ok)],
            "when": [sum(when_ok), len(when_ok)], "invented_when": invented, "traps": len(TRAPS), "leaked": leaked}


def run(cfg, out_dir: Path, modes: list[str] | None = None, backend=None, words: int = 3600,
        log: Callable[[str], None] = print) -> dict:
    """Пишет итоги выдуманной встречи каждым режимом и разбирает их. backend — способ (в тестах — подставной)."""
    modes = list(modes or MODES)
    for m in modes:
        if m not in MODES:
            raise ValueError(f"неизвестный режим итогов {m}: {', '.join(MODES)}")
    m = meeting(words)
    out: dict = {"words": sum(len(u["text"].split()) for u in m["utterances"]), "utterances": len(m["utterances"]), "modes": {}}
    for mode in modes:
        folder = Path(out_dir) / mode / m["session"]
        folder.mkdir(parents=True, exist_ok=True)
        write_json_atomic(folder / f"{m['session']}.json", m)
        one = replace(cfg, summary=replace(cfg.summary, mode=mode, min_words=1, continuity=False))
        t0 = time.monotonic()
        res = minutes.run(folder, one, backend=backend, force=True, log=log)
        if res.get("state") != "done":
            out["modes"][mode] = {"error": res.get("message") or res.get("state")}
            continue
        row = judge((folder / f"{m['session']}_итоги.md").read_text(encoding="utf-8"))
        row.update(seconds=round(time.monotonic() - t0, 1), peak_gb=res.get("peak_gb"), model=res.get("model"),
                   fallback=res.get("fallback"))
        report = read_json(folder / f"{m['session']}.report.debug.json", None) if res.get("mode") == "v2" else None
        if report:
            c = report["counts"]
            row["evidence"] = {**{k: c[k] for k in ("extracted", "verified", "dropped", "who_removed", "when_removed",
                                                    "merged", "revised", "probable_who", "to_check", "items")},
                               "quote_share": round(c["verified"] / c["extracted"], 3) if c["extracted"] else None}
        out["modes"][mode] = row
    _csv(Path(out_dir) / "bench_summary.csv", out)
    return out


def _csv(path: Path, res: dict) -> None:
    cols = ["mode", "found", "facts", "who_ok", "who_of", "when_ok", "when_of", "invented_when", "leaked", "extracted",
            "quote_share", "dropped", "who_removed", "when_removed", "seconds", "peak_gb", "model", "error"]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, cols)
        w.writeheader()
        for mode, r in res["modes"].items():
            e = r.get("evidence") or {}
            w.writerow({"mode": mode, "error": r["error"]} if "error" in r else
                       {"mode": mode, "found": r["found"], "facts": r["facts"], "who_ok": r["who"][0], "who_of": r["who"][1],
                        "when_ok": r["when"][0], "when_of": r["when"][1], "invented_when": len(r["invented_when"]),
                        "leaked": len(r["leaked"]), "seconds": r["seconds"], "peak_gb": r["peak_gb"], "model": r["model"],
                        **{k: e.get(k) for k in ("extracted", "quote_share", "dropped", "who_removed", "when_removed")}})


def report(res: dict) -> str:
    """Таблица для экрана: встреча выдумана, поэтому названия пунктов можно показывать."""
    out = [f"Выдуманная встреча: {res['words']} слов, {res['utterances']} реплик; в ней {len(FACTS)} пунктов и {len(TRAPS)} ловушки.", "",
           f"{'режим':<9}{'найдено':>9}{'кто верно':>11}{'срок верно':>12}{'срок выдуман':>14}{'ловушек':>9}{'время':>8}{'пик':>9}"]
    for mode, r in res["modes"].items():
        if "error" in r:
            out.append(f"{mode:<9}не получилось: {r['error']}")
            continue
        found, peak = f"{r['found']}/{r['facts']}", "—" if r["peak_gb"] is None else f"{r['peak_gb']:.1f} ГБ"
        who, when = "{}/{}".format(*r["who"]), "{}/{}".format(*r["when"])
        out.append(f"{mode:<9}{found:>9}{who:>11}{when:>12}{len(r['invented_when']):>14}"
                   f"{len(r['leaked']):>9}{r['seconds']:>6.0f} с{peak:>9}")
    for mode, r in res["modes"].items():
        if "error" in r:
            continue
        if r["missing"] or r["leaked"] or r["invented_when"]:
            out.append(f"{mode}: не найдено — {', '.join(r['missing']) or 'нет'}; ловушки в решениях и задачах — "
                       f"{', '.join(r['leaked']) or 'нет'}; срок выдуман — {', '.join(r['invented_when']) or 'нет'}")
        e = r.get("evidence")
        if e:
            out.append(f"{mode}: выписано {e['extracted']}, цитата нашлась у {e['verified']} "
                       f"({(e['quote_share'] or 0):.0%}), отброшено {e['dropped']}; исполнитель снят у {e['who_removed']}, срок — у "
                       f"{e['when_removed']}; повторов слито {e['merged']}, пересмотрено {e['revised']}, «вероятно» — "
                       f"{e['probable_who']}, к проверке {e['to_check']}")
        if r.get("fallback"):
            out.append(f"{mode}: режим не сработал, написаны обычные итоги")
    out += ["", "Счёт — по основам слов в строках файла, а не по смыслу: пункт, пересказанный другими словами, считается "
                "ненайденным. Встреча одна и выдуманная: это проверка, что режим работает, а не его точность на ваших встречах."]
    return "\n".join(out)
