"""Имя папки встречи «дата время — тема»: разбор, календарь, переименование, тема из итогов."""
import json
import unicodedata
from datetime import datetime

import pytest

from meetscribe import minutes, titles
from meetscribe.cli import main
from meetscribe.daemon import retitle
from meetscribe.status import SUMMARY_STATE, sessions, summary_path, write_status
from meetscribe.util import read_json, write_json_atomic

from test_app_engine import Env
from test_minutes import ANSWER, FakeBackend, meeting
from test_watcher import win

OLD = "2026-12-03_1530"


def calendar(cfg, events, access="full", lo="2026-12-01T00:00:00+03:00", hi="2026-12-06T00:00:00+03:00"):
    write_json_atomic(cfg.recordings_dir / titles.CALENDAR_FILE,
                      {"access": access, "from": lo, "to": hi, "updated_at": lo, "events": events})


def ev(title, start, end, **flags):
    return {"title": title, "start": f"2026-12-04T{start}:00+03:00", "end": f"2026-12-04T{end}:00+03:00", **flags}


def done_meeting(cfg, name=OLD, summary=True):
    sd = cfg.recordings_dir / name
    sd.mkdir(parents=True)
    write_json_atomic(sd / f"{name}.json", {**meeting(), "session": name})
    (sd / f"{name}.txt").write_text("старый текст\n", encoding="utf-8")
    (sd / f"{name}.mp3").write_bytes(b"mp3")
    (sd / "mic.wav").write_bytes(b"wav")
    write_status(sd, "done", "4 реплик", app="Созвон")
    if summary:
        summary_path(sd).write_text(f"# Итоги\n\n## Кратко\nО поставке.\n\n---\n_по стенограмме {name}.txt._\n",
                                    encoding="utf-8")
    return sd


# -- разбор имени -------------------------------------------------------------------------------------

def test_names_of_both_kinds_are_read():
    assert titles.session_time("2026-12-08 11.02 — Планёрка по Mango") == datetime(2026, 12, 8, 11, 2)
    assert titles.session_time("2026-12-08_1102") == datetime(2026, 12, 8, 11, 2)
    assert titles.session_time("2026-12-08_1102_2") == datetime(2026, 12, 8, 11, 2)
    assert titles.session_time("2026-12-08 11.02 (2)") == datetime(2026, 12, 8, 11, 2)
    assert titles.session_time("2026-13-08 11.02") is None and titles.session_time("_test") is None
    assert titles.stamp("2026-12-08_1102_2") == "2026-12-08 11.02"
    assert titles.title_of("2026-12-08 11.02 — Планёрка по Mango (2)") == "Планёрка по Mango"
    assert titles.title_of("2026-12-08 11.02") == "" and titles.title_of("2026-12-08_1102") == ""


def test_title_is_safe_for_a_folder_name():
    assert titles.clean_title("  «Планёрка: Mango/Pelican»\n ") == "Планёрка Mango Pelican"
    assert titles.clean_title('.скрытая "тема"?') == "скрытая тема"
    assert titles.clean_title("**Поставка апельсинов.**") == "Поставка апельсинов"
    long = titles.clean_title("слово " * 30)
    assert len(long) <= titles.TITLE_MAX + 1 and long.endswith("…") and "  " not in long
    nfd = unicodedata.normalize("NFD", "Разбор йогурта")
    assert titles.clean_title(nfd) == "Разбор йогурта"                     # «й» одним знаком
    assert titles.clean_title(None) == "" and titles.clean_title("«»") == ""


def test_new_name_is_unique(cfg):
    when = datetime(2026, 12, 4, 11, 0)
    assert titles.new_session_name(cfg.recordings_dir, when) == "2026-12-04 11.00"
    assert titles.new_session_name(cfg.recordings_dir, when, "Планёрка") == "2026-12-04 11.00 — Планёрка"
    (cfg.recordings_dir / "2026-12-04 11.00 — Планёрка").mkdir(parents=True)
    assert titles.new_session_name(cfg.recordings_dir, when, "Планёрка") == "2026-12-04 11.00 — Планёрка (2)"


# -- календарь ----------------------------------------------------------------------------------------

def test_calendar_event_that_is_going_on_gives_the_title(cfg):
    at = datetime(2026, 12, 4, 11, 0)
    calendar(cfg, [
        ev("Обед", "10:00", "11:00"),                                    # кончилось ровно к началу записи
        ev("Отклонённая", "10:55", "12:00", declined=True),
        ev("Отменённая", "10:55", "12:00", canceled=True),
        ev("Весь день", "00:00", "23:59", all_day=True),
        ev("Разбор Pelican", "10:30", "12:00"),
        ev("Планёрка по Mango", "11:05", "11:30"),                       # начнётся через 5 минут — ближе всех
        ev("Позже", "11:20", "12:00"),
    ])
    assert titles.calendar_title(cfg.recordings_dir, at) == "Планёрка по Mango"
    assert titles.calendar_title(cfg.recordings_dir, datetime(2026, 12, 4, 11, 40)) == "Позже"
    assert titles.calendar_title(cfg.recordings_dir, datetime(2026, 12, 4, 13, 0)) == ""          # событий нет
    assert titles.calendar_title(cfg.recordings_dir, datetime(2026, 12, 10, 11, 0)) == ""         # снимок не покрывает


def test_long_background_event_is_not_a_meeting(cfg):
    calendar(cfg, [ev("Учебный день", "08:40", "16:15"), ev("Разбор Pelican", "14:00", "15:00")])
    assert titles.calendar_title(cfg.recordings_dir, datetime(2026, 12, 4, 12, 54)) == ""          # своего события нет
    assert titles.calendar_title(cfg.recordings_dir, datetime(2026, 12, 4, 14, 1)) == "Разбор Pelican"
    assert titles.calendar_title(cfg.recordings_dir, datetime(2026, 12, 4, 8, 50)) == "Учебный день"  # началась с ним


def test_no_calendar_access_or_broken_snapshot_gives_nothing(cfg):
    at = datetime(2026, 12, 4, 11, 0)
    assert titles.calendar_title(cfg.recordings_dir, at) == ""                                    # файла нет
    calendar(cfg, [ev("Планёрка", "11:00", "12:00")], access="denied")
    assert titles.calendar_title(cfg.recordings_dir, at) == ""
    (cfg.recordings_dir / titles.CALENDAR_FILE).write_text("{не json", encoding="utf-8")
    assert titles.calendar_title(cfg.recordings_dir, at) == ""
    calendar(cfg, [{"title": "Без времени"}, "мусор", ev("Планёрка", "11:00", "12:00")])
    assert titles.calendar_title(cfg.recordings_dir, at) == "Планёрка"


def test_recording_folder_gets_the_calendar_title_at_start(cfg):
    calendar(cfg, [ev("Планёрка по Mango", "10:58", "12:00")])
    e = Env(cfg)
    e.wins = [win()]
    e.tick(2)
    assert e.rec.started == ["2026-12-04 11.00 — Планёрка по Mango"]
    assert e.events[-1][1]["session"] == "2026-12-04 11.00 — Планёрка по Mango"


def test_recording_without_calendar_is_named_by_date_and_time(cfg):
    e = Env(cfg)
    e.wins = [win()]
    e.tick(2)
    assert e.rec.started == ["2026-12-04 11.00"]


# -- переименование ------------------------------------------------------------------------------------

def test_rename_moves_files_and_keeps_the_meeting_consistent(cfg):
    sd = done_meeting(cfg)
    new = titles.rename(cfg.recordings_dir, OLD, "Поставка апельсинов")
    assert new == "2026-12-03 15.30 — Поставка апельсинов"
    nd = cfg.recordings_dir / new
    assert not sd.exists() and nd.is_dir()
    assert sorted(p.name for p in nd.iterdir()) == sorted(
        [f"{new}.json", f"{new}.txt", f"{new}.mp3", f"{new}_итоги.md", "mic.wav", "status.json"])
    assert read_json(nd / f"{new}.json")["session"] == new
    assert (nd / f"{new}.txt").read_text(encoding="utf-8").startswith(f"# Встреча {new}\n")   # перерисована
    assert f"по стенограмме {new}.txt" in (nd / f"{new}_итоги.md").read_text(encoding="utf-8")
    # старое имя ведёт к встрече: окно «Кто это?», открытое до переименования, продолжит работать
    assert titles.resolve(cfg.recordings_dir, OLD) == new
    assert [s["session"] for s in sessions(cfg.recordings_dir)] == [new]
    # повторное переименование сжимает цепочку
    newer = titles.rename(cfg.recordings_dir, new, "Поставка груш")
    assert titles.resolve(cfg.recordings_dir, OLD) == newer
    assert read_json(cfg.recordings_dir / titles.RENAMED_FILE) == {OLD: newer, new: newer}


def test_rename_without_title_only_converts_old_names(cfg):
    done_meeting(cfg, summary=False)
    assert titles.rename(cfg.recordings_dir, OLD) == "2026-12-03 15.30"
    assert titles.rename(cfg.recordings_dir, "2026-12-03 15.30") == "2026-12-03 15.30"           # менять нечего
    titled = titles.rename(cfg.recordings_dir, "2026-12-03 15.30", "Тема")
    assert titles.rename(cfg.recordings_dir, titled) == titled                                  # тема остаётся
    assert titles.rename(cfg.recordings_dir, titled, "") == "2026-12-03 15.30"                  # убрать тему


def test_rename_refuses_busy_or_foreign_folders_and_avoids_clashes(cfg):
    sd = done_meeting(cfg)
    write_status(sd, "running", "распознаю")
    with pytest.raises(titles.RenameError, match="обрабатывается"):
        titles.rename(cfg.recordings_dir, OLD, "Тема")
    write_status(sd, "done", "ok")
    minutes.set_state(sd, "running", "пишу итоги")
    with pytest.raises(titles.RenameError, match="итоги"):
        titles.rename(cfg.recordings_dir, OLD, "Тема")
    minutes.set_state(sd, "done", "")
    for bad in ("../x", "_test", "нет-такой"):
        with pytest.raises(titles.RenameError):
            titles.rename(cfg.recordings_dir, bad, "Тема")
    (cfg.recordings_dir / "просто папка").mkdir()
    with pytest.raises(titles.RenameError, match="дату"):
        titles.rename(cfg.recordings_dir, "просто папка", "Тема")
    (cfg.recordings_dir / "2026-12-03 15.30 — Тема").mkdir()                    # такое имя уже занято
    assert titles.rename(cfg.recordings_dir, OLD, "Тема") == "2026-12-03 15.30 — Тема (2)"


def test_commands_find_a_renamed_meeting_by_its_old_name(cfg, capsys):
    done_meeting(cfg)
    new = titles.rename(cfg.recordings_dir, OLD, "Тема")
    c = ["--config", str(cfg.root / "config.toml")]
    assert main(c + ["render", OLD]) == 0
    assert main(c + ["summary", OLD, "--request"]) == 0
    assert (cfg.recordings_dir / new / minutes.SUMMARY_MARKER).exists()
    nfd = unicodedata.normalize("NFD", new)                       # имя из приложения приходит разложенным
    assert main(c + ["render", nfd]) == 0


# -- тема из итогов ------------------------------------------------------------------------------------

def test_model_title_is_taken_from_the_answer():
    assert minutes.extract_title("Название: Поставка апельсинов\n\n## Кратко\nтекст") == "Поставка апельсинов"
    assert minutes.extract_title("<think>…</think>**Название:** «Разбор Pelican».\n## Кратко\n") == "Разбор Pelican"
    assert minutes.extract_title(ANSWER) == ""
    assert minutes.extract_title("## Кратко\nНазвание: не то, что после разделов") == ""
    assert "Название:" in minutes.SYSTEM


def test_summary_keeps_the_model_title_and_shows_it(cfg):
    sd = done_meeting(cfg, summary=False)
    res = minutes.run(sd, cfg, FakeBackend("Название: Поставка апельсинов\n\n" + ANSWER.split("\n\n", 1)[1]))
    assert res["state"] == "done" and res["title"] == "Поставка апельсинов"
    assert read_json(sd / SUMMARY_STATE)["title"] == "Поставка апельсинов"
    text = summary_path(sd).read_text(encoding="utf-8")
    assert "\nТема: Поставка апельсинов.\nУчастники:" in text and "Название:" not in text


def test_calendar_title_in_the_folder_name_wins_in_the_summary_header(cfg):
    name = "2026-12-03 15.30 — Планёрка по Mango"
    sd = done_meeting(cfg, name, summary=False)
    minutes.write(sd, cfg, FakeBackend("Название: Что-то другое\n\n" + ANSWER))
    assert "\nТема: Планёрка по Mango.\n" in summary_path(sd).read_text(encoding="utf-8")


def test_engine_renames_after_summary_or_by_calendar(cfg):
    logs = []
    sd = done_meeting(cfg, "2026-12-04 11.00")
    assert retitle(cfg.recordings_dir, sd, 10, logs.append) == sd             # темы нигде нет — не трогаем
    minutes.set_state(sd, "done", "", title="Поставка апельсинов")
    nd = retitle(cfg.recordings_dir, sd, 10, logs.append)
    assert nd.name == "2026-12-04 11.00 — Поставка апельсинов" and nd.is_dir()
    assert "тема из итогов" in logs[-1]
    assert retitle(cfg.recordings_dir, nd, 10, logs.append) == nd             # тема уже есть

    sd2 = done_meeting(cfg, "2026-12-04 15.00")
    minutes.set_state(sd2, "done", "", title="Из итогов")
    write_json_atomic(cfg.recordings_dir / titles.CALENDAR_FILE, {
        "access": "full", "from": "2026-12-04T00:00:00+03:00", "to": "2026-12-05T00:00:00+03:00",
        "events": [ev("Из календаря", "15:00", "16:00")]})
    assert retitle(cfg.recordings_dir, sd2, 10, logs.append).name == "2026-12-04 15.00 — Из календаря"

    sd3 = done_meeting(cfg, "2026-12-04 17.00")
    minutes.set_state(sd3, "done", "", title="Тема")
    write_status(sd3, "running", "распознаю заново")
    assert retitle(cfg.recordings_dir, sd3, 10, logs.append) == sd3           # занята — остаётся как есть
    assert "не переименовал" in logs[-1]


def test_title_for_an_old_summary_sends_only_the_brief_and_topics(cfg):
    sd = done_meeting(cfg, summary=False)
    summary_path(sd).write_text("# Итоги\n\n" + ANSWER.split("\n\n", 1)[1] + "\n", encoding="utf-8")
    be = FakeBackend("Название: Поставка апельсинов")
    assert minutes.title_from_summary(sd, be) == "Поставка апельсинов"
    (system, user), = be.calls
    assert system is minutes.TITLE_SYSTEM
    assert "Обсудили поставку апельсинов" in user and "- Поставка" in user
    assert "| пятница |" not in user and "Берём две тонны" not in user          # задачи и решения не уходят
    assert minutes.title_from_summary(cfg.recordings_dir / "нет", be) == ""


def test_retitle_command(cfg, capsys, monkeypatch):
    a = done_meeting(cfg, "2026-12-03_1530")
    minutes.set_state(a, "done", "", title="Поставка апельсинов")
    done_meeting(cfg, "2026-12-03_1600", summary=False)
    c = cfg.recordings_dir / "2026-12-03_1700"
    done_meeting(cfg, "2026-12-03_1700")
    minutes.set_state(c, "done", "")                                            # итоги старые — названия нет
    conf = ["--config", str(cfg.root / "config.toml")]

    assert main(conf + ["retitle", "--all", "--dry-run", "--json"]) == 0
    plan = {s["session"]: s.get("new") for s in json.loads(capsys.readouterr().out)["sessions"]}
    assert plan == {"2026-12-03_1530": "2026-12-03 15.30 — Поставка апельсинов",
                    "2026-12-03_1600": "2026-12-03 16.00", "2026-12-03_1700": "2026-12-03 17.00"}
    assert (cfg.recordings_dir / "2026-12-03_1530").is_dir()                   # пробный прогон ничего не менял

    be = FakeBackend("Название: Разбор Pelican")
    monkeypatch.setattr(minutes, "get_backend", lambda cfg, name: be)
    assert main(conf + ["retitle", "--all", "--ask-model"]) == 0
    out = capsys.readouterr().out
    assert "2026-12-03_1700 -> 2026-12-03 17.00 — Разбор Pelican (summary)" in out
    assert len(be.calls) == 1                                                  # только у встречи без названия, но с итогами
    assert read_json(cfg.recordings_dir / "2026-12-03 17.00 — Разбор Pelican" / SUMMARY_STATE)["title"] == "Разбор Pelican"
    assert sorted(p.name for p in cfg.recordings_dir.iterdir() if not p.name.startswith(".")) == [
        "2026-12-03 15.30 — Поставка апельсинов", "2026-12-03 16.00", "2026-12-03 17.00 — Разбор Pelican"]

    assert main(conf + ["retitle", "2026-12-03 16.00", "--title", "Своя тема"]) == 0
    assert (cfg.recordings_dir / "2026-12-03 16.00 — Своя тема").is_dir()
    assert main(conf + ["retitle"]) == 2


def test_sessions_are_listed_by_time_whatever_the_name(cfg):
    for name in ("2026-12-03_1530", "2026-12-03 16.00 — Поздняя", "2026-12-03 09.00 — Ранняя", "2026-12-04_0900"):
        write_status(cfg.recordings_dir / name, "done", "ok")
    assert [s["session"] for s in sessions(cfg.recordings_dir)] == [
        "2026-12-04_0900", "2026-12-03 16.00 — Поздняя", "2026-12-03_1530", "2026-12-03 09.00 — Ранняя"]
