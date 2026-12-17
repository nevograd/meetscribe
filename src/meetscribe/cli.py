"""Командная строка: meetscribe <команда>."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path

from .config import Config, load_config


def _session_dir(cfg: Config, token: str) -> Path:
    from .titles import resolve
    from .util import nfc
    token = nfc(token)              # имя с «й» и «ё» из приложения приходит разложенным (правило 9)
    p = Path(token).expanduser()
    if p.is_dir():
        return p.resolve()
    cand = cfg.recordings_dir / resolve(cfg.recordings_dir, token)   # встречу могли переименовать
    if cand.is_dir():
        return cand
    raise SystemExit(f"сессия не найдена: {token} (искал и в {cfg.recordings_dir})")


def cmd_doctor(cfg: Config, args) -> int:
    ok = True

    def line(good: bool, what: str, hint: str = "", optional: bool = False):
        nonlocal ok
        if not optional:
            ok &= good
        tag = "OK" if good else ("--" if optional else "НЕТ")
        print(f"[{tag}] {what}" + (f" — {hint}" if not good and hint else ""))

    line(shutil.which("ffmpeg") is not None, "конвертер звука", "brew install ffmpeg")
    line(shutil.which(cfg.recorder.binary) is not None, "рекордер", "brew install pmoust/audiorec/audiorec")
    line(bool(cfg.apps), "приложение для встреч задано",
         "впишите [apps.<имя>] в config.local.toml (образец — config.local.example.toml; окна — meetscribe windows)")
    for a in cfg.apps:
        # выключенное приложение записи не мешает — его пробелы только показываем
        line(bool(a.owner_name), f"[apps.{a.key}] owner_name задан", "имя приложения, как в списке окон (meetscribe windows)",
             optional=not a.enabled)
        line(bool(a.bundle_id), f"[apps.{a.key}] bundle_id задан", "узнать: osascript -e 'id of app \"<имя приложения>\"'",
             optional=not a.enabled)
    line(bool(cfg.active_apps) or not cfg.apps, "хотя бы одно приложение для встреч включено",
         "включите в настройках приложения или enabled = true в config.local.toml")
    # Пакет выбранной модели распознавания обязателен, остальных — нет (их можно выбрать в настройках позже).
    asr_mods = {"whisper_mlx": ("mlx_whisper", "whisper"), "parakeet": ("parakeet_mlx", "parakeet"),
                "gigaam": ("onnx_asr", "gigaam")}
    for mod, extra, optional in [("Quartz", "mac", False), ("pyannote.audio", "diar", False), ("soundfile", "diar", False)] + \
            [(m, e if b == cfg.asr.backend else f"{e} (необязательно: модель {b} не выбрана)", b != cfg.asr.backend)
             for b, (m, e) in asr_mods.items()]:
        try:
            found = importlib.util.find_spec(mod.split(".")[0]) is not None
        except (ImportError, ValueError):
            found = False
        line(found, f"python-модуль {mod}", f"uv sync --extra {extra}", optional)
    from . import modelstore
    try:
        spec = modelstore.get_spec(cfg.asr.backend)
        line(modelstore.is_downloaded(spec), f"модель распознавания {spec.title} скачана",
             f"meetscribe models download {spec.id} (или скачается сама при первой обработке)", optional=True)
    except modelstore.ModelError as e:
        line(False, f"[asr] backend = {cfg.asr.backend!r}", str(e))
    from .diarize import model_token
    line(model_token() is not None, "токен для скачивания моделей", "hf auth login (и принять условия модели диаризации)")
    try:
        import torch  # type: ignore
        line(torch.backends.mps.is_available(), "torch + MPS")
    except ImportError:
        line(False, "torch", "uv sync --extra diar")
    print(f"записи: {cfg.recordings_dir}\nголоса: {cfg.voices_path}")
    return 0 if ok else 1


def cmd_windows(cfg: Config, args) -> int:
    from .windows import list_windows, window_matches
    wins = list_windows()
    if wins and not any(w.title for w in wins):
        print("ВНИМАНИЕ: у всех окон пустой заголовок — выдайте этому терминалу «Запись экрана» "
              "(Системные настройки → Конфиденциальность и безопасность).", file=sys.stderr)
    apps = [a for a in cfg.apps if a.configured]
    for w in wins:
        if args.owner and args.owner.lower() not in w.owner.lower():
            continue
        hit = next((a for a in apps if window_matches(w, a)), None)
        mark = ""
        if hit is not None:
            mark = f"  <== подходит под правило [apps.{hit.key}]" + ("" if hit.enabled else " (приложение выключено)")
        print(json.dumps(w.to_dict(), ensure_ascii=False) + mark)
    return 0


def cmd_calibrate(cfg: Config, args) -> int:
    from .windows import diff_windows, list_windows
    owner = args.owner or next((a.owner_name for a in cfg.apps if a.owner_name), "")
    if not owner:
        print("не знаю, чьи окна смотреть: укажите --owner <имя приложения, как в списке окон>", file=sys.stderr)
        return 2
    input("1/2 Выйдите из встречи (главное окно можно оставить), нажмите Enter... ")
    before = list_windows()
    input("2/2 Войдите во встречу (дождитесь, пока окно звонка откроется), нажмите Enter... ")
    after = list_windows()
    new = diff_windows(before, after, owner)
    print("\nОкна, появившиеся во встрече:" if new else "\nНовых окон нет — возможно, звонок идёт в том же окне; смотрите смену заголовка ниже.")
    for w in new:
        print(" ", json.dumps(w.to_dict(), ensure_ascii=False))
    print("\nВсе окна приложения встреч сейчас:")
    for w in after:
        if owner.lower() in w.owner.lower():
            print(" ", json.dumps(w.to_dict(), ensure_ascii=False))
    print("\nНа основе этого задайте в config.local.toml [apps.<имя>] title_regex / exclude_title_regex / min_width / min_height / layer.")
    return 0


def cmd_watch(cfg: Config, args) -> int:
    from .daemon import run
    return run(cfg, status_json=args.status_json)


def cmd_control(cfg: Config, args) -> int:
    """Команды работающему демону (их же шлёт приложение): файлы в recordings/.control/."""
    from datetime import datetime, timedelta

    from .control import Control, end_of_day
    ctl = Control(cfg.recordings_dir)
    if args.action in ("record-now", "stop", "discard"):
        print(ctl.send(args.action, args.session or None))
    elif args.action == "resume":
        ctl.resume()
        print("пауза снята")
    elif args.action == "pause":
        if args.minutes:
            until = datetime.now().astimezone() + timedelta(minutes=args.minutes)
        elif args.until_eod:
            until = end_of_day()
        else:
            until = None
        print("пауза автозаписи:", ctl.pause(until))
    elif args.action == "status":
        from .daemon import STATE_FILE
        from .util import read_json
        print(json.dumps({"daemon": read_json(cfg.recordings_dir / STATE_FILE, None),
                          "paused_until": ctl.paused_until()}, ensure_ascii=False))
    return 0


def cmd_clips(cfg: Config, args) -> int:
    from .clips import ClipError, make_clips
    try:
        res = make_clips(_session_dir(cfg, args.session), args.speaker, args.n)
    except ClipError as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False))
    return 0


def cmd_who(cfg: Config, args) -> int:
    from .who import WhoError, who
    try:
        res = who(_session_dir(cfg, args.session), cfg.voices_path, cfg.speakers.min_person_speech_s, args.clips)
    except WhoError as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False))
    return 0


def cmd_words(cfg: Config, args) -> int:
    """Слова, в которых программа не уверена: список вопросов (list) и ответ владельца (answer)."""
    from .postprocess.questions import QuestionError, answer, questions
    from .util import nfc
    sd = _session_dir(cfg, args.session)
    try:
        if args.action == "list":
            res = questions(sd, cfg, clips=not args.no_clips)
            if not args.json:
                # сами слова и реплики — только в JSON для окна: текст встреч в журнал и на экран не выводится
                print(f"{res['session']}: вопросов о словах — {len(res['questions'])}"
                      + (f", глоссарий: {res['glossary']}" if res["questions"] else ""))
                return 0
        else:
            if not args.word:
                print("нужно: meetscribe words answer <сессия> <слово> --to <как писать> | --keep | --skip", file=sys.stderr)
                return 2
            res = answer(sd, cfg, nfc(args.word), to=nfc(args.to) if args.to is not None else None,
                         keep=args.keep, skip=args.skip, learn=not args.no_glossary)
    except QuestionError as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False))
    return 0


def cmd_config(cfg: Config, args) -> int:
    from .config import default_config_path
    from .config_edit import ConfigEditError, parse_value, set_value, snapshot, target_file
    path = Path(args.config).expanduser() if args.config else default_config_path()
    if args.action == "get":
        print(json.dumps(snapshot(path), ensure_ascii=False))
        return 0
    if not args.key or args.value is None:
        print("нужно: meetscribe config set <секция.ключ> <значение>", file=sys.stderr)
        return 2
    try:
        set_value(path, args.key, parse_value(args.key, args.value))
    except ConfigEditError as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    out = snapshot(path)
    out["saved_to"] = str(target_file(path, args.key))          # окно настроек пишет, в какой файл ушло
    print(json.dumps(out, ensure_ascii=False))
    return 0


def cmd_process(cfg: Config, args) -> int:
    from . import stages
    from .pipeline import Pipeline
    try:
        Pipeline(cfg).process(_session_dir(cfg, args.session), force=args.force or args.fresh, fresh=args.fresh)
    except stages.Deferred:                          # началась встреча: заявка оставлена, движок повторит
        return stages.EXIT_DEFERRED
    return 0


def cmd_stage(cfg: Config, args) -> int:
    """Один тяжёлый шаг обработки отдельным процессом (его запускает `meetscribe process`): распознавание
    дорожки или диаризация. Результат — в папке встречи, в .stages/; память шага возвращается системе с
    выходом процесса."""
    from . import stages
    from .pipeline import Pipeline
    stages.exit_with_parent()
    Pipeline(cfg, log=lambda m: print(m, file=sys.stderr, flush=True)).run_stage(
        args.kind, Path(args.session), Path(args.wav), args.name, args.key)
    return 0


def cmd_quality(cfg: Config, args) -> int:
    """Отчёт о качестве стенограммы (<имя>.quality.json): строит заново и показывает числа. Сами слова и
    реплики — только в файле: текст встреч на экран и в журнал не выводится."""
    from . import glossary as gloss
    from . import quality
    sd = _session_dir(cfg, args.session)
    try:
        glossary = gloss.load(cfg)
    except gloss.GlossaryError as e:
        print(f"глоссарий не читается ({e}) — отчёт строится без него", file=sys.stderr)
        glossary = None
    report = quality.refresh(sd, cfg, glossary)
    if report is None:
        print(f"у встречи {sd.name} ещё нет стенограммы", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"session": sd.name, "path": str(quality.path(sd)), "thresholds": report["thresholds"],
                          "dictionary": report["dictionary"], "counts": report["counts"],
                          "speakers": report["speakers"]}, ensure_ascii=False))
    else:
        print(f"{sd.name}: {quality.summary_line(report)}")
        print(f"файл: {quality.path(sd)}")
    return 0


def cmd_queue(cfg: Config, args) -> int:
    """Очередь обработки: что идёт, что ждёт и что отложено — и почему."""
    from . import jobqueue, resources
    rep = jobqueue.report(cfg)
    if args.json:
        print(json.dumps(rep, ensure_ascii=False))
        return 0
    free = f"свободно памяти {resources.fmt_gb(rep['free_gb'] * resources.GB)}" if rep["free_gb"] is not None else ""
    print(("движок работает" if rep["engine"] else "движок не запущен")
          + (f"; {rep['meeting']} — тяжёлая обработка ждёт" if rep["meeting"] else "") + (f"; {free}" if free else ""))
    if not rep["queue"]:
        print("очередь пуста")
    for item in rep["queue"]:
        print(jobqueue.describe(item))
    return 0


def cmd_summary(cfg: Config, args) -> int:
    """Итоги встречи отдельным файлом (<сессия>_итоги.md). С --request — заявка движку, иначе пишет сама."""
    from . import minutes
    sd = _session_dir(cfg, args.session)
    if args.request:
        if not (sd / f"{sd.name}.json").exists():
            print(f"ошибка: нет {sd.name}.json — встреча ещё не транскрибирована", file=sys.stderr)
            return 1
        print(minutes.request(sd, force=args.force))
        return 0
    from . import stages
    res = minutes.run(sd, cfg, backend=args.backend or None, force=args.force,
                      log=lambda m: print(m, file=sys.stderr, flush=True))
    print(json.dumps(res, ensure_ascii=False))
    return {"done": 0, "error": 1, "deferred": stages.EXIT_DEFERRED}.get(res["state"], minutes.EXIT_NOTHING)


def cmd_summary_backend(cfg: Config, args) -> int:
    """Подключение способа, которым пишутся итоги: проверка связи и ключ внешней службы (для окна настроек).

    check  — настоящий короткий запрос к способу (текста встреч в нём нет); код 0 — отвечает, 1 — нет;
    key    — сохранить ключ службы в связке ключей macOS; ключ читается из stdin, в аргументах его нет;
    forget — убрать ключ из связки;
    terms  — какие термины и имена уйдут этому способу вместе с текстом стенограммы (minutes.terms).
    Сам ключ эта команда никогда не печатает.
    """
    from . import keys, minutes
    if args.action == "terms":
        sent = minutes.terms(cfg, args.backend)
        own = minutes.glossary_terms(cfg) or []
        source = ("глоссарий" if args.backend not in minutes.EXTERNAL or cfg.summary.share_glossary
                  else "прежние ключи [asr] glossary и replacements (глоссарий внешним способам не отдаётся: "
                       "[summary] share_glossary = false)")
        if args.json:
            print(json.dumps({"backend": args.backend, "terms": sent, "source": source,
                              "glossary_terms": len(own), "external": args.backend in minutes.EXTERNAL},
                             ensure_ascii=False))
        else:
            print(f"{args.backend}: {len(sent)} — источник: {source}")
            for t in sent:
                print(f"  {t}")
        return 0
    if args.action == "check":
        res = minutes.check(cfg, args.backend)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res["ok"] else 1
    try:
        if args.action == "key":
            keys.put(args.backend, sys.stdin.readline())
            print(json.dumps({"backend": args.backend, "has_key": True, "key_source": "keychain"}, ensure_ascii=False))
        else:
            removed = keys.remove(args.backend)
            src = keys.source(args.backend)              # в переменной окружения ключ мог остаться
            print(json.dumps({"backend": args.backend, "removed": removed, "has_key": src is not None,
                              "key_source": src}, ensure_ascii=False))
    except keys.KeyStoreError as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_request(cfg: Config, args) -> int:
    from .status import request_transcription
    print(request_transcription(_session_dir(cfg, args.session)))
    return 0


def cmd_pending(cfg: Config, args) -> int:
    from .status import pending_sessions
    for d in pending_sessions(cfg.recordings_dir, cfg.watch.auto_process, settle_s=0):
        print(d.name)
    return 0


SUMMARY_STATES = {"done": "есть", "queued": "в очереди", "running": "пишутся", "error": "не получились",
                  "skipped": "не из чего"}


def cmd_list(cfg: Config, args) -> int:
    from .status import read_status, sessions, summary_info
    root = cfg.recordings_dir
    if args.json:
        print(json.dumps(sessions(root, args.limit or None), ensure_ascii=False))
        return 0
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        if d.is_dir() and not d.name.startswith((".", "_")):
            st = read_status(d)
            summ = summary_info(d)["state"]
            print(f"{d.name}\t{st.get('state', '-')}\t{st.get('app') or '-'}\t{st.get('message', '')}"
                  + (f"\tитоги: {SUMMARY_STATES.get(summ, summ)}" if summ else ""))
    return 0


def cmd_name(cfg: Config, args) -> int:
    from .naming import NamingError, name_speaker
    try:
        res = name_speaker(_session_dir(cfg, args.session), args.speaker, args.name, cfg.voices_path,
                           cfg.speakers.min_enroll_speech_s, cfg.speakers.max_samples_per_person,
                           cfg.speakers.min_person_speech_s)
    except NamingError as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False))
    return 0


def _remove_model(cfg: Config, model_id: str) -> int:
    """Удаляет скачанные файлы модели из кэша (записей и стенограмм не касается; скачать заново можно всегда)."""
    from . import modelstore
    from .status import sessions
    try:
        spec = modelstore.get_spec(model_id)
        if spec.id == cfg.asr.backend:
            raise modelstore.ModelError(f"{spec.title} выбрана для распознавания — сначала выберите другую модель")
        if spec.id == modelstore.SUMMARY_MODEL.id and any(
                r.get("summary_state") == "running" for r in sessions(cfg.recordings_dir)):
            raise modelstore.ModelError("сейчас пишутся итоги встречи — дождитесь конца и повторите")
        if not modelstore.is_downloaded(spec) and not any(
                modelstore._repo_dir(r.repo, modelstore.hub_cache_dir()).is_dir() for r in spec.repos):
            raise modelstore.ModelError(f"{spec.title} не скачана — удалять нечего")
        freed = modelstore.remove(spec)
    except modelstore.ModelError as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    print(json.dumps({"model": spec.id, "removed": True, "freed_bytes": freed}, ensure_ascii=False))
    return 0


def cmd_models(cfg: Config, args) -> int:
    """Модели распознавания: список с состоянием и скачивание (для окна настроек приложения)."""
    from .modelstore import ModelError, download, get_spec, list_models
    if args.action == "list":
        # модели только для сравнения (Whisper) в окне не показываются, если их не выбрали руками в файле
        models = [m for m in list_models(cfg.asr.backend, cfg.models_state_path) if m["selectable"] or m["selected"]]
        if args.json:
            from . import minutes
            from .modelstore import summary_status
            print(json.dumps({"selected": cfg.asr.backend, "models": models,
                              "summary": summary_status(cfg.summary.enabled, cfg.summary.backend,
                                                        minutes.program_status(cfg),
                                                        minutes.services_status(cfg))}, ensure_ascii=False))
            return 0
        for m in models:
            size = f"{m['size_bytes'] / 1e6:.0f} МБ" if m["downloaded"] else f"не скачана, ≈ {m['expected_bytes'] / 1e6:.0f} МБ"
            flags = [x for x, on in (("выбрана", m["selected"]), ("проверена", m["verified"]),
                                     ("нет пакета: " + m["install_hint"], not m["installed"])) if on]
            print(f"{m['id']:<12} {m['title']:<32} {size:<26} {', '.join(flags)}")
        return 0
    if not args.model:
        print(f"нужно: meetscribe models {args.action} <модель>", file=sys.stderr)
        return 2
    if args.action == "remove":
        return _remove_model(cfg, args.model)

    def emit(obj: dict) -> None:
        print(json.dumps({"model": args.model, **obj}, ensure_ascii=False), flush=True)

    last = {"t": 0.0, "done": -1}

    def progress(done: int, total: int) -> None:
        import time
        now = time.monotonic()
        if done == last["done"] or (now - last["t"] < 0.4 and done < total):
            return
        last.update(t=now, done=done)
        if args.progress_json:
            emit({"phase": "download", "done": done, "total": total})
        else:
            print(f"\r{args.model}: {done / 1e6:.0f} / {total / 1e6:.0f} МБ", end="", file=sys.stderr, flush=True)

    def interrupted(signum, frame):
        raise KeyboardInterrupt

    import signal
    signal.signal(signal.SIGTERM, interrupted)       # «Отмена» в приложении: убрать недокачанное и выйти
    try:
        size = download(get_spec(args.model), progress)
    except ModelError as e:
        if args.progress_json:
            emit({"phase": "error", "message": str(e)})
        print(f"\nошибка: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        if args.progress_json:
            emit({"phase": "cancelled"})
        print("\nскачивание прервано, недокачанные файлы убраны", file=sys.stderr)
        # Выходим сразу, мимо обычного завершения Python: оно ждёт рабочие потоки библиотеки скачивания, а те
        # продолжают качать уже удалённые файлы — у модели из нескольких больших файлов до самого конца
        # (проверено 08.12.2026: после «Отмены» процесс жил, пока его не сняли).
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(130)
    if args.progress_json:
        emit({"phase": "done", "done": size, "total": size})
    else:
        print(f"\n{args.model}: скачана, {size / 1e6:.0f} МБ", file=sys.stderr)
    return 0


def cmd_trash(cfg: Config, args) -> int:
    """Встречу или только её аудио — в Корзину (пункты «Удалить встречу» и «Удалить все аудио» в меню приложения)."""
    from .removal import RemovalError, trash_audio, trash_meeting
    from .titles import resolve
    from .util import nfc
    try:
        session = resolve(cfg.recordings_dir, nfc(args.session))
        res = (trash_audio if args.audio else trash_meeting)(cfg.recordings_dir, session)
    except RemovalError as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False))
    return 0


def cmd_retitle(cfg: Config, args) -> int:
    """Имя папки встречи «<дата время> — <тема>»: тема из --title, иначе из календаря, иначе из итогов
    (с --ask-model — модель придумает её по готовым итогам). Без темы имя старого вида станет новым."""
    from . import minutes, titles
    from .util import nfc, read_json, write_json_atomic
    root = cfg.recordings_dir
    if args.all:
        names = sorted(d.name for d in root.iterdir() if d.is_dir() and not d.name.startswith((".", "_")))
    elif args.sessions:
        names = [_session_dir(cfg, t).name for t in args.sessions]
    else:
        print("ошибка: укажите встречу или --all", file=sys.stderr)
        return 2
    backend = None
    failed = 0
    out = []
    for name in names:
        sd = root / name
        item = {"session": name, "source": None}
        try:
            if titles.session_time(name) is None:
                raise titles.RenameError("имя папки не похоже на дату и время")
            if args.title is not None:
                title, item["source"] = nfc(args.title), "manual"
            elif titles.title_of(name):
                title = None                                   # тема уже есть — не трогаем
            else:
                title, item["source"] = titles.find_title(root, sd)
                if not title and args.ask_model and minutes.summary_path(sd).exists():
                    backend = backend or minutes.get_backend(cfg, cfg.summary.backend)
                    title = minutes.title_from_summary(sd, backend)
                    if title:
                        item["source"] = "summary"
                        st = read_json(sd / minutes.SUMMARY_STATE, None)
                        if isinstance(st, dict) and st.get("state") == "done":
                            write_json_atomic(sd / minutes.SUMMARY_STATE, {**st, "title": title})
            if args.dry_run:
                why = titles.busy_reason(sd)
                if why:
                    raise titles.RenameError(why)
                item["new"] = titles.target_name(root, name, title)
            else:
                item["new"] = titles.rename(root, name, title, cfg.speakers.min_person_speech_s)
        except (titles.RenameError, minutes.MinutesError, OSError) as e:
            failed += 1
            item["error"] = str(e)
        out.append(item)
        if not args.json:
            line = f"{name} -> {item['new']}" if "new" in item else f"{name}: {item['error']}"
            print(line + (f" ({item['source']})" if item.get("source") and "new" in item else ""), flush=True)
    if args.json:
        print(json.dumps({"dry_run": bool(args.dry_run), "sessions": out}, ensure_ascii=False))
    return 1 if failed else 0


def cmd_cleanup(cfg: Config, args) -> int:
    """Сырые дорожки, срок хранения которых вышел. Без --delete только показывает."""
    from . import retention
    days = cfg.output.raw_keep_days if args.days is None else args.days
    if days <= 0:
        print("срок хранения не задан ([output] raw_keep_days = 0): сырые дорожки не удаляются")
        return 0
    items = retention.sweep(cfg.recordings_dir, days) if args.delete else retention.candidates(cfg.recordings_dir, days)
    if args.json:
        print(json.dumps({"keep_days": days, "deleted": bool(args.delete), "sessions": [
            {"session": i["session"], "files": [f.name for f in i["files"]], "bytes": i["bytes"],
             "processed_at": i["processed_at"], "age_days": i["age_days"]} for i in items]}, ensure_ascii=False))
        return 0
    if not args.delete:
        for i in items:
            print(f"{i['session']}  {', '.join(f.name for f in i['files'])}  {i['bytes'] / 1e6:.0f} МБ  "
                  f"обработана {i['age_days']} дн. назад")
    total = sum(i["bytes"] for i in items) / 1e6
    print((f"удалено: {len(items)} сессий, {total:.0f} МБ" if args.delete else
           f"пора удалить (старше {days} дн.): {len(items)} сессий, {total:.0f} МБ. Удалить сейчас: meetscribe cleanup --delete"))
    return 0


def cmd_compare(cfg: Config, args) -> int:
    """Прогнать модели распознавания по одной записи; тексты — в <сессия>/compare/."""
    from . import compare
    from .modelstore import ModelError
    sd = _session_dir(cfg, args.session)
    ids = [m for m in (args.models or "").split(",") if m] or None
    try:
        res = compare.run(cfg, sd, ids, log=lambda m: print(m, file=sys.stderr, flush=True))
    except ModelError as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(res, ensure_ascii=False))
    else:
        print(f"тексты: {res['dir']}")
        for mid, r in res["models"].items():
            if r.get("ok"):
                print(f"{mid:<12} прошла     {r['words_total']:>5} слов  {r['utterances']:>4} реплик  "
                      f"распознавание {r['asr_s']} с ({r['speed_x']}x)  {Path(r['txt']).name}")
            else:
                print(f"{mid:<12} НЕ прошла  {r.get('error')}")
    wanted = ids or list(res["models"])
    return 0 if all(res["models"].get(m, {}).get("ok") for m in wanted) else 1


def cmd_render(cfg: Config, args) -> int:
    from .naming import NamingError, redraw
    try:
        print(json.dumps(redraw(_session_dir(cfg, args.session), None, cfg.speakers.min_person_speech_s),
                         ensure_ascii=False))
    except NamingError as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_voices(cfg: Config, args) -> int:
    from .voices import VoiceDB
    from .voices import NameConflict
    db = VoiceDB.load(cfg.voices_path)
    if args.action == "list":
        if args.json:
            print(json.dumps({"path": str(cfg.voices_path), "people": db.summary()}, ensure_ascii=False))
            return 0
        for n in db.names():
            print(f"{n}\tобразцов: {len(db.people[n]['samples'])}")
    elif args.action == "rename":
        if not args.name or not args.new_name:
            print("нужно: meetscribe voices rename <имя> <новое имя> [--merge]", file=sys.stderr)
            return 2
        existing = db.find(args.new_name)
        merging = existing is not None and existing != db.key(args.name)
        if merging and args.merge:
            db.backup()                         # объединение необратимо — прежняя база остаётся в voices.json.bak
        try:
            n = db.rename(args.name, args.new_name, args.merge, cfg.speakers.max_samples_per_person)
        except KeyError:
            print("такого имени нет", file=sys.stderr)
            return 1
        except NameConflict as e:
            print(f"«{e.args[0]}» уже есть в базе. Чтобы объединить образцы, добавьте --merge", file=sys.stderr)
            return 3
        except ValueError as e:
            print(f"ошибка: {e}", file=sys.stderr)
            return 1
        db.save()
        print(json.dumps({"name": db.find(args.new_name) or args.new_name.strip(), "samples": n, "merged": merging},
                         ensure_ascii=False))
    elif args.action == "remove":
        if not args.name:
            print("укажите имя", file=sys.stderr)
            return 2
        if db.key(args.name) is not None:
            db.backup()                         # образцы голоса заново не собрать — прежняя база остаётся в .bak
        if db.remove(args.name):
            db.save()
            print(f"удалён: {args.name}")
        else:
            print("такого имени нет", file=sys.stderr)
            return 1
    return 0


def cmd_bakeoff(cfg: Config, args) -> int:
    from . import bakeoff
    res = bakeoff.run(cfg, Path(args.audio), Path(args.ref), args.backends.split(","),
                      [t for t in (args.terms or "").split(",") if t], Path(args.out))
    for r in res:
        print(json.dumps(r, ensure_ascii=False))
    return 0


def cmd_glossary(cfg: Config, args) -> int:
    """Глоссарий: показать, проверить, создать, найти варианты по эталону, дописать вариант."""
    from . import glossary as gloss
    from .util import nfc
    path = cfg.glossary_path
    if args.action in ("show", "check"):
        info = gloss.info(cfg)
        if args.json:
            print(json.dumps(info, ensure_ascii=False))
        elif not info["ok"]:
            print(f"ошибка в глоссарии: {info['error']}", file=sys.stderr)
        else:
            where = info["path"] if info["exists"] else f"файла {info['path']} ещё нет — глоссарий собран из старых настроек"
            print(f"{where}\nтерминов: {info['terms']}, вариантов: {info['aliases']}, имён: {info['people']}, "
                  f"исключений: {info['exceptions']}"
                  + (f", вариантов «только по смыслу»: {info['context']}" if info.get("context") else ""))
            for extra in info.get("files") or []:
                print(f"дополнение: {extra}")
            for warning in info.get("warnings") or []:
                print(f"замечание: {warning}", file=sys.stderr)
            if args.action == "check":
                _glossary_review(cfg)
        return 0 if info["ok"] else 1
    if args.action == "init":
        if path.exists() and not args.force:
            print(f"глоссарий уже есть: {path} (заменить — с ключом --force)", file=sys.stderr)
            return 1
        try:
            g = gloss.from_settings(cfg.asr.glossary, cfg.asr.replacements)
            if path.exists():
                gloss._backup(path)
            gloss.write(path, g)
        except (gloss.GlossaryError, ValueError, OSError) as e:
            print(f"ошибка: {e}", file=sys.stderr)
            return 1
        print(json.dumps(gloss.info(cfg), ensure_ascii=False) if args.json else
              f"создан {path}: терминов {len(g.terms)} (перенесены из настроек)")
        return 0
    if args.action == "add":
        try:
            if args.exception:
                gloss.add_exception(path, nfc(args.exception))
            elif args.term and args.alias:
                gloss.add_alias(path, nfc(args.term), nfc(args.alias))
            elif args.term:
                gloss.add_alias(path, nfc(args.term), nfc(args.term))      # новый термин без вариантов
            else:
                print("нужно --term <как писать> [--alias <как слышится>] или --exception <слово>", file=sys.stderr)
                return 2
        except (gloss.GlossaryError, OSError) as e:
            print(f"ошибка: {e}", file=sys.stderr)
            return 1
        print(json.dumps(gloss.info(cfg), ensure_ascii=False) if args.json else f"записано в {path}")
        return 0
    if args.action == "apply":
        return _glossary_apply(cfg, args)
    if args.action == "merge":
        return _glossary_merge(cfg, args)
    # mine
    from . import bench, glossary_mine
    if args.from_fixed:
        return _glossary_mine_fixed(cfg, args)
    if not args.ref:
        print("нужен эталон: --ref <текст той же встречи> или --from-fixed <папка с выверенными текстами>",
              file=sys.stderr)
        return 2
    try:
        g = gloss.read(Path(args.glossary).expanduser()) if args.glossary else gloss.load(cfg)
        hyp = _transcript_path(cfg, args.session or args.hyp)
        cands = glossary_mine.mine(bench.load_transcript(hyp), Path(args.ref).expanduser().read_text(encoding="utf-8"), g)
    except (gloss.GlossaryError, bench.BenchError, OSError) as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    shown = [c for c in cands if (args.all or not c["covered"]) and c["score"] >= args.min_score]
    if args.json:
        print(json.dumps(shown, ensure_ascii=False))
        return 0
    if not shown:
        print("новых вариантов не нашлось")
        return 0
    print("сколько  как слышится -> как писать  (сходство)")
    for c in shown:
        marks = ("" if c["known"] else "  [термина нет в глоссарии]") + ("  [уже исправляется]" if c["covered"] else "")
        print(f"{c['count']:>6}  {c['heard']} -> {c['term']}  ({c['score']:.2f}){marks}")
    snip = glossary_mine.snippet(shown)
    if snip:
        print("\nЗаготовка для glossary.yaml (проверьте и вставьте сами — программа глоссарий не меняет):\n" + snip, end="")
    return 0


def _glossary_merge(cfg: Config, args) -> int:
    """Добавить к рабочему глоссарию другой файл: новые термины с комментариями, варианты к общим, имена и
    исключения. Противоречия не решаются за владельца: показываются списком (см. glossary.merge_file)."""
    from . import glossary as gloss
    if not args.session:
        print("нужен файл: meetscribe glossary merge <файл.yaml> [--dry-run]", file=sys.stderr)
        return 2
    other = Path(args.session).expanduser()
    try:
        if other.resolve() == cfg.glossary_path.resolve():
            print("это и есть рабочий глоссарий — сливать не с чем", file=sys.stderr)
            return 2
        res = gloss.merge_file(cfg.glossary_path, other, dry_run=args.dry_run)
    except (gloss.GlossaryError, OSError) as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, ensure_ascii=False))
        return 1 if res["blocking"] else 0
    if res["blocking"]:
        print(f"{res['path']} не изменён: в файлах противоречия — поправьте один из них и повторите", file=sys.stderr)
    elif res["written"]:
        print(f"слито в {res['path']}" + (f" (прежний файл — {res['backup']})" if res["backup"] else ""))
    else:
        print(f"проба: {res['path']} не изменён")
    print(f"терминов добавлено: {len(res['terms_added'])}, вариантов к общим: {res['aliases_added']}, "
          f"имён: {len(res['people_added'])}, исключений: {len(res['exceptions_added'])}"
          + (f", fuzzy: false поставлен у {len(res['fuzzy_set'])}" if res["fuzzy_set"] else ""))
    if res["conflicts"]:
        print("противоречия (программа их не решала):")
        for c in res["conflicts"]:
            print(f"  - {c['text']}")
    for w in res["warnings"]:
        print(f"замечание: {w}", file=sys.stderr)
    return 1 if res["blocking"] else 0


def _glossary_review(cfg: Config) -> None:
    """Что в глоссарии поведёт себя иначе с правилами второй очереди ([postprocess] glossary_v2). Слова из
    глоссария здесь печатаются — это команда владельца в его терминале; в журнал они не идут."""
    from . import glossary as gloss
    from .postprocess import glossary_fix
    try:
        found = glossary_fix.review(gloss.load(cfg))
    except gloss.GlossaryError:
        return
    state = "включены" if cfg.postprocess.glossary_v2 else "выключены ([postprocess] glossary_v2)"
    if not found["dictionary"]:
        print(f"словарь русского языка не установлен ({found['dictionary_problem']}): обычные слова среди "
              "вариантов не проверяются — uv sync --extra text", file=sys.stderr)
    if found["common"]:
        print(f"варианты — обычные слова (с новыми правилами не заменяются; они {state}). Чтобы такое слово правил "
              "проход языковой модели, пометьте его context_only:")
        for alias, term in found["common"]:
            print(f"  {alias} -> {term}")
    if found["short"]:
        print(f"короткие варианты (с новыми правилами — только точное совпадение, без падежных окончаний): "
              + ", ".join(f"{alias} -> {term}" for alias, term in found["short"]))


def _glossary_mine_fixed(cfg: Config, args) -> int:
    """Варианты для глоссария из текстов, которые владелец выверил руками: сырой текст встречи против выверенного.
    Только показывает: в глоссарий программа ничего не пишет."""
    from . import bench, glossary as gloss, glossary_mine
    folder = Path(args.from_fixed).expanduser()
    if not folder.is_dir():
        print(f"нет такой папки: {folder}", file=sys.stderr)
        return 1
    try:
        g = gloss.read(Path(args.glossary).expanduser()) if args.glossary else gloss.load(cfg)
        found, notes = glossary_mine.pair_fixed(folder, cfg.recordings_dir)
        pairs = []
        for fixed, session_dir in found:
            raw = bench.find_transcript(session_dir)       # текст до правок, если он сохранён
            if raw is None:
                notes.append(f"{fixed.name}: у встречи ещё нет стенограммы — пропущен")
                continue
            pairs.append((bench.load_transcript(raw), fixed.read_text(encoding="utf-8")))
        cands = glossary_mine.mine_fixed(pairs, g) if pairs else []
    except (gloss.GlossaryError, bench.BenchError, OSError) as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    shown = [c for c in cands if (args.all or not c["covered"]) and c["score"] >= args.min_score
             and c["meetings"] >= args.min_meetings]
    if args.json:
        print(json.dumps({"meetings": len(pairs), "notes": notes, "candidates": shown}, ensure_ascii=False))
        return 0
    print(f"выверенных текстов, для которых нашлась встреча: {len(pairs)}")
    for note in notes:
        print(f"  {note}", file=sys.stderr)
    if not shown:
        print("новых вариантов не нашлось")
        return 0
    print("встреч  раз  как слышится -> как писать  (сходство)")
    for c in shown:
        marks = ("" if c["known"] else "  [термина нет в глоссарии]") + ("  [уже исправляется]" if c["covered"] else "")
        print(f"{c['meetings']:>6}  {c['count']:>3}  {c['heard']} -> {c['term']}  ({c['score']:.2f}){marks}")
    snip = glossary_mine.snippet(shown)
    if snip:
        print("\nЗаготовка для glossary.yaml (проверьте и вставьте сами — программа глоссарий не меняет):\n" + snip, end="")
    return 0


def _transcript_path(cfg: Config, token: str | None) -> Path:
    """Стенограмма по пути к файлу или по имени встречи (у встречи — текст до правок, если он сохранён)."""
    from . import bench
    if not token:
        raise bench.BenchError("нужна стенограмма: имя встречи или --hyp <файл>")
    p = Path(token).expanduser()
    if p.is_file():
        return p
    found = bench.find_transcript(_session_dir(cfg, token))
    if found is None:
        raise bench.BenchError(f"у встречи {token} ещё нет стенограммы")
    return found


def _glossary_apply(cfg: Config, args) -> int:
    """Применить глоссарий к готовой стенограмме без нового распознавания."""
    from . import postprocess
    from .pipeline import Pipeline
    from .render import render_txt
    from .status import busy_reason
    from .util import read_json, write_json_atomic, write_text_atomic
    if not args.session:
        print("нужно имя встречи", file=sys.stderr)
        return 2
    sd = _session_dir(cfg, args.session)
    name = sd.name
    meeting = read_json(sd / f"{name}.json")
    if not meeting:
        print(f"у встречи {name} нет стенограммы", file=sys.stderr)
        return 1
    busy = busy_reason(sd)
    if busy:
        print(f"{busy} — применить глоссарий можно, когда закончится", file=sys.stderr)
        return 1
    thr = cfg.speakers.min_person_speech_s
    before = render_txt(meeting, thr)
    pipe = Pipeline(cfg, log=lambda m: print(m, file=sys.stderr))
    notes = len(meeting.get("notes", []))
    meeting.setdefault("notes", [])
    result = pipe.postprocess(meeting, llm=args.llm)
    if result is None:
        print("; ".join(meeting["notes"][notes:]) or "глоссарий пуст или правка выключена в настройках", file=sys.stderr)
        return 1
    counts = {s: result.count(s) for s in ("applied", "ask", "rejected")}
    if args.dry_run:
        print(json.dumps({"session": name, "dry_run": True, **counts}, ensure_ascii=False))
        return 0
    if result.fixes:
        old = postprocess.load_fixes(sd)["fixes"]
        if not postprocess.raw_path(sd).exists():
            write_text_atomic(postprocess.raw_path(sd), before)       # текст до самых первых правок
        result.fixes = old + result.fixes
        postprocess.save_fixes(sd, result)
        write_json_atomic(sd / f"{name}.json", meeting)
        write_text_atomic(sd / f"{name}.txt", render_txt(meeting, thr))
        from . import quality
        quality.refresh_quietly(sd, cfg)
    print(json.dumps({"session": name, "dry_run": False, **counts}, ensure_ascii=False))
    return 0


def cmd_bench(cfg: Config, args) -> int:
    """Бенчмарк терминов на фрагменте встречи (bench.py)."""
    from . import bench
    from . import glossary as gloss
    from .textalign import parse_time
    try:
        g = gloss.read(Path(args.glossary).expanduser()) if args.glossary else gloss.load(cfg)
        t0 = parse_time(args.start) if args.start else 0.0
        t1 = parse_time(args.end) if args.end else None
        audio_path = None
        if args.audio:
            audio_path = Path(args.audio).expanduser()
            if not audio_path.exists():
                audio_path = _session_dir(cfg, args.audio)
        systems = [s for s in (args.systems or "").split(",") if s]
        log = lambda m: print(m, file=sys.stderr, flush=True)  # noqa: E731
        if not args.ref:                                    # эталона нет — модели сравниваются между собой
            from . import asrbench
            if args.protocol:
                def find(name: str) -> Path:
                    p = Path(name).expanduser()
                    for cand in (p, Path(args.protocol).expanduser().parent / name):
                        if cand.exists():
                            return cand
                    from .util import nfc
                    started = [d for d in cfg.recordings_dir.glob("*") if d.is_dir() and d.name.startswith(nfc(name))]
                    return started[0] if len(started) == 1 else _session_dir(cfg, name)    # хватает даты и времени
                plan = asrbench.load_protocol(Path(args.protocol).expanduser(), find)
                out = cfg.root / "bench" / Path(args.protocol).stem
            elif audio_path is not None:
                plan = asrbench.even_plan(audio_path, args.windows, args.window_min * 60.0)
                out = cfg.root / "bench" / (audio_path.stem if audio_path.is_file() else audio_path.name)
            else:
                raise bench.BenchError("нужна запись: --audio <папка встречи или файл> или --protocol <файл>; "
                                       "с эталоном — ещё и --ref")
            res = asrbench.run(cfg, plan, g, systems or list(asrbench.DEFAULT_SYSTEMS),
                               Path(args.out).expanduser() if args.out else out, log=log, fresh=args.fresh)
            if args.json:
                print(json.dumps(res, ensure_ascii=False))
            else:
                print(asrbench.report(res))
                print(f"\nотчёт: {res['out']} (bench_consensus.csv, bench_distances.csv, samples.md, тексты по окнам)")
            return 0 if all("error" not in r for r in res["systems"].values()) else 1
        res = bench.run(cfg, audio_path, Path(args.ref).expanduser(), g, systems or ["gigaam", "gigaam+glossary"],
                        t0, t1, Path(args.hyp).expanduser() if args.hyp else None,
                        Path(args.out).expanduser() if args.out else None, log=log)
    except (gloss.GlossaryError, bench.BenchError, ValueError, OSError) as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, ensure_ascii=False))
    else:
        print(bench.table(res))
        print(f"\nотчёт: {res['out']} (bench.csv, bench_terms.csv, тексты систем и разбор правок)")
    return 0 if all("error" not in r for r in res["systems"].values()) else 1


def cmd_bench_summary(cfg: Config, args) -> int:
    """Итоги выдуманной встречи обоими режимами: сколько известных пунктов найдено и что лишнее."""
    from . import sumbench
    try:
        out = Path(args.out).expanduser() if args.out else cfg.root / "bench" / "summary"
        res = sumbench.run(cfg, out, [m for m in (args.modes or "").split(",") if m], args.backend or None, args.words,
                           log=lambda m: print(m, file=sys.stderr, flush=True))
    except ValueError as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False) if args.json else sumbench.report(res) + f"\n\nотчёт: {out}")
    return 0 if all("error" not in r for r in res["modes"].values()) else 1


def cmd_bench_worker(cfg: Config, args) -> int:
    """Одна модель бенчмарка в отдельном процессе (его запускает asrbench.py)."""
    from . import asrbench, stages
    stages.exit_with_parent()
    try:
        asrbench.work_file(cfg, Path(args.task))
    except Exception as e:  # noqa: BLE001 — причину печатает родитель: одной строкой, без трассировки
        print(f"{type(e).__name__}: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_trial(cfg: Config, args) -> int:
    """Модели-кандидаты для бенчмарка (trial.py): что, откуда и сколько качается; скачивание — явной командой."""
    from . import trial
    try:
        if args.action == "download":
            trial.download(args.models, log=lambda m: print(m, file=sys.stderr, flush=True))
        rep = trial.report()
    except (trial.TrialError, OSError) as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    print(json.dumps(rep, ensure_ascii=False) if args.json else trial.describe(rep))
    return 0


def cmd_bench_ref(cfg: Config, args) -> int:
    """Черновик эталона для фрагмента: участок полного эталона, который соответствует времени в стенограмме."""
    from . import bench
    from .textalign import parse_time
    from .util import write_text_atomic
    try:
        utts = bench.load_transcript(_transcript_path(cfg, args.hyp))
        t0 = parse_time(args.start) if args.start else 0.0
        t1 = parse_time(args.end) if args.end else None
        draft, info = bench.ref_draft(Path(args.ref_full).expanduser().read_text(encoding="utf-8"), utts, t0, t1)
    except (bench.BenchError, ValueError, OSError) as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    out = Path(args.out).expanduser()
    write_text_atomic(out, draft)
    print(f"черновик: {out} — слов в эталоне {info['ref_words']}, в стенограмме {info['hyp_words']}, "
          f"совпало {info['matched']} ({info['matched_share']:.0%}). Проверьте начало и конец глазами.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="meetscribe", description=__doc__)
    ap.add_argument("--config", help="путь к config.toml")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor", help="проверить окружение").set_defaults(fn=cmd_doctor)
    p = sub.add_parser("windows", help="показать окна (для подбора правила)")
    p.add_argument("--owner", default="")
    p.set_defaults(fn=cmd_windows)
    p = sub.add_parser("calibrate", help="подобрать правило окна встречи")
    p.add_argument("--owner", default="", help="имя приложения, как в списке окон; по умолчанию — первое из настроек")
    p.set_defaults(fn=cmd_calibrate)
    p = sub.add_parser("watch", help="демон: запись по окну + обработка")
    p.add_argument("--status-json", action="store_true",
                   help="режим для приложения: в stdout только строки JSON о состоянии, журнал — в stderr")
    p.set_defaults(fn=cmd_watch)
    p = sub.add_parser("control", help="команда работающему демону")
    p.add_argument("action", choices=["record-now", "stop", "discard", "pause", "resume", "status"])
    p.add_argument("--minutes", type=int, default=0, help="для pause: на сколько минут")
    p.add_argument("--until-eod", action="store_true", help="для pause: до конца дня")
    p.add_argument("--session", default="", help="для stop/discard: только если сейчас пишется эта сессия")
    p.set_defaults(fn=cmd_control)
    p = sub.add_parser("clips", help="вырезать фрагменты речи спикера (чтобы послушать, кто это)")
    p.add_argument("session")
    p.add_argument("speaker")
    p.add_argument("--n", type=int, default=3)
    p.set_defaults(fn=cmd_clips)
    p = sub.add_parser("who", help="кого на встрече нужно назвать (JSON для окна «Кто это?»)")
    p.add_argument("session")
    p.add_argument("--clips", type=int, default=3, help="сколько фрагментов речи нарезать на спикера (0 — не резать)")
    p.set_defaults(fn=cmd_who)
    p = sub.add_parser("words", help="слова, в которых программа не уверена: вопросы и ответы (окно «Что это за слово?»)")
    p.add_argument("action", choices=["list", "answer"])
    p.add_argument("session")
    p.add_argument("word", nargs="?", help="для answer: слово из вопроса (его id или любая форма)")
    p.add_argument("--to", help="для answer: как писать — слово исправится в стенограмме, вариант уйдёт в глоссарий")
    p.add_argument("--keep", action="store_true", help="для answer: это обычное слово — в исключения глоссария")
    p.add_argument("--skip", action="store_true", help="для answer: не спрашивать у этой встречи")
    p.add_argument("--no-glossary", action="store_true", help="для answer: глоссарий не менять")
    p.add_argument("--no-clips", action="store_true", help="для list: не резать звуковые фрагменты")
    p.add_argument("--json", action="store_true", help="для list: вопросы целиком (слова, реплики, фрагменты)")
    p.set_defaults(fn=cmd_words)
    p = sub.add_parser("config", help="показать или изменить настройки (для окна настроек приложения)")
    p.add_argument("action", choices=["get", "set"])
    p.add_argument("key", nargs="?")
    p.add_argument("value", nargs="?")
    p.set_defaults(fn=cmd_config)
    p = sub.add_parser("process", help="обработать сессию")
    p.add_argument("session")
    p.add_argument("--force", action="store_true",
                   help="заново, даже если стенограмма есть (готовые шаги для того же звука берутся из .stages/)")
    p.add_argument("--fresh", action="store_true", help="заново и без сохранённых шагов: распознать и разделить спикеров снова")
    p.set_defaults(fn=cmd_process)
    p = sub.add_parser("stage", help="служебная: один тяжёлый шаг обработки отдельным процессом")
    p.add_argument("kind", choices=["asr", "diar"])
    p.add_argument("session", help="папка встречи")
    p.add_argument("--wav", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--key", required=True)
    p.set_defaults(fn=cmd_stage)
    p = sub.add_parser("quality", help="отчёт о качестве стенограммы: неуверенные голоса, слова под вопросом")
    p.add_argument("session")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_quality)
    p = sub.add_parser("queue", help="очередь обработки: что идёт, что ждёт, что отложено и почему")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_queue)
    p = sub.add_parser("summary", help="итоги встречи отдельным файлом рядом со стенограммой")
    p.add_argument("session")
    p.add_argument("--backend", default="", choices=["", "claude", "openai", "deepseek", "local"],
                   help="кто пишет: local — модель на этом Mac; claude, openai, deepseek — текст стенограммы "
                        "уходит наружу; по умолчанию — из настроек")
    p.add_argument("--force", action="store_true", help="написать заново (прежние итоги останутся в .bak)")
    p.add_argument("--request", action="store_true", help="не писать самой, а оставить заявку движку")
    p.set_defaults(fn=cmd_summary)
    p = sub.add_parser("summary-backend", help="способ, которым пишутся итоги: проверить связь, сохранить или убрать ключ службы")
    p.add_argument("action", choices=["check", "key", "forget", "terms"],
                   help="check — короткий проверочный запрос; key — ключ службы из stdin в связку ключей; forget — убрать "
                        "ключ; terms — какие термины и имена уйдут способу вместе со стенограммой")
    p.add_argument("backend", help="check и terms: claude, openai, deepseek, local; key и forget: openai, deepseek")
    p.add_argument("--json", action="store_true", help="для terms: ответ одной строкой JSON")
    p.set_defaults(fn=cmd_summary_backend)
    p = sub.add_parser("request", help="поставить заявку на транскрибацию (подхватит демон)")
    p.add_argument("session")
    p.set_defaults(fn=cmd_request)
    sub.add_parser("pending", help="что ждёт обработки").set_defaults(fn=cmd_pending)
    p = sub.add_parser("list", help="список сессий и статусов")
    p.add_argument("--json", action="store_true", help="JSON, от новых к старым")
    p.add_argument("--limit", type=int, default=0)
    p.set_defaults(fn=cmd_list)
    p = sub.add_parser("name", help="назвать спикера: «Спикер 2» -> имя, отпечаток в базу")
    p.add_argument("session")
    p.add_argument("speaker")
    p.add_argument("name")
    p.set_defaults(fn=cmd_name)
    p = sub.add_parser("cleanup", help="сырые дорожки, срок хранения которых вышел (без --delete только показать)")
    p.add_argument("--delete", action="store_true", help="удалить mic.wav/system.wav безвозвратно")
    p.add_argument("--days", type=int, default=None, help="срок вместо [output] raw_keep_days")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_cleanup)
    p = sub.add_parser("trash", help="убрать встречу (или только её аудио) в Корзину — чтобы освободить место")
    p.add_argument("session")
    p.add_argument("--audio", action="store_true",
                   help="только аудио: дорожки, mp3, фрагменты; стенограмма и итоги остаются")
    p.set_defaults(fn=cmd_trash)
    p = sub.add_parser("retitle", help="имя папки встречи «дата время — тема»: тема из календаря или итогов")
    p.add_argument("sessions", nargs="*")
    p.add_argument("--all", action="store_true", help="все встречи в папке записей")
    p.add_argument("--title", default=None, help="своя тема; пустая строка — убрать тему из имени")
    p.add_argument("--ask-model", action="store_true",
                   help="нет темы в календаре и в итогах — пусть модель итогов придумает её по готовым итогам")
    p.add_argument("--dry-run", action="store_true", help="только показать, что получится")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_retitle)
    p = sub.add_parser("compare", help="прогнать модели распознавания по одной записи (тексты в <сессия>/compare/)")
    p.add_argument("session")
    p.add_argument("--models", default="", help="через запятую; по умолчанию все: whisper_mlx,parakeet,gigaam")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_compare)
    p = sub.add_parser("models", help="модели распознавания и модель для итогов: состояние, скачивание, удаление с диска")
    p.add_argument("action", choices=["list", "download", "remove"])
    p.add_argument("model", nargs="?")
    p.add_argument("--json", action="store_true", help="для list: JSON")
    p.add_argument("--progress-json", action="store_true", help="для download: прогресс строками JSON в stdout")
    p.set_defaults(fn=cmd_models)
    p = sub.add_parser("render", help="перерисовать .txt из .json (после смены правил отображения)")
    p.add_argument("session")
    p.set_defaults(fn=cmd_render)
    p = sub.add_parser("voices", help="база голосов")
    p.add_argument("action", choices=["list", "rename", "remove"])
    p.add_argument("name", nargs="?")
    p.add_argument("new_name", nargs="?", help="для rename: новое имя")
    p.add_argument("--merge", action="store_true", help="для rename: если новое имя уже есть — объединить образцы")
    p.add_argument("--json", action="store_true", help="для list: JSON без самих отпечатков")
    p.set_defaults(fn=cmd_voices)
    p = sub.add_parser("bakeoff", help="сравнить ASR-модели")
    p.add_argument("--audio", required=True)
    p.add_argument("--ref", required=True, help="эталонный текст, исправленный вручную")
    p.add_argument("--backends", default="whisper_mlx,parakeet")
    p.add_argument("--terms", default="", help="термины через запятую (сколько нашлось дословно)")
    p.add_argument("--out", default="bakeoff")
    p.set_defaults(fn=cmd_bakeoff)

    p = sub.add_parser("glossary", help="глоссарий терминов: показать, проверить, создать, слить с другим файлом, "
                                        "найти варианты по эталону")
    p.add_argument("action", choices=["show", "check", "init", "mine", "add", "apply", "merge"])
    p.add_argument("session", nargs="?", help="для mine и apply: встреча (имя или путь); для merge: файл глоссария")
    p.add_argument("--ref", help="для mine: эталонный текст той же встречи")
    p.add_argument("--from-fixed", metavar="ПАПКА",
                   help="для mine: папка с текстами встреч, выверенными вручную (в имени файла — дата и время встречи)")
    p.add_argument("--min-meetings", type=int, default=1, help="для mine --from-fixed: вариант встретился не меньше чем в стольких встречах")
    p.add_argument("--hyp", help="для mine: стенограмма файлом (.txt или .json) вместо имени встречи")
    p.add_argument("--glossary", help="для mine: другой файл глоссария")
    p.add_argument("--all", action="store_true", help="для mine: показать и то, что глоссарий уже исправляет")
    p.add_argument("--min-score", type=float, default=0.3, help="для mine: скрыть пары с меньшим сходством")
    p.add_argument("--term", help="для add: как писать")
    p.add_argument("--alias", help="для add: как это слово распознаётся на слух")
    p.add_argument("--exception", help="для add: обычное слово, которое заменять нельзя")
    p.add_argument("--llm", action="store_true", help="для apply: ещё и проход языковой модели")
    p.add_argument("--dry-run", action="store_true", help="для apply и merge: только посчитать, ничего не записывать")
    p.add_argument("--force", action="store_true", help="для init: заменить существующий файл (прежний — в .bak)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_glossary)
    p = sub.add_parser("bench", help="бенчмарк распознавания: с эталоном — WER, полнота терминов, ложные замены; "
                                     "без эталона — оценка по расхождению систем между собой")
    p.add_argument("--audio", help="запись (файл) или встреча (папка или имя): нужна системам, которые распознают заново")
    p.add_argument("--ref", help="эталонный текст фрагмента, выверенный вручную; без него — оценка без эталона")
    p.add_argument("--hyp", help="готовая стенограмма (.txt или .json); по умолчанию — из папки встречи")
    p.add_argument("--glossary", help="файл глоссария; по умолчанию — глоссарий из настроек")
    p.add_argument("--systems",
                   help="через запятую. С эталоном: gigaam, gigaam+glossary, gigaam+glossary+llm, gigaam+norm, "
                        "whisper_prompt, whisper, parakeet (по умолчанию первые две). Без эталона: "
                        "<модель>[+glossary][+norm], модели — gigaam, parakeet, whisper и кандидаты из "
                        "`meetscribe trial` (gigaam_v4_rnnt, gigaam_v4_ctc, у обоих есть _raw; qwen3_asr_0.6b)")
    p.add_argument("--protocol", help="без эталона: файл .yaml со списком записей и окон (несколько встреч сразу)")
    p.add_argument("--fresh", action="store_true", help="без эталона: распознать заново, не беря готовое из папки отчёта")
    p.add_argument("--windows", type=int, default=3, help="без эталона: сколько окон взять по встрече")
    p.add_argument("--window-min", type=float, default=5.0, help="без эталона: длина окна, минут (обычно 4–6)")
    p.add_argument("--from", dest="start", help="начало фрагмента: 12:30, 1:02:30 или секунды")
    p.add_argument("--to", dest="end", help="конец фрагмента")
    p.add_argument("--out", help="папка отчёта; по умолчанию — bench рядом с эталоном")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_bench)
    p = sub.add_parser("bench-summary", help="бенчмарк итогов на выдуманной встрече: сколько известных решений и задач "
                                             "найдено, верны ли исполнитель и срок, что попало лишнего")
    p.add_argument("--modes", help="режимы через запятую: classic, v2 (по умолчанию оба)")
    p.add_argument("--backend", choices=["claude", "openai", "deepseek", "local"],
                   help="кто пишет итоги; по умолчанию — как в настройках")
    p.add_argument("--words", type=int, default=3600, help="длина встречи в словах")
    p.add_argument("--out", help="папка отчёта; по умолчанию bench/summary")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_bench_summary)

    p = sub.add_parser("bench-worker", help=argparse.SUPPRESS)
    p.add_argument("task")
    p.set_defaults(fn=cmd_bench_worker)
    p = sub.add_parser("trial", help="модели-кандидаты для бенчмарка: что и откуда качается; download — скачать")
    p.add_argument("action", nargs="?", choices=["list", "download"], default="list")
    p.add_argument("models", nargs="*")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_trial)
    p = sub.add_parser("bench-ref", help="черновик эталона для фрагмента: вырезать участок из полного эталона без таймкодов")
    p.add_argument("--ref-full", required=True, help="полный эталонный текст встречи")
    p.add_argument("--hyp", required=True, help="стенограмма той же встречи: файл или имя встречи")
    p.add_argument("--from", dest="start", help="начало фрагмента")
    p.add_argument("--to", dest="end", help="конец фрагмента")
    p.add_argument("--out", required=True, help="куда записать черновик")
    p.set_defaults(fn=cmd_bench_ref)

    args = ap.parse_args(argv)
    if args.config:
        # Дочерние процессы (обработка сессии) должны читать тот же конфиг, что и демон.
        os.environ["MEETSCRIBE_CONFIG"] = str(Path(args.config).expanduser().resolve())
    cfg = load_config(Path(args.config) if args.config else None)
    return args.fn(cfg, args)


if __name__ == "__main__":
    raise SystemExit(main())
