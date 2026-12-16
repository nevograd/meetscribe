"""Конечный автомат: окно встречи появилось -> запись, пропало -> стоп.

Приложений для встреч может быть несколько (`[apps.<имя>]`): встреча — окно, подходящее под правило любого
включённого. Пишется звук только того приложения, где встреча идёт; оно же записывается в статус сессии.

Зависимости (список окон, рекордер, часы, уведомления, события, пауза, уровни, корзина) передаются
снаружи — поэтому логика полностью тестируется без macOS.

Кроме окна, записью управляет пользователь (через приложение или `meetscribe control`):
  record-now — начать запись сейчас, даже без окна встречи (останавливается командой stop, а если окно
               встречи за это время появилось — как обычная запись, после его закрытия);
  stop       — остановить запись и обработать её как обычно;
  discard    — «не записывать эту встречу»: остановить и убрать сессию в корзину.
После stop/discard автозапись придерживается, пока окно этой встречи не закроется.

Зависание захвата: рекордер жив, но файл хотя бы одной дорожки перестал расти (`[watch] hang_after_s`).
Такая запись молча теряет встречу, поэтому Watcher останавливает рекордер, сохраняет записанную часть
как обычную сессию и сразу начинает новую. Склейки частей нет: у встречи будет две стенограммы.

Тишина: обе дорожки молчат дольше `[watch] silence_stop_s` (10 мин) — запись останавливается, даже если окно
встречи осталось (служебное окно приложения, которое правило по ошибке считает встречей, держало бы запись часами).
После такой остановки автозапись придерживается, как после stop: иначе то же окно сразу начало бы новую запись.
"""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import titles
from .config import AppCfg, Config
from .levels import MIC_SILENCE_DB, SYSTEM_SILENCE_DB
from .status import write_status
from .windows import WinInfo, window_matches

COMMANDS = ("record-now", "stop", "discard")


class Watcher:
    MAX_RESTARTS = 3
    START_RETRY_COOLDOWN_S = 30.0
    HANG_STOP_TIMEOUT_S = 2.0             # зависшему рекордеру на SIGINT даём мало: каждая секунда — потерянная речь
    STABLE_AFTER_S = 60.0                 # запись, прожившая столько, обнуляет счёт перезапусков подряд
    # Первые секунды записи порог зависания не меньше этого: рекордер ждёт первый кадр звука до 5 с, а холодный
    # старт бывает дольше. Дальше файлы растут раз в 0,2 с, и хватает короткого `[watch] hang_after_s`.
    HANG_START_GRACE_S = 15.0
    HANG_GIVE_UP_COOLDOWN_S = 300.0       # зависания подряд исчерпали перезапуски — следующая попытка через столько
    SCREEN_CHECK_EVERY_S = 30.0
    SILENCE_CHECK_EVERY_S = 30.0          # как часто мерить тишину; каждый замер берёт звук с прошлого замера
    SILENCE_MARGIN_S = 5.0                # и ещё столько секунд — чтобы соседние замеры перекрывались

    def __init__(
        self,
        cfg: Config,
        list_windows: Callable[[], list[WinInfo]],
        recorder,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], datetime] = datetime.now,
        notify: Callable[[str, str], None] = lambda t, m: None,
        log: Callable[[str], None] = print,
        event: Callable[[str, dict], None] = lambda kind, data: None,
        paused: Callable[[], bool] = lambda: False,
        measure_levels: Callable[[Path], dict] | None = None,
        discard: Callable[[Path], object] | None = None,
        screen_ok: Callable[[], bool | None] | None = None,
        track_sizes: Callable[[Path], dict] | None = None,
        silence_levels: Callable[[Path, float], dict] | None = None,
    ):
        self.cfg = cfg
        self.list_windows = list_windows
        self.recorder = recorder
        self.clock = clock
        self.wall = wall
        self.notify = notify
        self.log = log
        self.event = event                    # машинные события для приложения (см. daemon.Reporter)
        self.paused = paused                  # автозапись на паузе или выключена
        self.measure_levels = measure_levels  # папка сессии -> {"mic": пик дБ | None, "system": ...}
        self.discard = discard                # убрать папку сессии в корзину
        self.screen_ok = screen_ok            # есть ли разрешение «Запись экрана»
        self.track_sizes = track_sizes        # папка сессии -> {"mic": байт | None, "system": ...}; None — не следить
        self.silence_levels = silence_levels  # (папка сессии, секунд с конца) -> пики {"mic": дБ | None, ...}; None — не следить
        self._silent_since: float | None = None
        self._silence_checked = 0.0
        self._sizes: dict[str, int] = {}
        self._grew_at: dict[str, float] = {}
        self.state = "idle"
        self.session_dir: Path | None = None
        self.started_at: str | None = None    # время начала записи (ISO) — для строки статуса
        self.problem: str | None = None       # из-за чего запись сейчас не начнётся
        self._problem_code: str | None = None
        self._hits = 0
        self._started = 0.0
        self._last_seen = 0.0
        self._cooldown_until = 0.0
        self._restarts = 0
        self._list_error_notified = False
        self._pending: str | None = None      # команда пользователя до ближайшего опроса
        self._manual = False                  # запись начата вручную и окна встречи ещё не было
        self._hold = False                    # после stop/discard: не начинать заново, пока окно не закроется
        self._hold_absent_since: float | None = None
        self._levels_done = False
        self._screen_allowed = True
        self._screen_checked = float("-inf")
        self._app: AppCfg | None = None       # приложение, чей звук сейчас пишется
        self._hit_key: str | None = None      # в каком приложении копятся опросы перед стартом
        self._wins: list[WinInfo] = []
        self._present_polls = 0               # сколько опросов подряд видно окно встречи (в любом приложении)
        self._quiet_hold = False              # запись остановлена по тишине: окно осталось, но встреча, видимо, кончилась
        self.apps_open = False                # у приложений для встреч есть хоть одно окно

    @property
    def recording(self) -> bool:
        return self.state == "recording"

    @property
    def meeting_now(self) -> bool:
        """Идёт встреча — пишется она или нет (пауза автозаписи, «не записывать эту встречу»). По этому признаку
        движок не начинает тяжёлую обработку. Окно должно продержаться столько же опросов, сколько нужно для
        начала записи; окно, оставшееся после остановки по тишине, встречей не считается."""
        if self.state == "recording":
            return True
        return self._present_polls >= max(self.cfg.watch.start_after_polls, 1) and not self._quiet_hold

    @property
    def current_session(self) -> str | None:
        return self.session_dir.name if self.session_dir else None

    @property
    def current_app(self) -> str | None:
        """Название приложения, из которого идёт запись."""
        return self._app.title if self._app is not None and self.state == "recording" else None

    def command(self, name: str) -> None:
        if name not in COMMANDS:
            raise ValueError(f"неизвестная команда: {name}")
        self._pending = name

    # -- проблемы, из-за которых автозапись не работает ---------------------------------
    def _set_problem(self, code: str, message: str) -> None:
        if self.problem == message:
            return
        self.problem, self._problem_code = message, code
        self.log(message)
        self.event("error", {"code": code, "message": message})

    def _clear_problem(self, *codes: str) -> None:
        if self.problem is not None and (not codes or self._problem_code in codes):
            self.problem = self._problem_code = None
            self.event("error_cleared", {})

    def _presence(self, wins: list[WinInfo], now: float) -> tuple[AppCfg | None, bool]:
        """(приложение, в котором идёт встреча, «слепота»). Слепота — заголовки окон не видны: правило окна
        тогда не отличит звонок от главного окна, и запись началась бы просто при открытом приложении встреч.

        Если встреча идёт сразу в нескольких приложениях, выбирается то, которое уже пишется, иначе первое
        по порядку в настройках."""
        if not any(a.configured for a in self.cfg.apps):
            # Без имени приложения встречей считалось бы любое окно на экране.
            self._set_problem("windows", "не задано приложение для встреч: впишите [apps.<имя>] owner_name и bundle_id "
                                         "в config.local.toml (образец — config.local.example.toml)")
            return None, True
        if self.screen_ok is not None and now - self._screen_checked >= self.SCREEN_CHECK_EVERY_S:
            self._screen_checked = now
            try:
                self._screen_allowed = self.screen_ok() is not False
            except Exception:  # noqa: BLE001
                self._screen_allowed = True
        found, untitled = None, False
        for app in self.cfg.active_apps:
            own = [w for w in wins if app.owner_name.lower() in w.owner.lower()]
            if not any(window_matches(w, app, need_title=False) for w in own):
                continue
            if not any(w.title for w in own):
                untitled = True                 # у этого приложения заголовки не видны — ему не верим
                continue
            if not any(window_matches(w, app) for w in own):
                continue                        # под правило подошли только окна без заголовка — служебные
            if found is None or (self._app is not None and app.key == self._app.key):
                found = app
        if not self._screen_allowed or (untitled and found is None):
            self._set_problem("screen_recording", "нет разрешения «Запись экрана»: заголовки окон не видны, "
                                                  "окно встречи не отличить от главного")
            return None, True
        self._clear_problem("screen_recording", "windows")
        return found, False

    @staticmethod
    def describe_window(w: WinInfo) -> str:
        title = w.title if len(w.title) <= 80 else w.title[:79] + "…"
        return f"«{title}» {w.width}x{w.height}, слой {w.layer}" + ("" if w.on_screen else ", скрыто")

    def _meeting_windows(self, app: AppCfg | None) -> list[WinInfo]:
        """Окна приложения, которые сейчас подходят под его правило, — для журнала."""
        if app is None:
            return []
        return [w for w in self._wins if app.owner_name.lower() in w.owner.lower() and window_matches(w, app)]

    def _describe_windows(self, wins: list[WinInfo]) -> str:
        return "; ".join(self.describe_window(w) for w in wins[:5])

    def _pick_app(self) -> AppCfg | None:
        """Чей звук писать при ручном старте без окна встречи: первое включённое приложение, у которого сейчас
        есть хоть одно окно (оно запущено), иначе просто первое включённое."""
        apps = self.cfg.active_apps
        for app in apps:
            if any(app.owner_name.lower() in w.owner.lower() for w in self._wins):
                return app
        return apps[0] if apps else None

    # -- основной шаг ---------------------------------------------------------------
    def tick(self) -> None:
        now = self.clock()
        cmd, self._pending = self._pending, None
        try:
            wins = self.list_windows()
            self._list_error_notified = False
        except Exception as e:  # noqa: BLE001 - демон не должен падать из-за окон
            self.log(f"не удалось получить список окон: {e}")
            if not self._list_error_notified:
                self.notify("meetscribe", f"Не вижу окна: {e}")
                self._list_error_notified = True
            self._set_problem("windows", f"не вижу окна: {e}")
            # команды пользователя выполняем и вслепую
            self._wins = []
            self._present_polls, self.apps_open = 0, False
            if cmd in ("stop", "discard") and self.state == "recording":
                self._user_stop(cmd, now)
            elif cmd == "record-now" and self.state == "idle":
                self._start(now, manual=True)
            return
        self._wins = wins
        app, blind = self._presence(wins, now)
        self._present_polls = self._present_polls + 1 if app is not None else 0
        self.apps_open = any(a.owner_name.lower() in w.owner.lower() for a in self.cfg.active_apps for w in wins)
        if app is None:
            self._quiet_hold = False
        # во время записи встреча «на месте», только если она в том же приложении, чей звук пишется
        present = app is not None and (self.state != "recording" or self._app is None or app.key == self._app.key)

        if self.state == "idle":
            if cmd == "record-now":
                self._hold = False
                self._start(now, manual=True, app=app)
                return
            if not present:
                self._restarts = 0
                self._clear_problem("recorder")
            if self._hold:
                if present:
                    self._hold_absent_since = None
                else:
                    if self._hold_absent_since is None:
                        self._hold_absent_since = now
                    if now - self._hold_absent_since >= self.cfg.watch.stop_after_s:
                        self._hold = False
                self._hits = 0
                return
            if blind or self.paused():
                self._hits = 0
                return
            if now < self._cooldown_until:
                return
            if app is None:
                self._hits, self._hit_key = 0, None
            elif app.key == self._hit_key:
                self._hits += 1
            else:                               # встреча появилась в другом приложении — счёт заново
                self._hits, self._hit_key = 1, app.key
            if self._hits >= self.cfg.watch.start_after_polls:
                self._start(now, app=app)
            return

        # state == recording
        if cmd in ("stop", "discard"):
            self._user_stop(cmd, now)
            return
        if present:
            self._last_seen = now
            self._manual = False
        if not self.recorder.alive():
            self._on_unexpected_exit(now, present)
            return
        stalled = self._stalled_tracks(now)
        if stalled:
            self._on_hang(now, present, stalled)
            return
        self._check_levels(now)
        if self._check_silence(now):
            return
        if not self._manual and now - self._last_seen >= self.cfg.watch.stop_after_s:
            self._finish("окно встречи закрыто", now)
        elif now - self._started >= self.cfg.watch.max_duration_s:
            self._finish("достигнута максимальная длительность", now)

    # -- переходы -------------------------------------------------------------------
    def _unique_name(self) -> str:
        """«2026-12-08 11.02 — Тема»: тема — из события календаря, которое идёт сейчас (снимок пишет приложение).
        Нет события или доступа — папка пока без темы; её даст итог встречи (titles.py)."""
        when = self.wall()
        root = self.cfg.recordings_dir
        return titles.new_session_name(root, when, titles.calendar_title(root, when))

    def _start(self, now: float, manual: bool = False, app: AppCfg | None = None) -> None:
        self._quiet_hold = False
        app = app or self._pick_app()
        name = self._unique_name()
        try:
            if app is None:
                raise RuntimeError("нет включённого приложения для встреч — нечей звук писать (Настройки или config.local.toml)")
            self.session_dir = self.recorder.start(name, app.bundle_id)
        except Exception as e:  # noqa: BLE001
            self.log(f"запись не стартовала: {e}")
            self.notify("meetscribe: запись не началась", str(e)[:200])
            self._cooldown_until = now + self.START_RETRY_COOLDOWN_S
            self._hits = 0
            self.session_dir = None
            self._set_problem("recorder", f"запись не началась: {str(e)[:200]}")
            return
        self.state = "recording"
        self._app = app
        self._started = now
        self._last_seen = now
        self._manual = manual
        self._levels_done = False
        self._sizes, self._grew_at = {}, {}
        self._silent_since, self._silence_checked = None, now
        self.started_at = self.wall().astimezone().isoformat(timespec="seconds")
        self._clear_problem("recorder")
        # pid рекордера нужен, чтобы после аварии движка найти и остановить осиротевший рекордер (daemon.recover)
        write_status(self.session_dir, "recording", "идёт запись", app=app.title,
                     recorder_pid=getattr(getattr(self.recorder, "proc", None), "pid", None))
        self.log(f"запись началась: {name}, приложение «{app.title}»" + (" (вручную)" if manual else ""))
        matched = self._meeting_windows(app)
        if matched:
            # Какое окно сочтено встречей: без этой строки ложный старт (например, главное окно сменило
            # заголовок) по журналу не разобрать — заголовки видны только процессу с «Записью экрана».
            self.log("окно встречи: " + self._describe_windows(matched))
        self.notify("meetscribe", "Запись встречи началась")
        self.event("recording_started", {"session": name, "manual": manual, "app": app.title})

    def _finish(self, reason: str, now: float, discard: bool = False, stop_timeout: float | None = None) -> None:
        sd = self.session_dir
        rc = None
        try:
            rc = self.recorder.stop() if stop_timeout is None else self.recorder.stop(stop_timeout)
        except Exception as e:  # noqa: BLE001
            self.log(f"ошибка остановки рекордера: {e}")
        duration = now - self._started
        result, trash = None, None
        if sd is not None:
            if discard:
                result = "deleted"
                try:
                    trash = self.discard(sd) if self.discard else None
                except Exception as e:  # noqa: BLE001
                    self.log(f"не удалось убрать {sd.name} в корзину: {e}")
                if trash is not None:
                    self.log(f"{sd.name} убрана в корзину: {trash}")
                if trash is None:      # убрать не получилось — хотя бы не обрабатывать
                    result = "discarded"
                    write_status(sd, "discarded", reason)
            elif duration < self.cfg.watch.min_duration_s:
                result = "discarded"
                write_status(sd, "discarded", f"слишком короткая запись ({duration:.0f} с)")
            else:
                result = "recorded"
                write_status(sd, "recorded", reason, duration_s=round(duration, 1), recorder_rc=rc)
        self.log(f"запись остановлена ({reason}), {duration:.0f} с")
        name = sd.name if sd is not None else None
        self.state = "idle"
        self.session_dir = None
        self.started_at = None
        self._app = None
        self._hits, self._hit_key = 0, None
        self._manual = False
        self.event("recording_stopped", {"session": name, "reason": reason, "duration_s": round(duration, 1),
                                         "result": result, "trash": str(trash) if trash else None})

    def _user_stop(self, cmd: str, now: float) -> None:
        still = self._meeting_windows(self._app)
        if still:       # запись не кончилась сама: какое окно её держало
            self.log("окно встречи ещё на месте: " + self._describe_windows(still))
        if cmd == "discard":
            self._finish("запись отменена пользователем", now, discard=True)
        else:
            self._finish("остановлено вручную", now)
        self._hold = True
        self._hold_absent_since = None

    def _on_unexpected_exit(self, now: float, present: bool) -> None:
        rc = self.recorder.returncode
        name, app = self.current_session, self._app
        if now - self._started >= self.STABLE_AFTER_S:
            self._restarts = 0
        self.log(f"рекордер неожиданно завершился (код {rc})")
        self._finish(f"рекордер завершился с кодом {rc}", now)
        self.notify("meetscribe: запись прервалась", f"рекордер завершился с кодом {rc}")
        self.event("recorder_crashed", {"session": name, "rc": rc})
        if present and self._restarts < self.MAX_RESTARTS:
            self._restarts += 1
            self._start(now, app=app)

    def _stalled_tracks(self, now: float) -> dict[str, float]:
        """Дорожки, которые перестали расти: {"system": сколько секунд стоит}. Пусто — запись идёт."""
        limit = self.cfg.watch.hang_after_s
        if self.track_sizes is None or limit <= 0 or self.session_dir is None:
            return {}
        if now - self._started < self.HANG_START_GRACE_S:
            limit = max(limit, self.HANG_START_GRACE_S)
        try:
            sizes = self.track_sizes(self.session_dir)
        except Exception as e:  # noqa: BLE001 - наблюдение не должно ронять запись
            self.log(f"не удалось узнать размеры дорожек: {e}")
            return {}
        for track, size in sizes.items():
            if size is not None and size > self._sizes.get(track, -1):
                self._sizes[track] = size
                self._grew_at[track] = now
        if not self._sizes:                     # за всё время не появилось ни одного файла
            idle = now - self._started
            return {t: idle for t in sizes} if idle >= limit else {}
        return {t: now - self._grew_at[t] for t in self._sizes if now - self._grew_at[t] >= limit}

    def _on_hang(self, now: float, present: bool, stalled: dict[str, float]) -> None:
        name, manual, app = self.current_session, self._manual, self._app
        if now - self._started >= self.STABLE_AFTER_S:      # сбой раз в полчаса — не «подряд»
            self._restarts = 0
        tracks = sorted(stalled)
        idle = max(stalled.values())
        what = f"{', '.join(tracks)} не растёт {idle:.0f} с"
        self.log(f"захват звука завис: {what} — останавливаю рекордер и начинаю запись заново")
        self._finish(f"захват звука завис ({what})", now, stop_timeout=self.HANG_STOP_TIMEOUT_S)
        restart = (present or manual) and self._restarts < self.MAX_RESTARTS
        self.notify("meetscribe: запись перезапущена" if restart else "meetscribe: запись прервалась",
                    f"Захват звука завис ({what})")
        self.event("recorder_hung", {"session": name, "tracks": tracks, "idle_s": round(idle), "restarted": restart})
        if restart:
            self._restarts += 1
            self._start(now, manual=manual, app=app)
        else:
            # Перезапуски подряд не помогли: без паузы запись стартовала бы и висла каждые ~20 с, плодя пустые сессии.
            self._cooldown_until = now + self.HANG_GIVE_UP_COOLDOWN_S
            self._set_problem("recorder", f"захват звука зависает раз за разом ({what}); следующая попытка записи "
                                          f"через {self.HANG_GIVE_UP_COOLDOWN_S / 60:.0f} мин")

    def _check_levels(self, now: float) -> None:
        """Один раз в начале записи: не молчит ли микрофон (закрытая крышка, не тот вход) и слышно ли приложение встреч."""
        if self._levels_done or self.measure_levels is None or self.session_dir is None:
            return
        if now - self._started < self.cfg.watch.level_check_after_s:
            return
        self._levels_done = True
        try:
            lv = self.measure_levels(self.session_dir)
        except Exception as e:  # noqa: BLE001
            self.log(f"не удалось измерить уровни дорожек: {e}")
            return
        name, mic, system = self.session_dir.name, lv.get("mic"), lv.get("system")
        self.log(f"уровни через {now - self._started:.0f} с записи: mic {mic} дБ, system {system} дБ")
        ok = True
        if mic is None or mic <= MIC_SILENCE_DB:
            ok = False
            self.notify("meetscribe: микрофон молчит", "Микрофон вас не слышит: крышка закрыта или выбран не тот вход")
            self.event("mic_silent", {"session": name, "peak_db": mic})
        if system is None or system <= SYSTEM_SILENCE_DB:
            ok = False
            self.notify("meetscribe", "Не слышно собеседников")
            self.event("system_silent", {"session": name, "peak_db": system})
        if ok:
            self.event("levels_ok", {"session": name, "mic_db": mic, "system_db": system})

    def _check_silence(self, now: float) -> bool:
        """Обе дорожки молчат дольше `[watch] silence_stop_s` — остановить запись. True — остановлена.

        Тишина — те же пороги, что у проверки в начале записи: мёртвый микрофон (пик не выше −80 дБ) и тишина
        в звуке приложения (не выше −60 дБ). Живой микрофон даже в пустой комнате шумит громче, поэтому
        запись с работающим микрофоном так не остановится; дорожка, по которой нет данных, тишиной не считается."""
        limit = self.cfg.watch.silence_stop_s
        if limit <= 0 or self.silence_levels is None or self.session_dir is None:
            return False
        span = now - self._silence_checked
        if span < self.SILENCE_CHECK_EVERY_S:
            return False
        window_start, self._silence_checked = self._silence_checked, now
        try:
            lv = self.silence_levels(self.session_dir, span + self.SILENCE_MARGIN_S)
        except Exception as e:  # noqa: BLE001 - наблюдение не должно ронять запись
            self.log(f"не удалось измерить уровни дорожек: {e}")
            return False
        mic, system = lv.get("mic"), lv.get("system")
        if mic is None or system is None or mic > MIC_SILENCE_DB or system > SYSTEM_SILENCE_DB:
            self._silent_since = None
            return False
        if self._silent_since is None:
            self._silent_since = window_start
        silent = now - self._silent_since
        if silent < limit:
            return False
        name, still = self.current_session, self._meeting_windows(self._app)
        minutes = f"{silent / 60:.0f} мин"
        self.log(f"обе дорожки молчат {minutes} — останавливаю запись"
                 + (f"; окно встречи ещё на месте: {self._describe_windows(still)}" if still else ""))
        self._finish(f"тишина на обеих дорожках {minutes}", now)
        self._hold, self._hold_absent_since = True, None
        self._quiet_hold = True
        self.notify("meetscribe: запись остановлена", f"Обе дорожки молчат {minutes}")
        self.event("silence_stop", {"session": name, "silent_s": round(silent), "window_left": bool(still)})
        return True

    def shutdown(self) -> None:
        if self.state == "recording":
            self._finish("watcher остановлен", self.clock())
