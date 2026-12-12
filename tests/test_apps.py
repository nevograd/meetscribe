"""Несколько приложений для встреч: список [apps.<имя>], миграция старой секции [app], выбор приложения
наблюдателем, звук только этого приложения, его название в статусе, стенограмме и списке встреч."""
import json
from datetime import datetime

import pytest

from meetscribe.cli import main
from meetscribe.config import load_config
from meetscribe.config_edit import ConfigEditError, migrate_app_section, set_value, snapshot
from meetscribe.pipeline import Pipeline
from meetscribe.recorder import Recorder, RecorderError
from meetscribe.render import render_txt
from meetscribe.status import read_status, sessions, write_status
from meetscribe.watcher import Watcher

from test_pipeline_e2e import FakeAsr, FakeDiar, setup
from test_watcher import FakeRecorder, win

TWO_APPS = '''[paths]
recordings = "rec"
voices = "voices/voices.json"

[apps.calls]
owner_name = "Созвон"
bundle_id = "ru.example.calls"
exclude_title_regex = "^Созвон$"       # главное окно — не встреча

[apps.standup]
name = "Планёрка"
owner_name = "planerka"
bundle_id = "ru.example.standup"
title_regex = "^Планёрка: "

[watch]
start_after_polls = 2
stop_after_s = 10
min_duration_s = 5
'''


def two(tmp_path, text=TWO_APPS):
    p = tmp_path / "config.toml"
    p.write_text(text, encoding="utf-8")
    return load_config(p)


class Env:
    def __init__(self, cfg):
        self.t = 0.0
        self.wins = []
        self.events = []
        self.rec = FakeRecorder(cfg)
        self.w = Watcher(cfg, lambda: self.wins, self.rec, clock=lambda: self.t,
                         wall=lambda: datetime(2026, 12, 5, 10, 0), log=lambda s: None,
                         event=lambda k, d: self.events.append((k, d)))

    def tick(self, n=1, dt=2.0):
        for _ in range(n):
            self.t += dt
            self.w.tick()


def standup_win(title="Планёрка: понедельник"):
    return win(title, owner="planerka")


# -- настройки: список приложений ---------------------------------------------------------------

def test_apps_are_tables_in_file_order(tmp_path):
    cfg = two(tmp_path)
    assert [(a.key, a.title, a.bundle_id, a.enabled) for a in cfg.apps] == [
        ("calls", "Созвон", "ru.example.calls", True), ("standup", "Планёрка", "ru.example.standup", True)]
    assert cfg.app_by_key("standup").owner_name == "planerka" and cfg.app_by_key("nope") is None
    assert cfg.active_apps == cfg.apps


def test_old_app_section_is_read_as_one_app(tmp_path):
    """Миграция формата: [app] из прежних версий — это приложение main, включённое."""
    cfg = two(tmp_path, '[app]\nowner_name = "Созвон"\nbundle_id = "ru.example.calls"\nmin_width = 400\n')
    (app,) = cfg.apps
    assert (app.key, app.title, app.bundle_id, app.min_width, app.enabled) == ("main", "Созвон", "ru.example.calls", 400, True)
    assert two(tmp_path, '[app]\nowner_name = ""\nbundle_id = ""\n').apps == []       # пустая секция — не приложение
    cfg = two(tmp_path, '[app]\nowner_name = "Созвон"\nbundle_id = "ru.example.calls"\n'
                        '[apps.standup]\nowner_name = "planerka"\nbundle_id = "ru.example.standup"\n')
    assert [a.key for a in cfg.apps] == ["main", "standup"]                           # старая секция идёт первой
    with pytest.raises(ValueError, match="оставьте одну"):
        two(tmp_path, '[app]\nowner_name = "Созвон"\nbundle_id = "x"\n[apps.main]\nowner_name = "y"\nbundle_id = "z"\n')


def test_local_file_overrides_apps_per_key_and_adds_new(tmp_path):
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(TWO_APPS, encoding="utf-8")
    (tmp_path / "config.local.toml").write_text(
        '[apps.standup]\nenabled = false\n[apps.third]\nowner_name = "Третье"\nbundle_id = "ru.example.third"\n',
        encoding="utf-8")
    cfg = load_config(cfg_path)
    assert [a.key for a in cfg.apps] == ["calls", "standup", "third"]
    standup = cfg.app_by_key("standup")
    assert not standup.enabled and standup.bundle_id == "ru.example.standup"          # остальные ключи — из общего файла
    assert [a.key for a in cfg.active_apps] == ["calls", "third"]


def test_app_without_bundle_or_owner_is_not_active(tmp_path):
    cfg = two(tmp_path, TWO_APPS.replace('bundle_id = "ru.example.standup"\n', ""))
    assert [a.key for a in cfg.active_apps] == ["calls"] and not cfg.app_by_key("standup").configured


# -- наблюдатель: встреча в любом включённом приложении, звук — только его ----------------------------

def test_meeting_in_second_app_records_only_its_sound(tmp_path):
    cfg = two(tmp_path)
    e = Env(cfg)
    e.wins = [win("Созвон"), standup_win()]                  # у первого открыто только главное окно
    e.tick(2)
    assert e.w.recording and e.rec.bundles == ["ru.example.standup"] and e.w.current_app == "Планёрка"
    assert read_status(e.w.session_dir)["app"] == "Планёрка"
    assert e.events[-1] == ("recording_started", {"session": "2026-12-05 10.00", "manual": False, "app": "Планёрка"})


def test_meeting_in_first_app_records_its_sound(tmp_path):
    cfg = two(tmp_path)
    e = Env(cfg)
    e.wins = [win("Встреча"), win("Планёрка", owner="planerka")]      # у второго заголовок не подходит под правило
    e.tick(2)
    assert e.rec.bundles == ["ru.example.calls"] and e.w.current_app == "Созвон"


def test_log_names_the_window_taken_for_a_meeting(tmp_path):
    """Ложный старт разбирают по журналу: в нём заголовок, размер и слой окна, сочтённого встречей
    (главное окно и окна других приложений туда не попадают)."""
    cfg = two(tmp_path)
    e = Env(cfg)
    lines = []
    e.w.log = lines.append
    e.wins = [win("Созвон"), win("Чаты (3)", w=1400, h=900, on=False), standup_win()]
    e.tick(2)
    assert e.w.current_app == "Созвон"
    assert "окно встречи: «Чаты (3)» 1400x900, слой 0, скрыто" in lines


def test_manual_stop_logs_the_window_that_held_the_recording(tmp_path):
    """Запись не кончилась сама, и её остановили руками: в журнале — какое окно всё ещё считалось встречей."""
    cfg = two(tmp_path)
    e = Env(cfg)
    lines = []
    e.w.log = lines.append
    e.wins = [win("Созвон"), win("Встреча"), win("Подсказка", w=450, h=1440, on=False)]
    e.tick(2)
    e.wins = [win("Созвон"), win("Подсказка", w=450, h=1440, on=False)]
    e.tick(20)
    assert e.w.recording
    e.w.command("stop")
    e.tick()
    assert not e.w.recording
    assert "окно встречи ещё на месте: «Подсказка» 450x1440, слой 0, скрыто" in lines


def test_disabled_app_does_not_start_recording(tmp_path):
    cfg = two(tmp_path)
    cfg.app_by_key("standup").enabled = False
    e = Env(cfg)
    e.wins = [standup_win()]
    e.tick(5)
    assert not e.w.recording and e.w.problem is None         # выключено — не ошибка, просто не пишем
    cfg.app_by_key("standup").enabled = True
    e.tick(2)
    assert e.w.recording and e.rec.bundles == ["ru.example.standup"]


def test_polls_before_start_do_not_add_up_across_apps(tmp_path):
    cfg = two(tmp_path)
    e = Env(cfg)
    e.wins = [win("Встреча")]
    e.tick()
    e.wins = [standup_win()]
    e.tick()
    assert not e.w.recording                                 # по одному опросу в каждом приложении — мало
    e.tick()
    assert e.w.recording and e.rec.bundles == ["ru.example.standup"]


def test_other_apps_meeting_does_not_keep_recording_alive(tmp_path):
    """Встреча в первом приложении кончилась, во втором идёт: первая запись закрывается, вторая начинается отдельно."""
    cfg = two(tmp_path)
    e = Env(cfg)
    e.wins = [win("Встреча")]
    e.tick(2)
    first = e.w.session_dir
    e.wins = [win("Встреча"), standup_win()]                 # обе сразу — пишется та, что уже идёт
    e.tick(3)
    assert e.w.session_dir == first and e.rec.bundles == ["ru.example.calls"]
    e.wins = [standup_win()]
    e.tick(4)
    assert e.w.session_dir == first                          # 8 с < stop_after_s
    e.tick(2)
    assert not e.w.recording and read_status(first)["state"] == "recorded" and read_status(first)["app"] == "Созвон"
    e.tick(2)
    assert e.w.recording and e.rec.bundles == ["ru.example.calls", "ru.example.standup"]
    assert e.w.session_dir != first and read_status(e.w.session_dir)["app"] == "Планёрка"


def test_restart_after_recorder_crash_keeps_the_app(tmp_path):
    cfg = two(tmp_path)
    e = Env(cfg)
    e.wins = [win("Созвон"), standup_win()]
    e.tick(2)
    e.rec.crash()
    e.tick()
    assert e.w.recording and e.rec.bundles == ["ru.example.standup"] * 2


def test_manual_record_picks_running_app_else_first_enabled(tmp_path):
    cfg = two(tmp_path)
    e = Env(cfg)
    e.wins = [win("Планёрка", owner="planerka")]             # запущено только второе, встречи в нём нет
    e.w.command("record-now")
    e.tick()
    assert e.w.recording and e.rec.bundles == ["ru.example.standup"] and e.w.current_app == "Планёрка"
    e.w.command("stop")
    e.tick()
    e.wins = []                                              # ничего не запущено — первое включённое
    e.tick(6)
    e.w.command("record-now")
    e.tick()
    assert e.rec.bundles == ["ru.example.standup", "ru.example.calls"]


def test_manual_record_without_any_enabled_app_reports_problem(tmp_path):
    cfg = two(tmp_path)
    for a in cfg.apps:
        a.enabled = False
    e = Env(cfg)
    e.w.command("record-now")
    e.tick()
    assert not e.w.recording and not e.rec.started and "приложения для встреч" in e.w.problem


def test_recorder_refuses_to_start_without_bundle_id(cfg):
    with pytest.raises(RecorderError, match="bundle_id"):
        Recorder(cfg).start("S1", "")


# -- название приложения: статус, стенограмма, список -----------------------------------------------

def test_app_survives_status_changes_and_shows_in_list(cfg, capsys):
    sd = cfg.recordings_dir / "2026-12-05_1000"
    write_status(sd, "recording", "идёт запись", app="Планёрка", recorder_pid=1)
    write_status(sd, "recorded", "окно встречи закрыто", duration_s=60.0)
    write_status(sd, "running", "распознаю", progress=0.3)
    assert read_status(sd)["app"] == "Планёрка" and "recorder_pid" not in read_status(sd)
    old = cfg.recordings_dir / "2026-12-04_0900"
    write_status(old, "done", "ok")                           # записана до этой версии — приложение неизвестно
    assert [(s["session"], s["app"]) for s in sessions(cfg.recordings_dir)] == [
        ("2026-12-05_1000", "Планёрка"), ("2026-12-04_0900", None)]
    c = ["--config", str(cfg.root / "config.toml")]
    assert main(c + ["list"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == ["2026-12-04_0900\tdone\t-\tok", "2026-12-05_1000\trunning\tПланёрка\tраспознаю"]


def test_meeting_file_and_transcript_name_the_app(cfg):
    sd = setup(cfg)
    write_status(sd, "recorded", "окно встречи закрыто", app="Планёрка")
    meeting = Pipeline(cfg, asr=FakeAsr(), diarizer=FakeDiar(), log=lambda s: None).process(sd)
    assert meeting["app"] == "Планёрка" and meeting["version"] == 2
    txt = (sd / f"{sd.name}.txt").read_text(encoding="utf-8")
    assert txt.splitlines()[2] == "# Приложение: Планёрка"
    assert read_status(sd)["state"] == "done" and read_status(sd)["app"] == "Планёрка"


def test_old_meeting_file_without_app_renders_as_before(cfg):
    sd = setup(cfg)
    meeting = Pipeline(cfg, asr=FakeAsr(), diarizer=FakeDiar(), log=lambda s: None).process(sd)
    assert meeting["app"] is None and "Приложение" not in (sd / f"{sd.name}.txt").read_text(encoding="utf-8")
    v1 = {k: v for k, v in meeting.items() if k != "app"} | {"version": 1}        # файл прежнего формата
    assert "Приложение" not in render_txt(v1) and render_txt(v1) == render_txt(meeting)


# -- выключатель из настроек и перенос старой секции в файле ---------------------------------------------

def test_toggle_goes_to_local_file_and_keeps_main_untouched(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(TWO_APPS, encoding="utf-8")
    set_value(p, "apps.standup.enabled", False)
    assert p.read_text(encoding="utf-8") == TWO_APPS
    local = (tmp_path / "config.local.toml").read_text(encoding="utf-8")
    assert "[apps.standup]\nenabled = false\n" in local
    cfg = load_config(p)
    assert [a.key for a in cfg.active_apps] == ["calls"]
    snap = snapshot(p)
    assert [(a["key"], a["name"], a["enabled"]) for a in snap["values"]["apps"]] == [
        ("calls", "Созвон", True), ("standup", "Планёрка", False)]
    assert {"apps.calls.enabled", "apps.standup.enabled"} <= set(snap["editable"])
    set_value(p, "apps.standup.enabled", True)               # повторная правка меняет ту же строку
    local = (tmp_path / "config.local.toml").read_text(encoding="utf-8")
    assert local.count("[apps.standup]") == 1 and "enabled = true" in local and load_config(p).app_by_key("standup").enabled


def test_toggle_rejects_unknown_app_and_non_bool(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(TWO_APPS, encoding="utf-8")
    with pytest.raises(ConfigEditError, match="нет"):
        set_value(p, "apps.zzz.enabled", False)
    with pytest.raises(ConfigEditError):
        set_value(p, "apps.calls.enabled", "да")
    with pytest.raises(ConfigEditError):
        set_value(p, "apps.calls.owner_name", "Другое")      # правило и bundle ID — только руками
    assert not (tmp_path / "config.local.toml").exists()


OLD_LOCAL = '''# Личные настройки
[speakers]
self_name = "Андрей"

[app]
# главное окно называется так же, как приложение
owner_name          = "Созвон"         # как в списке окон
bundle_id           = "ru.example.calls"
exclude_title_regex = "^Созвон$"
'''


def test_migrate_renames_old_section_and_keeps_comments(tmp_path):
    local = tmp_path / "config.local.toml"
    local.write_text(OLD_LOCAL, encoding="utf-8")
    assert migrate_app_section(local) is True
    assert local.read_text(encoding="utf-8") == OLD_LOCAL.replace("[app]", "[apps.main]")
    assert migrate_app_section(local) is False               # второй раз переносить нечего
    empty = tmp_path / "empty.toml"
    empty.write_text('[app]\nowner_name = ""\nbundle_id = ""\n', encoding="utf-8")
    assert migrate_app_section(empty) is False and "[app]" in empty.read_text(encoding="utf-8")
    assert migrate_app_section(tmp_path / "missing.toml") is False


def test_toggle_on_old_format_migrates_the_file_first(tmp_path, capsys):
    """Личный файл прежнего формата: выключатель сначала переводит [app] в [apps.main], потом пишет enabled."""
    p = tmp_path / "config.toml"
    p.write_text('[paths]\nrecordings = "rec"\n', encoding="utf-8")
    local = tmp_path / "config.local.toml"
    local.write_text(OLD_LOCAL, encoding="utf-8")
    assert [a.key for a in load_config(p).apps] == ["main"]                       # до правки читается как есть
    assert main(["--config", str(p), "config", "set", "apps.main.enabled", "false"]) == 0
    snap = json.loads(capsys.readouterr().out)
    assert snap["values"]["apps"] == [{
        "key": "main", "name": "Созвон", "owner_name": "Созвон", "bundle_id": "ru.example.calls", "title_regex": "",
        "exclude_title_regex": "^Созвон$", "min_width": 300, "min_height": 200, "layer": 0, "require_on_screen": False,
        "enabled": False, "configured": True}]
    text = local.read_text(encoding="utf-8")
    assert "[app]" not in text and "[apps.main]\nenabled = false\n# главное окно называется так же" in text
    assert 'owner_name          = "Созвон"         # как в списке окон' in text and text.startswith("# Личные настройки\n")
    assert load_config(p).active_apps == []
