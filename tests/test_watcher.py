from datetime import datetime
from pathlib import Path

from meetscribe.status import read_status
from meetscribe.watcher import Watcher
from meetscribe.windows import WinInfo, diff_windows, window_matches


def win(title="Встреча", owner="Созвон", w=900, h=700, layer=0, on=True):
    return WinInfo(owner, title, w, h, layer, 1, on)


class FakeRecorder:
    def __init__(self, cfg):
        self.cfg = cfg
        self._alive = False
        self.returncode = None
        self.started: list[str] = []
        self.bundles: list[str] = []          # чей звук просили писать — по одному на каждый старт
        self.fail_start = False

    def start(self, name, bundle_id):
        if self.fail_start:
            raise RuntimeError("нет разрешения")
        self.started.append(name)
        self.bundles.append(bundle_id)
        self._alive = True
        self.returncode = None
        d = self.cfg.recordings_dir / name
        d.mkdir(parents=True, exist_ok=True)
        return d

    def alive(self):
        return self._alive

    def stop(self, timeout=None):
        self.stop_timeouts = getattr(self, "stop_timeouts", []) + [timeout]
        self._alive = False
        self.returncode = 0
        return 0

    def crash(self):
        self._alive = False
        self.returncode = 1


class Env:
    def __init__(self, cfg):
        self.t = 0.0
        self.wins = []
        self.notes = []
        self.rec = FakeRecorder(cfg)
        self.w = Watcher(cfg, lambda: self.wins, self.rec, clock=lambda: self.t,
                         wall=lambda: datetime(2026, 12, 3, 15, 30), notify=lambda a, b: self.notes.append((a, b)),
                         log=lambda s: None)

    def tick(self, dt=2.0):
        self.t += dt
        self.w.tick()


def test_window_rule(cfg):
    app = cfg.apps[0]
    assert window_matches(win(), app)
    assert not window_matches(win(owner="Safari"), app)
    assert not window_matches(win(w=100), app)
    assert not window_matches(win(layer=25), app)
    assert not window_matches(win(""), app) and not window_matches(win("  "), app)   # служебное окно без заголовка
    assert window_matches(win(""), app, need_title=False)
    app.title_regex = "встреча|звонок"
    assert window_matches(win("Звонок с Иваном"), app)
    assert not window_matches(win("Главная"), app)
    app.exclude_title_regex = "демо"
    assert not window_matches(win("Встреча демо"), app)
    app.require_on_screen = True
    assert not window_matches(win(on=False), app)


def test_diff_windows():
    before = [win("Главная")]
    after = [win("Главная"), win("Звонок"), win("x", owner="Safari")]
    assert [w.title for w in diff_windows(before, after, "Созвон")] == ["Звонок"]


def test_start_needs_debounce_then_stop_after_grace(cfg):
    e = Env(cfg)
    e.wins = [win()]
    e.tick()
    assert not e.w.recording                       # 1 опрос из 2
    e.tick()
    assert e.w.recording and e.rec.started == ["2026-12-03 15.30"]
    e.wins = []
    for _ in range(4):                              # 8 c < 10 c
        e.tick()
    assert e.w.recording
    e.tick(); e.tick()                              # >= 10 c
    assert not e.w.recording
    st = read_status(cfg.recordings_dir / "2026-12-03 15.30")
    assert st["state"] == "discarded" or st["state"] == "recorded"


def test_long_meeting_marked_recorded(cfg):
    e = Env(cfg)
    e.wins = [win()]
    e.tick(); e.tick()
    for _ in range(10):
        e.tick()
    e.wins = []
    for _ in range(6):
        e.tick()
    st = read_status(cfg.recordings_dir / "2026-12-03 15.30")
    assert st["state"] == "recorded" and st["duration_s"] >= 5


def test_short_recording_discarded(cfg):
    cfg.watch.min_duration_s = 100
    e = Env(cfg)
    e.wins = [win()]
    e.tick(); e.tick()
    e.wins = []
    for _ in range(6):
        e.tick()
    assert read_status(cfg.recordings_dir / "2026-12-03 15.30")["state"] == "discarded"


def test_flicker_does_not_start(cfg):
    e = Env(cfg)
    for present in (True, False, True, False):
        e.wins = [win()] if present else []
        e.tick()
    assert not e.w.recording and not e.rec.started


def test_start_failure_cooldown(cfg):
    e = Env(cfg)
    e.rec.fail_start = True
    e.wins = [win()]
    e.tick(); e.tick()
    assert not e.w.recording and e.notes
    e.rec.fail_start = False
    e.tick(); e.tick()                              # ещё в паузе 30 c
    assert not e.w.recording
    for _ in range(20):
        e.tick()
    assert e.w.recording


def test_recorder_crash_restarts_while_window_present(cfg):
    e = Env(cfg)
    e.wins = [win()]
    e.tick(); e.tick()
    first = e.w.current_session
    e.rec.crash()
    e.tick()
    assert e.w.recording and len(e.rec.started) == 2
    assert any("прервалась" in n[0] for n in e.notes)
    assert first is not None


def test_window_list_error_does_not_crash(cfg):
    e = Env(cfg)
    def boom():
        raise RuntimeError("нет разрешения")
    e.w.list_windows = boom
    e.tick(); e.tick()
    assert len(e.notes) == 1                         # уведомление один раз
    assert not e.w.recording



# ---- зависание захвата: рекордер жив, а файлы дорожек не растут -------------------------------------------

class HangEnv(Env):
    """Наблюдатель с подставными размерами дорожек: self.sizes растёт, пока self.growing[track] истинно."""

    def __init__(self, cfg):
        super().__init__(cfg)
        self.sizes = {"mic": 0, "system": 0}
        self.growing = {"mic": True, "system": True}
        self.events = []
        self.w.track_sizes = lambda sd: dict(self.sizes)
        self.w.event = lambda kind, data: self.events.append((kind, data))

    def tick(self, dt=2.0):
        for track, on in self.growing.items():
            if on and self.sizes[track] is not None:
                self.sizes[track] += 64000
        super().tick(dt)

    def hung(self):
        return [d for kind, d in self.events if kind == "recorder_hung"]


def test_stalled_track_restarts_recording(cfg):
    e = HangEnv(cfg)
    e.wins = [win()]
    for _ in range(12):                              # 24 с обычной записи: зависания нет
        e.tick()
    first = e.w.current_session
    assert e.w.recording and e.hung() == [] and len(e.rec.started) == 1

    e.growing["system"] = False                      # звук Созвона перестал писаться, микрофон пишется
    for _ in range(2):                               # 4 с — ещё рано (порог 5 с)
        e.tick()
    assert e.hung() == [] and e.w.current_session == first
    e.tick()                                         # 6 с без роста
    assert e.hung() == [{"session": first, "tracks": ["system"], "idle_s": 6, "restarted": True}]
    assert e.rec.stop_timeouts == [Watcher.HANG_STOP_TIMEOUT_S]          # зависшему рекордеру долго не ждём
    assert e.w.recording and len(e.rec.started) == 2 and e.w.current_session != first
    st = read_status(cfg.recordings_dir / first)
    assert st["state"] == "recorded" and "захват звука завис (system не растёт 6 с)" in st["message"]   # часть встречи обработается
    assert ("meetscribe: запись перезапущена", "Захват звука завис (system не растёт 6 с)") in e.notes

    e.growing["system"] = True                       # новая запись пишется — больше не трогаем
    for _ in range(20):
        e.tick()
    assert len(e.hung()) == 1 and len(e.rec.started) == 2


def test_hang_limit_is_longer_while_recording_starts(cfg):
    """Рекордер ждёт первый кадр звука до 5 с: в начале записи короткий порог давал бы ложные перезапуски."""
    e = HangEnv(cfg)
    e.wins = [win()]
    for _ in range(3):                               # окно продержалось три опроса — запись началась
        e.tick()
    assert e.w.recording
    e.growing["system"] = False                      # первый кадр звука приложения запаздывает
    for _ in range(6):                               # 12 с — короткий порог (5 с) не действует
        e.tick()
    assert e.hung() == []
    e.growing["system"] = True                       # звук пошёл — запись та же
    for _ in range(10):
        e.tick()
    assert e.hung() == [] and len(e.rec.started) == 1
    e.growing["system"] = False                      # а дальше хватает 5 с
    for _ in range(3):
        e.tick()
    assert [h["idle_s"] for h in e.hung()] == [6]


def test_hang_watch_limits_restarts_and_can_be_switched_off(cfg):
    e = HangEnv(cfg)
    e.wins = [win()]
    e.growing = {"mic": False, "system": False}
    e.sizes = {"mic": None, "system": None}          # рекордер жив, но не создал ни одного файла
    for _ in range(60):
        e.tick()
    hung = e.hung()
    assert hung[0]["tracks"] == ["mic", "system"] and [h["restarted"] for h in hung] == [True, True, True, False]
    assert any(n[0] == "meetscribe: запись прервалась" for n in e.notes)
    # перезапуски подряд не помогли: запись не дёргается каждые 20 с, а ждёт; причина видна в состоянии
    assert not e.w.recording and len(e.rec.started) == 4 and "зависает раз за разом" in e.w.problem
    assert ("error", {"code": "recorder", "message": e.w.problem}) in e.events
    for _ in range(150):                             # 5 минут паузы прошли — ещё одна попытка
        e.tick()
    assert len(e.rec.started) == 5
    e.wins = []                                      # встреча закончилась — ошибка снята, счёт обнулён
    for _ in range(20):
        e.tick()
    assert e.w.problem is None and e.w._restarts == 0

    off = HangEnv(cfg)
    off.w.cfg.watch.hang_after_s = 0                 # выключено в настройках
    off.wins = [win()]
    off.growing = {"mic": False, "system": False}
    for _ in range(30):
        off.tick()
    assert off.hung() == [] and len(off.rec.started) == 1

    plain = Env(cfg)                                 # размеры не переданы (как в старых тестах) — наблюдения нет
    plain.wins = [win()]
    for _ in range(30):
        plain.tick()
    assert plain.w.recording and len(plain.rec.started) == 1


def test_hang_during_manual_recording_restarts_it_as_manual(cfg):
    e = HangEnv(cfg)
    e.w.command("record-now")
    e.tick()
    assert e.w.recording and e.w._manual
    e.growing["mic"] = False
    for _ in range(9):
        e.tick()
    assert e.hung()[0]["tracks"] == ["mic"] and e.hung()[0]["restarted"] is True
    assert e.w.recording and e.w._manual and len(e.rec.started) == 2     # окна встречи нет, но запись просили вручную


def test_rare_hangs_do_not_exhaust_restarts(cfg):
    e = HangEnv(cfg)
    e.wins = [win()]
    for n in range(1, 6):                            # пять зависаний, между ними по 2 минуты нормальной записи
        e.growing["system"] = True
        for _ in range(60):
            e.tick()
        e.growing["system"] = False
        for _ in range(8):
            e.tick()
        assert len(e.hung()) == n and e.hung()[-1]["restarted"] is True and e.w.recording
    assert e.w.problem is None
