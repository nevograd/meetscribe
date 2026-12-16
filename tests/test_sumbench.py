"""Бенчмарк итогов: встреча с известными пунктами собирается одинаково, разбор файла считает найденное и лишнее."""
import csv
import json
import re

import pytest

from meetscribe import sumbench
from meetscribe import minutes_v2 as v2
from meetscribe.cli import main
from meetscribe.config import load_config


class Writer:
    """Подставная модель: выписывает известные пункты, которые есть в показанной части, и две выдумки."""
    name, model_id, max_chars, whole = "cloud", "proverka", 100_000, True
    when = {"расчёт": "до пятницы", "договор": "двадцатого марта", "песни": "к понедельнику", "пианино": "к двадцатому марта"}

    def generate(self, system, user, max_tokens=0):
        if system is v2.EXTRACT_SYSTEM:
            out = []
            for _, lines, f in sumbench.FACTS:
                who, text = lines[0]
                if text not in user:
                    continue
                stamp = re.search(r"\[[\d:]+\](?=[^\n]*" + re.escape(text[:30]) + ")", user).group()
                out.append({"type": f["type"], "text": text, "who": who, "when": self.when.get(f["id"]),
                            "quote": " ".join(text.split()[:14]), "line": stamp})
            return json.dumps(out + [{"type": "decision", "text": "Покупаем слона", "who": None, "when": None,
                                      "quote": "решили купить слона и больше не обсуждать этот вопрос", "line": "[00:01]"}], ensure_ascii=False)
        if system is v2.WRITE_SYSTEM:
            return json.dumps({"title": "Концерт", "summary": "Обсудили концерт.", "topics": [], "items": []}, ensure_ascii=False)
        return ("## Кратко\nО концерте.\n\n## Решения\n- Репетиции раз в неделю\n- Покупаем слона\n\n## Задачи\n"
                "| Кто | Что | Срок |\n|---|---|---|\n| Мария | Расчёт костюмов | до пятницы |\n| Пётр | Проверить пианино | до среды |")


def test_meeting_is_always_the_same_and_holds_every_fact():
    m = sumbench.meeting(1500)
    assert m == sumbench.meeting(1500) and 1400 < sum(len(u["text"].split()) for u in m["utterances"]) < 1800
    texts = [u["text"] for u in m["utterances"]]
    for _, lines, _ in sumbench.FACTS + sumbench.TRAPS:
        assert all(t in texts for _, t in lines)
    assert not any("{" in t for t in texts) and [u["start"] for u in m["utterances"]] == sorted(u["start"] for u in m["utterances"])


def test_judge_counts_found_and_extra():
    md = ("# Итоги\n## Кратко\nслон, афиша\n## Принятые решения\n- Репетиции проводим один раз в неделю [10:00]\n"
          "- Офис рядом с залом не открываем\n- Покупаем слона\n## Задачи и сроки\n| Кто | Что | Срок |\n|---|---|---|\n"
          "| Мария | Расчёт стоимости костюмов [01:00] | до пятницы |\n| Иван | Список песен | не назван |\n"
          "| вероятно Пётр | Проверить пианино [05:10] | к среде |\n## Что проверить по аудиозаписи\n- афиша")
    r = sumbench.judge(md)
    assert r["found"] == 5 and "афиша" in r["missing"] and "мастерская" in r["missing"]
    assert r["who"] == [2, 3] and r["when"] == [1, 2] and r["invented_when"] == ["пианино"]
    assert r["leaked"] == ["слон"]                                     # отказ от офиса — не ловушка, а верное решение


def test_both_modes_are_measured(tmp_path, capsys):
    (tmp_path / "config.toml").write_text('[paths]\nrecordings = "rec"\nvoices = "voices.json"\n[queue]\nmax_wait_min = 0\n', encoding="utf-8")
    pytest.importorskip("rapidfuzz")
    cfg = load_config(tmp_path / "config.toml")
    res = sumbench.run(cfg, tmp_path / "out", backend=Writer(), words=1500, log=lambda m: None)
    classic, checked = res["modes"]["classic"], res["modes"]["v2"]
    assert classic["leaked"] == ["слон"] and classic["invented_when"] == ["пианино"] and classic["found"] == 4
    assert checked["leaked"] == [] and checked["invented_when"] == [] and checked["missing"] == []
    e = checked["evidence"]
    assert e["dropped"] >= 1 and e["when_removed"] == 1 and e["quote_share"] < 1 and e["probable_who"] >= 1
    text = sumbench.report(res)
    assert "11/11" in text and "выдуманная" in text and "ловушки" in text
    rows = list(csv.DictReader(open(tmp_path / "out" / "bench_summary.csv", encoding="utf-8")))
    assert [r["mode"] for r in rows] == ["classic", "v2"] and rows[1]["when_removed"] == "1"
    assert main(["--config", str(tmp_path / "config.toml"), "bench-summary", "--modes", "новый"]) == 1
    assert "неизвестный режим" in capsys.readouterr().err
