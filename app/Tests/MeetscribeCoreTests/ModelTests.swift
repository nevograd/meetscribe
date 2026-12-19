import Foundation
import Testing
@testable import MeetscribeCore

@Suite struct EngineJSON {
    // Образцы — настоящий вывод движка на синтетической встрече (пути сокращены).
    @Test func listJSON() throws {
        let json = #"[{"session": "2026-12-03_2030", "dir": "/r/2026-12-03_2030", "state": "done", "message": "11 реплик, спикеров: 3, неопознано: 2", "unknown_speakers": 2, "low_speech_speakers": 0, "txt": "/r/2026-12-03_2030/2026-12-03_2030.txt", "mp3": "/r/2026-12-03_2030/2026-12-03_2030.mp3"}, {"session": "2026-12-04_1100", "dir": "/r/2026-12-04_1100", "state": null, "message": "", "unknown_speakers": 0, "low_speech_speakers": 0, "txt": null, "mp3": null}]"#
        let list = try JSONDecoder().decode([SessionInfo].self, from: Data(json.utf8))
        #expect(list.count == 2 && list[0].unknownSpeakers == 2 && list[0].hasUnnamed)
        #expect(list[0].summary == "11 реплик, спикеров: 3, неопознано: 2")
        #expect(list[1].state == nil && list[1].summary == "нет статуса" && !list[1].hasUnnamed)
    }

    @Test func whoJSON() throws {
        let json = #"{"session": "2026-12-03_2030", "dir": "/r/2026-12-03_2030", "txt": "/r/2026-12-03_2030/2026-12-03_2030.txt", "speakers": [{"key": "SPEAKER_01", "label": "Спикер 2", "speech_s": 250.4, "status": "uncertain", "candidate": "Иван", "score": 0.58, "low_speech": false, "clips": [{"path": "/r/2026-12-03_2030/clips/SPEAKER_01_1.mp3", "start": 9.8, "end": 17.8, "text": "Давайте обсудим сроки."}]}, {"key": "SPEAKER_00", "label": "Спикер 1", "speech_s": 3.8, "status": "unknown", "candidate": null, "score": 0.0, "low_speech": true, "clips": []}], "known_names": ["Иван", "Мария"]}"#
        let who = try JSONDecoder().decode(WhoResult.self, from: Data(json.utf8))
        #expect(who.speakers.count == 2 && who.knownNames == ["Иван", "Мария"])
        #expect(who.speakers[0].title == "Спикер 2 — 4:10 речи")
        #expect(who.speakers[0].candidateText == "похоже на: Иван, 58%")
        #expect(who.speakers[0].clips[0].text == "Давайте обсудим сроки.")
        #expect(who.speakers[1].lowSpeech && who.speakers[1].candidateText == nil)
    }

    @Test func nameJSON() throws {
        let ok = try JSONDecoder().decode(NameResult.self, from: Data(#"{"speaker": "SPEAKER_01", "name": "Иван", "samples_in_db": 3, "warnings": []}"#.utf8))
        #expect(ok.samplesInDb == 3 && ok.warnings.isEmpty)
        let low = try JSONDecoder().decode(NameResult.self, from: Data(#"{"speaker": "SPEAKER_00", "name": "Мария", "samples_in_db": null, "warnings": ["мало речи (4 с < 10 с): в базу голосов не записан, имя проставлено только в стенограмме"]}"#.utf8))
        #expect(low.samplesInDb == nil && low.warnings.count == 1)
    }

    @Test func configJSON() throws {
        let json = #"{"config": "/p/config.toml", "values": {"paths.recordings": "../recordings", "speakers.self_name": "Матвей", "watch.auto_record": true, "watch.auto_process": true, "output.delete_raw": false, "apps": [{"key": "calls", "name": "Созвон", "owner_name": "Созвон", "bundle_id": "com.example.calls", "title_regex": "", "exclude_title_regex": "^Созвон$", "min_width": 300, "min_height": 200, "layer": 0, "require_on_screen": false, "enabled": true, "configured": true}, {"key": "standup", "name": "Планёрка", "owner_name": "planerka", "bundle_id": "", "title_regex": "^Планёрка: ", "exclude_title_regex": "", "min_width": 300, "min_height": 200, "layer": -1, "require_on_screen": false, "enabled": false, "configured": false}], "paths.voices": "../voices/voices.json", "recordings_dir": "/p/recordings", "voices_path": "/p/voices/voices.json"}, "editable": ["output.delete_raw", "paths.recordings", "speakers.self_name", "watch.auto_process", "watch.auto_record"]}"#
        let c = try JSONDecoder().decode(ConfigSnapshot.self, from: Data(json.utf8))
        #expect(c.string("speakers.self_name") == "Матвей" && c.bool("watch.auto_record") && !c.bool("output.delete_raw"))
        #expect(c.apps.map(\.key) == ["calls", "standup"] && c.apps[0].enabledKey == "apps.calls.enabled")
        #expect(c.apps[0] == MeetingApp(key: "calls", name: "Созвон", bundleID: "com.example.calls", excludeTitleRegex: "^Созвон$"))
        #expect(c.apps[0].rule == "любое окно, кроме «^Созвон$», не мельче 300×200, слой 0")
        #expect(!c.apps[1].enabled && !c.apps[1].configured && c.apps[1].rule == "заголовок подходит под «^Планёрка: », не мельче 300×200")
        #expect(c.string("recordings_dir") == "/p/recordings" && c.editable.contains("paths.recordings"))
    }

    @Test func sessionNames() {
        #expect(SessionInfo.prettyName("2026-12-04_1426") == "04.12.2026 14:26")
        #expect(SessionInfo.prettyName("2026-12-04_1426_2") == "04.12.2026 14:26 (2)")
        #expect(SessionInfo.prettyName("test-20260101-120000") == "test-20260101-120000")
        #expect(SessionInfo.prettyName("планёрка") == "планёрка")
        // новый вид: «дата время — тема» (решение 12.12.2026)
        #expect(SessionInfo.prettyName("2026-12-08 11.02") == "08.12.2026 11:02")
        #expect(SessionInfo.prettyName("2026-12-08 11.02 — Планёрка по Mango") == "08.12.2026 11:02 — Планёрка по Mango")
        #expect(SessionInfo.prettyName("2026-12-08 11.02 — Планёрка (2)") == "08.12.2026 11:02 — Планёрка (2)")
        let long = SessionInfo.prettyName("2026-12-08 11.02 — " + String(repeating: "апельсин ", count: 10), maxTitle: 20)
        #expect(long.hasPrefix("08.12.2026 11:02 — апельсин") && long.hasSuffix("…") && long.count <= 16 + 3 + 20 + 1)
        #expect(SessionInfo.prettyName("2026-12-08 11.0x") == "2026-12-08 11.0x")
    }
}

@Suite struct EnginePlumbing {
    @Test func engineConfigPrecedence() {
        let info: [String: Any] = ["MeetscribePython": "/venv/bin/python", "MeetscribeConfig": "/proj/config.toml"]
        #expect(EngineConfig.resolve(env: [:], info: info, home: "/Users/x")
                == EngineConfig(python: "/venv/bin/python", configPath: "/proj/config.toml"))
        #expect(EngineConfig.resolve(env: ["MEETSCRIBE_CONFIG": "/tmp/c.toml"], info: info, home: "/Users/x").configPath == "/tmp/c.toml")
        let d = EngineConfig.resolve(env: [:], info: [:], home: "/Users/x")
        #expect(d.python == "/Users/x/.local/share/meetscribe-venv/bin/python")
        #expect(d.arguments(["watch", "--status-json"]) == ["-m", "meetscribe", "--config", d.configPath, "watch", "--status-json"])
    }

    @Test func childEnvironmentHasHomebrewAndUnbufferedOutput() {
        let c = EngineConfig(python: "/p", configPath: "/c.toml")
        let env = c.environment(base: ["PATH": "/usr/bin:/bin", "HOME": "/Users/x"])
        #expect(env["PATH"] == "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin:/usr/sbin:/sbin")
        #expect(env["PYTHONUNBUFFERED"] == "1" && env["MEETSCRIBE_CONFIG"] == "/c.toml" && env["HOME"] == "/Users/x")
        #expect(c.environment(base: [:])["PATH"]?.hasPrefix("/opt/homebrew/bin") == true)
    }

    @Test func lineBufferSurvivesSplitCyrillic() {
        var b = LineBuffer()
        let bytes = Array(#"{"state":"idle","message":"жду встречу"}"#.utf8) + [0x0A] + Array("хвост".utf8)
        var lines: [String] = []
        for chunk in stride(from: 0, to: bytes.count, by: 3) {          // 3 байта — рвём двухбайтовые буквы
            lines += b.feed(Data(bytes[chunk..<min(chunk + 3, bytes.count)]))
        }
        #expect(lines == [#"{"state":"idle","message":"жду встречу"}"#])
        #expect(EngineStatus.parse(line: lines[0])?.message == "жду встречу")
        #expect(b.flush() == "хвост" && b.flush() == nil)
        #expect(b.feed(Data("a\nb\n\nc".utf8)) == ["a", "b", ""])
    }
}

@Suite struct Menu {
    let sessions = [
        SessionInfo(session: "2026-12-04_1426", dir: "/r/a", state: "done", message: "29 реплик, спикеров: 2, неопознано: 1, с малой речью: 1",
                    unknownSpeakers: 1, lowSpeechSpeakers: 1, txt: "/r/a/a.txt", mp3: "/r/a/a.mp3", audioBytes: 1_634_000_000),
        SessionInfo(session: "2026-12-03_1530", dir: "/r/b", state: "recorded"),
    ]

    func titles(_ items: [MenuEntry]) -> [String] { items.flatMap { $0.dump() } }

    @Test func idleMenu() throws {
        let tz = try #require(TimeZone(identifier: "Europe/Moscow"))
        let items = MenuModel.build(status: EngineStatus(state: .idle, autoRecord: true), engineStopped: nil,
                                    sessions: sessions, timeZone: tz)
        #expect(titles(items) == [
            "Жду встречу  (неактивен)",
            "────",
            "Записать сейчас",
            "Пауза автозаписи",
            "    На 1 час",
            "    До конца дня",
            "    Выключить (пока не включу сам)",
            "────",
            "Последние встречи",
            "    04.12.2026 14:26 — 29 реплик, спикеров: 2, неопознано: 1, с малой речью: 1",
            "        Открыть стенограмму",
            "        Открыть запись (mp3)",
            "        Показать в Finder",
            "        Кто это?…",
            "        Написать итоги",
            "        ────",
            "        Удалить все аудио (1,6 ГБ)…",
            "        Удалить встречу…",
            "    03.12.2026 15:30 — ждёт обработки",
            "        Показать в Finder",
            "        ────",
            "        Удалить встречу…",
            "Кто это?… (04.12.2026 14:26, не названо: 1)",
            "Открыть папку записей",
            "────",
            "Настройки…",
            "Журнал",
            "────",
            "Выход",
        ])
        #expect(items.first { $0.title.hasPrefix("Кто это?") }?.action == .who(session: "2026-12-04_1426"))
        let a = try #require(items.first { $0.title == "Последние встречи" }?.children[0].children)
        #expect(a.first { $0.title.hasPrefix("Удалить все аудио") }?.action == .trashAudio(session: "2026-12-04_1426"))
        #expect(a.last?.action == .trashMeeting(session: "2026-12-04_1426"))
    }

    @Test func removalEntries() {
        func sub(_ s: SessionInfo) -> [String] { MenuModel.removalEntries(s).flatMap { $0.dump() } }
        var s = SessionInfo(session: "2026-12-04_1426", dir: "/r/a", state: "done", txt: "/r/a/a.txt", audioBytes: 557_000_000)
        #expect(sub(s) == ["────", "Удалить все аудио (557 МБ)…", "Удалить встречу…"])
        s.audioBytes = 0                                                  // аудио уже в Корзине
        #expect(sub(s) == ["────", "Аудио удалено  (неактивен)", "Удалить встречу…"])
        s.audioBytes = nil                                                // движок не сообщил размер
        #expect(sub(s) == ["────", "Удалить все аудио…", "Удалить встречу…"])
        s.summaryState = "running"                                        // пишутся итоги — встречу не трогаем
        #expect(sub(s) == ["────", "Удалить все аудио…  (неактивен)", "Удалить встречу…  (неактивен)"])
        for state in ["recording", "running"] {
            #expect(sub(SessionInfo(session: "x", dir: "/r/x", state: state)) == ["────", "Удалить встречу…  (неактивен)"])
        }
        // без стенограммы звук — всё, что есть у встречи: удалить можно только встречу целиком
        #expect(sub(SessionInfo(session: "x", dir: "/r/x", state: "error", audioBytes: 10)) == ["────", "Удалить встречу…"])
    }

    @Test func removalPrompts() {
        let audio = RemovalPrompt.make(session: "2026-12-04_1426", audioOnly: true, audioBytes: 1_634_000_000)
        #expect(audio.title == "Удалить аудио встречи 04.12.2026 14:26?" && audio.button == "Удалить аудио")
        #expect(audio.body.contains("— 1,6 ГБ") && audio.body.contains("Стенограмма и итоги останутся")
                && audio.body.contains("Корзину"))
        let meeting = RemovalPrompt.make(session: "2026-12-04_1426", audioOnly: false)
        #expect(meeting.title == "Удалить встречу 04.12.2026 14:26?" && meeting.button == "Удалить встречу")
        #expect(meeting.body.contains("запись, стенограмма и итоги") && meeting.body.contains("Корзину"))
    }

    @Test func recordingMenu() throws {
        let now = try #require(StatusPresenter.parseDate("2026-12-04T11:23:15+03:00"))
        let s = EngineStatus(state: .recording, session: "2026-12-04_1100", since: "2026-12-04T11:00:00+03:00", autoRecord: true)
        let t = titles(MenuModel.build(status: s, engineStopped: nil, sessions: [], now: now))
        #expect(t[0] == "● Запись 00:23:15  (неактивен)" && t[1] == "Сессия 2026-12-04_1100  (неактивен)")
        #expect(t.contains("Остановить запись") && !t.contains("Записать сейчас"))
        #expect(t.contains("Последние встречи: пока нет  (неактивен)") && t.contains("Кто это?… (все названы)  (неактивен)"))
        #expect(t.last == "Выход (запись будет остановлена и сохранена)")
    }

    @Test func queueShowsWhatWaitsAndWhy() throws {
        let line = #"{"state": "recording", "session": "2026-12-04_1100", "since": "2026-12-04T11:00:00+03:00", "auto_record": true, "meeting": "идёт встреча", "queue": [{"session": "2026-12-03_1530", "job": "transcript", "state": "deferred", "message": "", "reason": "идёт встреча"}, {"session": "2026-12-02_1000", "job": "summary", "state": "waiting", "message": null, "reason": null}]}"#
        let s = try #require(EngineStatus.parse(line: line))
        #expect(s.meeting == "идёт встреча" && s.queue?.count == 2)
        let menu = MenuModel.build(status: s, engineStopped: nil, sessions: [])
        let entry = try #require(menu.first { $0.title.hasPrefix("Очередь обработки") })
        #expect(entry.title == "Очередь обработки: 2 — ждёт: идёт встреча")
        #expect(entry.children.map(\.title) == ["03.12.2026 15:30: стенограмма — отложено (идёт встреча)",
                                                "02.12.2026 10:00: итоги — в очереди"])
        // одна идущая работа видна в строке статуса — отдельный пункт не нужен; старый движок об очереди молчит
        let one = EngineStatus(state: .processing, session: "2026-12-03_1530", queue: [QueueItem(session: "2026-12-03_1530", job: "transcript", state: "running")])
        #expect(!titles(MenuModel.build(status: one, engineStopped: nil, sessions: [])).contains { $0.hasPrefix("Очередь") })
        #expect(!titles(MenuModel.build(status: EngineStatus(state: .idle), engineStopped: nil, sessions: [])).contains { $0.hasPrefix("Очередь") })
    }

    @Test func deferredWorkSaysWhy() throws {
        let s = try #require(EngineStatus.parse(line: #"{"state":"processing","session":"2026-12-04_1100","progress":0.35,"message":"отложено: мало свободной памяти"}"#))
        #expect(StatusPresenter.line(s) == "Обработка 2026-12-04_1100: отложено — мало свободной памяти")
        var t = s
        t.job = "summary"
        #expect(StatusPresenter.line(t) == "Итоги 2026-12-04_1100: отложено — мало свободной памяти")
    }

    @Test func qualitySettingsAreKnownOnlyToNewEngine() throws {
        let new = try JSONDecoder().decode(ConfigSnapshot.self, from: Data(#"{"config": "/c", "values": {"summary.mode": "v2", "speakers.weak_voice_threshold": 0.65}, "editable": []}"#.utf8))
        #expect(new.has("summary.mode") && new.double("speakers.weak_voice_threshold") == 0.65)
        let old = try JSONDecoder().decode(ConfigSnapshot.self, from: Data(#"{"config": "/c", "values": {}, "editable": []}"#.utf8))
        #expect(!old.has("summary.mode") && old.double("speakers.weak_voice_threshold") == 0)
    }

    @Test func pausedAndDisabled() {
        let paused = titles(MenuModel.build(status: EngineStatus(state: .idle, pausedUntil: "forever", autoRecord: true),
                                             engineStopped: nil, sessions: []))
        #expect(paused[0].hasPrefix("Автозапись на паузе") && paused.contains("Возобновить автозапись") && !paused.contains("Пауза автозаписи"))
        let off = titles(MenuModel.build(status: EngineStatus(state: .idle, autoRecord: false), engineStopped: nil, sessions: []))
        #expect(off.contains("Автозапись выключена в настройках  (неактивен)") && off.contains("Записать сейчас"))
    }

    @Test func engineStoppedAndMissingPermissions() {
        let items = MenuModel.build(status: EngineStatus(state: .idle), engineStopped: "движок упал 3 раза подряд (последний код 1)",
                                    sessions: [], permissions: Permissions(screenRecording: false, microphone: false))
        let t = titles(items)
        #expect(t[0] == "Движок остановлен: движок упал 3 раза подряд (последний код 1)  (неактивен)")
        #expect(t[1] == "Перезапустить движок")
        #expect(t.contains("⚠ Нет разрешения «Запись экрана» — открыть настройки…"))
        #expect(t.contains("⚠ Нет разрешения «Микрофон» — открыть настройки…"))
        #expect(t.contains("Записать сейчас  (неактивен)") && t.contains("Журнал") && t.contains("Настройки…"))
        let starting = titles(MenuModel.build(status: nil, engineStopped: nil, sessions: []))
        #expect(starting[0] == "Запускаю движок…  (неактивен)" && starting.contains("Записать сейчас  (неактивен)"))
    }

    @Test func onlyFiveRecentAndLowSpeechAloneDoesNotNag() {
        var many = (1...7).map { SessionInfo(session: "2026-12-0\($0)_1000", dir: "/r/\($0)", state: "done", txt: "/t") }
        many[0].lowSpeechSpeakers = 2                                   // только «мало речи» — не зовём называть
        let items = MenuModel.build(status: EngineStatus(state: .idle), engineStopped: nil, sessions: many)
        let recent = items.first { $0.title == "Последние встречи" }
        #expect(recent?.children.count == 5)
        #expect(recent?.children[0].children.contains { $0.title == "Кто это?…" } == true)   // но послушать и подписать можно
        #expect(recent?.children[1].children.contains { $0.title == "Кто это?…" } == false)
        #expect(items.contains { $0.title == "Кто это?… (все названы)" })
    }
}

@Suite struct SettingsJSON {
    // Образцы — настоящий вывод `meetscribe models list --json`, `voices list --json`, `config get` (сокращён).
    static let models = #"{"selected": "whisper_mlx", "models": [{"id": "whisper_mlx", "title": "Whisper large-v3-turbo", "repo": "mlx-community/whisper-large-v3-turbo", "note": "MLX. Многоязычная, учитывает список терминов.", "uses_glossary": true, "selected": true, "installed": true, "install_hint": "uv sync --extra whisper", "downloaded": true, "size_bytes": 1613978493, "expected_bytes": 1614000000, "verified": {"ok": true, "error": null, "audio_s": 294.6, "asr_s": 141.0, "speed_x": 4.2, "words_total": 663, "utterances": 29, "session": "test-20260101-120000", "checked_at": "2026-12-04T17:41:02+03:00"}, "last_check": {"ok": true, "error": null, "audio_s": 294.6, "asr_s": 141.0, "speed_x": 4.2, "words_total": 663, "utterances": 29, "session": "test-20260101-120000", "checked_at": "2026-12-04T17:41:02+03:00"}}, {"id": "parakeet", "title": "Parakeet TDT v3", "repo": "mlx-community/parakeet-tdt-0.6b-v3", "note": "MLX.", "uses_glossary": false, "selected": false, "installed": false, "install_hint": "uv sync --extra parakeet", "downloaded": false, "size_bytes": null, "expected_bytes": 2509000000, "verified": null, "last_check": {"ok": false, "error": "RuntimeError: не взлетело", "audio_s": null, "asr_s": null, "speed_x": null, "words_total": null, "utterances": null, "session": "test-20260101-120000", "checked_at": "2026-12-04T17:45:00+03:00"}}, {"id": "gigaam", "title": "GigaAM v3 (e2e, с пунктуацией)", "repo": "istupakov/gigaam-v3-onnx", "note": "ONNX.", "uses_glossary": false, "selected": false, "installed": true, "install_hint": "uv sync --extra gigaam", "downloaded": false, "size_bytes": null, "expected_bytes": 895000000, "verified": null, "last_check": null}]}"#

    @Test func modelList() throws {
        let list = try JSONDecoder().decode(ModelList.self, from: Data(Self.models.utf8))
        let tz = TimeZone(identifier: "Europe/Moscow")!
        #expect(list.selected == "whisper_mlx" && list.models.map(\.id) == ["whisper_mlx", "parakeet", "gigaam"])
        let w = list.models[0]
        #expect(w.selected && w.downloaded && w.isVerified && w.usesGlossary && w.blocker == nil)
        #expect(w.sizeText == "скачана, 1,6 ГБ")
        #expect(w.checkText(timeZone: tz) == "прошла проверочный прогон: 04.12.2026, запись test-20260101-120000, 663 слов, распознавание заняло 2:21 (в 4,2 раза быстрее звука)")
        let p = list.models[1]
        #expect(!p.isVerified && !p.downloaded && p.sizeText == "не скачана, ≈ 2,5 ГБ")
        #expect(p.blocker == "не установлен пакет Python: uv sync --extra parakeet")
        #expect(p.checkText(timeZone: tz) == "проверочный прогон не прошла: RuntimeError: не взлетело")
        let g = list.models[2]
        #expect(!g.isVerified && g.sizeText == "не скачана, ≈ 895 МБ" && g.checkText(timeZone: tz) == "проверочного прогона не было")
    }

    /// Отметка «проверена» — только при ok == true в поле verified; запись о неудачном прогоне её не даёт.
    @Test func verifiedNeedsPassedRun() throws {
        var m = try JSONDecoder().decode(ModelList.self, from: Data(Self.models.utf8)).models[0]
        m.verified = nil
        #expect(!m.isVerified)
        m.verified = ModelCheck(ok: false, error: "сломалась", session: nil, audioS: nil, asrS: nil, speedX: nil,
                                wordsTotal: nil, utterances: nil, checkedAt: nil)
        #expect(!m.isVerified)
    }

    @Test func bytes() {
        #expect(ByteFormat.text(0) == "0 Б" && ByteFormat.text(1500) == "2 КБ" && ByteFormat.text(894_738_353) == "895 МБ")
        #expect(ByteFormat.text(999_700_000) == "1,0 ГБ" && ByteFormat.text(2_509_044_141) == "2,5 ГБ")
        #expect(ByteFormat.text(-5) == "0 Б")
    }

    @Test func downloadProgress() {
        let p = DownloadProgress.parse(line: #"{"model": "gigaam", "phase": "download", "done": 314065309, "total": 894739424}"#)
        #expect(p?.model == "gigaam" && p?.phase == "download" && p?.text == "314 МБ из 895 МБ, 35%")
        #expect(abs((p?.fraction ?? 0) - 0.351) < 0.001)
        let start = DownloadProgress.parse(line: #"{"model": "gigaam", "phase": "download", "done": 0, "total": 0}"#)
        #expect(start?.fraction == nil && start?.text == "подключаюсь…")
        let err = DownloadProgress.parse(line: #"{"model": "parakeet", "phase": "error", "message": "скачивание не удалось: сеть"}"#)
        #expect(err?.phase == "error" && err?.message == "скачивание не удалось: сеть" && err?.done == nil)
        #expect(DownloadProgress.parse(line: #"{"model": "parakeet", "phase": "cancelled"}"#)?.phase == "cancelled")
        #expect(DownloadProgress.parse(line: "Fetching 6 files: 17%") == nil && DownloadProgress.parse(line: "") == nil)
        let over = DownloadProgress(model: "x", phase: "download", done: 120, total: 100)
        #expect(over.fraction == 1)
    }

    @Test func people() throws {
        let json = #"{"path": "/v/voices.json", "people": [{"name": "Борис", "samples": 1, "speech_s": 88.1, "last_added": "2026-12-04T14:03:11+00:00", "sources": ["test-20260101-120000"]}, {"name": "Иван", "samples": 3, "speech_s": 250.0, "last_added": null, "sources": []}]}"#
        let list = try JSONDecoder().decode(PeopleList.self, from: Data(json.utf8))
        #expect(list.people.count == 2 && list.path == "/v/voices.json")
        #expect(list.people[0].detail == "образцов голоса: 1 · 1:28 речи · встреч: 1")
        #expect(list.people[1].detail == "образцов голоса: 3 · 4:10 речи" && list.people[1].lastAdded == nil)
        let r = try JSONDecoder().decode(RenameResult.self, from: Data(#"{"name": "Мария", "samples": 2, "merged": true}"#.utf8))
        #expect(r.merged && r.samples == 2 && r.name == "Мария")
    }

    @Test func meetingAppsFromOldOrBrokenSnapshot() throws {
        // движок прежней версии не отдаёт apps — окно настроек открывается с пустым списком
        let old = try JSONDecoder().decode(ConfigSnapshot.self, from: Data(#"{"config": "/p", "values": {"app.bundle_id": "x"}, "editable": []}"#.utf8))
        #expect(old.apps.isEmpty)
        let odd = try JSONDecoder().decode(ConfigSnapshot.self, from: Data(#"{"config": "/p", "values": {"apps": [{"name": "без ключа"}, {"key": "k"}, 5]}, "editable": []}"#.utf8))
        #expect(odd.apps == [MeetingApp(key: "k", name: "k", minWidth: 0, minHeight: 0)])
    }

    @Test func sessionAppInMenuAndNotice() throws {
        let list = try JSONDecoder().decode([SessionInfo].self, from: Data(#"[{"session": "2026-12-05_1000", "dir": "/r/a", "app": "Планёрка", "state": "done", "message": "12 реплик", "txt": "/t"}, {"session": "2026-12-04_0900", "dir": "/r/b", "app": null, "state": "recorded"}, {"session": "2026-12-03_0900", "dir": "/r/c", "state": "done", "txt": "/t"}]"#.utf8))
        #expect(list.map(\.app) == ["Планёрка", nil, nil])
        #expect(list.map(\.menuTitle) == ["05.12.2026 10:00, Планёрка — 12 реплик", "04.12.2026 09:00 — ждёт обработки", "03.12.2026 09:00 — стенограмма готова"])
        let items = MenuModel.build(status: EngineStatus(state: .idle), engineStopped: nil, sessions: list)
        #expect(items.first { $0.title == "Последние встречи" }?.children.first?.title == "05.12.2026 10:00, Планёрка — 12 реплик")
        let started = try JSONDecoder().decode(EngineStatus.self, from: Data(#"{"state": "recording", "session": "2026-12-05_1000", "app": "Планёрка", "event": "recording_started", "data": {"session": "2026-12-05_1000", "manual": false, "app": "Планёрка"}}"#.utf8))
        #expect(Notice.from(started)?.body == "Идёт встреча. Приложение: Планёрка.")
        let plain = try JSONDecoder().decode(EngineStatus.self, from: Data(#"{"state": "recording", "event": "recording_started", "data": {"session": "s", "manual": true}}"#.utf8))
        #expect(Notice.from(plain)?.body == "Записываю по вашей команде.")
    }

    /// Итоги встречи в списке встреч: что показывает меню в каждом состоянии и какую заявку шлёт.
    @Test func summaryInMenu() throws {
        let json = #"[{"session": "2026-12-06_1000", "dir": "/r/a", "state": "done", "txt": "/t", "summary": "/r/a/a_итоги.md", "summary_state": "done", "summary_message": ""}, {"session": "2026-12-05_1000", "dir": "/r/b", "state": "done", "txt": "/t", "summary": null, "summary_state": null, "summary_message": ""}, {"session": "2026-12-04_1000", "dir": "/r/c", "state": "done", "txt": "/t", "summary": null, "summary_state": "queued"}, {"session": "2026-12-03_1000", "dir": "/r/d", "state": "done", "txt": "/t", "summary": null, "summary_state": "running", "summary_message": "пишу итоги"}, {"session": "2026-12-02_1000", "dir": "/r/e", "state": "done", "txt": "/t", "summary": null, "summary_state": "error", "summary_message": "программа «claude» не найдена"}, {"session": "2026-12-01_1000", "dir": "/r/f", "state": "recorded", "summary": null, "summary_state": null}]"#
        let list = try JSONDecoder().decode([SessionInfo].self, from: Data(json.utf8))
        #expect(list.map(\.summaryPath) == ["/r/a/a_итоги.md", nil, nil, nil, nil, nil])
        // пункты до черты; после неё — «Удалить все аудио» и «Удалить встречу» (их проверяет removalEntries)
        func head(_ s: SessionInfo) -> [MenuEntry] { Array(MenuModel.sessionEntry(s).children.prefix { !$0.isSeparator }) }
        let entries = list.map(head)
        func titles(_ i: Int) -> [String] { entries[i].flatMap { $0.dump() } }
        #expect(titles(0) == ["Открыть стенограмму", "Открыть итоги", "Показать в Finder", "Написать итоги заново"])
        #expect(entries[0][1].action == .open(path: "/r/a/a_итоги.md"))
        #expect(entries[0].last?.action == .summarize(session: "2026-12-06_1000", force: true))
        #expect(titles(1).last == "Написать итоги" && entries[1].last?.action == .summarize(session: "2026-12-05_1000", force: false))
        #expect(titles(2).last == "Итоги в очереди…  (неактивен)" && titles(3).last == "Итоги пишутся…  (неактивен)")
        #expect(Array(titles(4).suffix(2)) == ["Итоги не получились: программа «claude» не найдена  (неактивен)", "Написать итоги ещё раз"])
        #expect(entries[4].last?.action == .summarize(session: "2026-12-02_1000", force: false))
        #expect(titles(5) == ["Показать в Finder"])                       // без стенограммы итоги писать не из чего
        // слишком короткая встреча: итогов нет и писать их не предлагаем; файл, написанный руками, открывается
        var short = list[1]
        short.summaryState = "skipped"
        short.summaryMessage = "в стенограмме 10 слов — итоги писать не из чего"
        #expect(head(short).last?.dump() == ["Итогов нет: в стенограмме 10 слов — итоги писать не из чего  (неактивен)"])
        // движок прежней версии полей не отдаёт — меню просто предлагает написать итоги
        let old = try JSONDecoder().decode([SessionInfo].self, from: Data(#"[{"session": "s", "dir": "/r", "state": "done", "txt": "/t"}]"#.utf8))
        #expect(old[0].summaryPath == nil && head(old[0]).last?.title == "Написать итоги")
    }

    @Test func summaryNoticesAndStatusLine() throws {
        func status(_ line: String) throws -> EngineStatus { try #require(EngineStatus.parse(line: line)) }
        let done = try status(#"{"state": "idle", "event": "summary_done", "data": {"session": "2026-12-05_1000", "md": "/r/a/a_итоги.md", "backend": "local", "model": "m"}}"#)
        let ready = try #require(Notice.from(done))
        #expect(ready.kind == .summaryReady && ready.title == "Итоги встречи готовы" && ready.body == "Встреча 05.12.2026 10:00.")
        #expect(ready.txt == "/r/a/a_итоги.md" && ready.session == "2026-12-05_1000")
        let failed = try #require(Notice.from(try status(#"{"state": "idle", "event": "summary_failed", "data": {"session": "2026-12-05_1000", "message": "модель не скачана"}}"#)))
        #expect(failed.kind == .error && failed.title == "Итоги встречи не получились" && failed.body == "05.12.2026 10:00: модель не скачана")
        #expect(Notice.from(try status(#"{"state": "processing", "job": "summary", "event": "summary_started", "data": {"session": "s"}}"#)) == nil)
        let writing = try status(#"{"state": "processing", "session": "2026-12-05_1000", "progress": null, "message": "пишу итоги", "job": "summary"}"#)
        #expect(writing.job == "summary" && StatusPresenter.line(writing) == "Пишу итоги 2026-12-05_1000…")
        let reading = try status(#"{"state": "processing", "session": "2026-12-05_1000", "message": "читаю стенограмму: часть 2 из 5", "job": "summary"}"#)
        #expect(StatusPresenter.line(reading) == "Пишу итоги 2026-12-05_1000… (читаю стенограмму: часть 2 из 5)")
        let usual = try status(#"{"state": "processing", "session": "2026-12-05_1000", "progress": 0.35, "message": "распознаю system"}"#)
        #expect(usual.job == nil && StatusPresenter.line(usual) == "Обработка 2026-12-05_1000… 35%")
    }

    /// Раздел «Итоги встречи» в настройках: способы, их готовность, подписи кнопок и предупреждение.
    @Test func summarySettings() throws {
        let json = #"{"selected": "gigaam", "models": [], "summary": {"enabled": true, "backend": "local", "backends": [{"id": "claude", "title": "Claude", "selected": false, "ready": true, "note": "Текст стенограммы отправляется на серверы Claude.", "detail": "программа найдена: /usr/local/bin/claude", "model": null}, {"id": "local", "title": "Модель на этом Mac — Qwen3.5 9B", "selected": true, "ready": false, "note": "MLX.", "detail": "", "model": {"id": "summary_local", "title": "Qwen3.5 9B", "repo": "mlx-community/Qwen3.5-9B-4bit", "note": "MLX.", "uses_glossary": false, "selected": true, "installed": true, "install_hint": "uv sync --extra summary", "downloaded": false, "size_bytes": null, "expected_bytes": 5977000000, "verified": null, "last_check": null}}]}}"#
        let s = try #require(try JSONDecoder().decode(ModelList.self, from: Data(json.utf8)).summary)
        #expect(s.enabled && s.backend == "local" && s.backends.map(\.id) == ["claude", "local"])
        let (claude, local) = (s.backends[0], s.backends[1])
        #expect(claude.blocker == nil && claude.buttonTitle == "Выбрать" && claude.statusText == "программа найдена: /usr/local/bin/claude")
        #expect(local.blocker == "модель не скачана" && local.buttonTitle == "Скачать" && local.statusText == "не скачана, ≈ 6,0 ГБ")
        #expect(s.warning == "Сейчас итоги писаться не будут: модель не скачана.")
        var ok = s
        ok.backends[1].ready = true
        ok.backends[1].model?.downloaded = true
        ok.backends[1].model?.sizeBytes = 5_977_000_000
        #expect(ok.warning == nil && ok.backends[1].buttonTitle == nil && ok.backends[1].statusText == "скачана, 6,0 ГБ")
        var off = s
        off.enabled = false
        #expect(off.warning == nil)                                         // выключенные итоги ни о чём не предупреждают
        var noPackage = s.backends[1]
        noPackage.model?.installed = false
        #expect(noPackage.blocker == "не установлен пакет Python: uv sync --extra summary")
        let missing = SummaryBackend(id: "claude", title: "Claude", detail: "программа «claude» не найдена", selected: true)
        #expect(missing.blocker == "программа «claude» не найдена" && missing.buttonTitle == nil)
        #expect(SummaryBackend(id: "local", title: "x", selected: false, model: ok.backends[1].model).buttonTitle == "Выбрать")
        // движок прежней версии раздела не отдаёт
        #expect(try JSONDecoder().decode(ModelList.self, from: Data(Self.models.utf8)).summary == nil)
    }

    /// Подключение способов: служба без ключа, с ключом из связки и из окружения, ответы проверки и удаления модели.
    @Test func summaryConnections() throws {
        let json = #"{"enabled": true, "backend": "openai", "backends": [{"id": "claude", "kind": "program", "title": "Claude", "selected": false, "ready": true, "note": "", "detail": "программа найдена: /usr/local/bin/claude", "model": null, "connection": {"model": "sonnet", "model_default": "sonnet", "model_hint": "sonnet, opus, haiku"}}, {"id": "openai", "kind": "api", "title": "ChatGPT", "selected": true, "ready": false, "note": "Текст стенограммы отправляется на серверы службы.", "detail": "нет ключа API — откройте «Подключение» и введите его", "model": null, "connection": {"model": "pelican-2", "model_default": "pelican-2", "model_hint": "имя модели", "base_url": "https://api.example.com/v1", "base_url_default": "https://api.example.com/v1", "has_key": false, "key_source": null}}, {"id": "deepseek", "kind": "api", "title": "DeepSeek", "selected": false, "ready": true, "note": "", "detail": "ключ API взят из переменной окружения", "model": null, "connection": {"model": "mango-pro", "base_url": "https://api.example.org", "has_key": true, "key_source": "env"}}, {"id": "local", "kind": "local", "title": "Модель на этом Mac", "selected": false, "ready": true, "note": "", "detail": "", "model": null, "connection": null}]}"#
        var s = try JSONDecoder().decode(SummaryInfo.self, from: Data(json.utf8))
        let (claude, openai, deepseek, local) = (s.backends[0], s.backends[1], s.backends[2], s.backends[3])
        #expect(!claude.isService && claude.connection?.model == "sonnet" && claude.connection?.baseURL == nil && claude.buttonTitle == "Выбрать")
        #expect(claude.settingKey("model") == "summary.claude_model" && openai.settingKey("base_url") == "summary.openai_base_url")
        // выбранная служба без ключа: кнопка ведёт в подключение, итоги писаться не будут
        #expect(openai.isService && openai.buttonTitle == "Подключить…" && !openai.canForgetKey && openai.connection?.hasKey == false)
        #expect(openai.blocker == "нет ключа API — откройте «Подключение» и введите его")
        #expect(s.warning == "Сейчас итоги писаться не будут: нет ключа API — откройте «Подключение» и введите его.")
        // ключ из переменной окружения окно убрать не может; ключ из связки — может
        #expect(deepseek.ready && deepseek.buttonTitle == "Выбрать" && !deepseek.canForgetKey && deepseek.connection?.modelDefault == nil)
        s.backends[1].ready = true
        s.backends[1].connection?.hasKey = true
        s.backends[1].connection?.keySource = "keychain"
        #expect(s.backends[1].canForgetKey && s.backends[1].buttonTitle == nil && s.warning == nil)
        #expect(local.connection == nil && !local.isService && !local.canForgetKey)

        let ok = try JSONDecoder().decode(SummaryCheck.self, from: Data(#"{"backend": "openai", "ok": true, "model": "pelican-2-0801", "message": "отвечает за 2 с, модель pelican-2-0801"}"#.utf8))
        #expect(ok.text(title: "ChatGPT") == "ChatGPT: отвечает за 2 с, модель pelican-2-0801")
        let bad = try JSONDecoder().decode(SummaryCheck.self, from: Data(#"{"backend": "openai", "ok": false, "message": "служба «ChatGPT» не приняла ключ API — проверьте его в настройках"}"#.utf8))
        #expect(!bad.ok && bad.model == nil && bad.text(title: "ChatGPT").hasPrefix("ChatGPT не отвечает: служба"))
        let gone = try JSONDecoder().decode(ModelRemoval.self, from: Data(#"{"model": "summary_local", "removed": true, "freed_bytes": 5977000000}"#.utf8))
        #expect(gone.text == "Модель удалена с диска, освободилось 6,0 ГБ.")
    }

    @Test func configLimitsAndLists() throws {
        let json = #"{"config": "/p/config.toml", "values": {"asr.backend": "whisper_mlx", "tags": ["Mango", "Нью-Йорк", "8Wave"], "watch.auto_record": true}, "editable": ["asr.backend"], "limits": {"glossary_max_terms": 60}}"#
        let snap = try JSONDecoder().decode(ConfigSnapshot.self, from: Data(json.utf8))
        #expect(snap.strings("tags") == ["Mango", "Нью-Йорк", "8Wave"] && snap.string("asr.backend") == "whisper_mlx")
        #expect(snap.strings("asr.backend").isEmpty && snap.strings("нет").isEmpty)
        #expect(snap.limit("glossary_max_terms", default: 1) == 60 && snap.limit("нет", default: 7) == 7)
        // старый движок без limits и без сведений о глоссарии — окно всё равно открывается
        let old = try JSONDecoder().decode(ConfigSnapshot.self, from: Data(#"{"config": "/p", "values": {}, "editable": []}"#.utf8))
        #expect(old.limits == nil && old.limit("glossary_max_terms", default: 60) == 60)
        #expect(old.glossary == nil && old.llmFix == LlmFixInfo())
    }

    @Test func rawRetentionCaption() {
        #expect(RawRetention.caption(days: 0).hasPrefix("Срок хранения не задан"))
        #expect(RawRetention.caption(days: 7).hasPrefix("Сырые дорожки удаляются сами через 7 дней после готовой стенограммы"))
        #expect(RawRetention.caption(days: 1).contains("через 1 день") && RawRetention.caption(days: 3).contains("через 3 дня"))
        #expect(RawRetention.caption(days: 11).contains("11 дней") && RawRetention.caption(days: 21).contains("21 день"))
    }

    @Test func glossarySettings() throws {
        // настоящий вывод `meetscribe config get` (сокращён)
        let json = #"{"config": "/p/config.toml", "values": {"paths.glossary": "../voices/glossary.yaml", "postprocess.glossary_enabled": true, "postprocess.llm.enabled": false, "postprocess.llm.backend": "mlx", "postprocess.llm.model": "", "postprocess.llm.base_url": "http://127.0.0.1:11434/v1", "glossary": {"path": "/p/voices/glossary.yaml", "exists": true, "ok": true, "error": null, "enabled": true, "source": "/p/voices/glossary.yaml", "terms": 13, "aliases": 5, "people": 2, "exceptions": 1}, "llm_fix": {"default_model": "Qwen 9B", "default_model_id": "summary_local", "default_ready": true, "model_ready": null}}, "editable": ["paths.glossary"]}"#
        let snap = try JSONDecoder().decode(ConfigSnapshot.self, from: Data(json.utf8))
        let g = try #require(snap.glossary)
        #expect(g == GlossaryInfo(path: "/p/voices/glossary.yaml", exists: true, ok: true, terms: 13, aliases: 5, people: 2, exceptions: 1))
        #expect(g.status == "Терминов: 13, вариантов «как слышится»: 5, имён: 2, исключений: 1.")
        #expect(snap.bool("postprocess.glossary_enabled") && !snap.bool("postprocess.llm.enabled"))
        var missing = g
        missing.exists = false
        #expect(missing.status.hasPrefix("Файла ещё нет") && missing.status.contains("терминов: 13"))
        let broken = GlossaryInfo(path: "/p/g.yaml", exists: true, ok: false, error: "g.yaml: термин «A1» записан дважды")
        #expect(broken.status == "Файл не читается: g.yaml: термин «A1» записан дважды")

        #expect(snap.llmFix == LlmFixInfo(defaultModel: "Qwen 9B", defaultReady: true, modelReady: nil))
        #expect(LlmFixChoice.current(backend: "mlx", model: "") == .summaryModel)
        #expect(LlmFixChoice.current(backend: "mlx", model: "org/model-4bit") == .otherModel)
        #expect(LlmFixChoice.current(backend: "server", model: "") == .server)
        #expect(snap.llmFix.warning(.summaryModel) == nil && snap.llmFix.warning(.server) == nil)
        #expect(LlmFixInfo(defaultModel: "Qwen 9B", defaultReady: false).warning(.summaryModel)?.contains("не скачана") == true)
        #expect(LlmFixInfo(modelReady: false).warning(.otherModel)?.contains("на диске нет") == true)
        #expect(LlmFixInfo(modelReady: true).warning(.otherModel) == nil)
    }
}

@Suite struct WordQuestionsWindow {
    // настоящий вывод `meetscribe words list --json` на выдуманной встрече (сокращён)
    static let list = #"{"session": "2026-12-08 11.02 — Планёрка", "dir": "/r/s", "txt": "/r/s/s.txt", "glossary": "/v/glossary.yaml", "glossary_ok": true, "glossary_error": null, "terms": ["8Wave", "Pelican", "walnut", "Матвей"], "questions": [{"id": "волнат", "word": "волната", "forms": ["волната", "Волнату"], "count": 2, "suggestions": [{"term": "walnut", "score": 0.886}], "places": [{"utterance": 1, "time": 1.7, "speaker": "Матвей", "text": "Спросим у волната.", "heard": "волната", "clip": "/r/s/clips/word_1_1.mp3"}, {"utterance": 2, "time": 3725.0, "speaker": "Спикер 1", "text": "Волнату пишем", "heard": "Волнату", "clip": null}]}, {"id": "волнении", "word": "волнении", "forms": ["волнении"], "count": 1, "suggestions": [], "places": []}]}"#

    @Test func questions() throws {
        let r = try JSONDecoder().decode(WordQuestions.self, from: Data(Self.list.utf8))
        #expect(r.questions.count == 2 && r.glossaryOk && r.glossaryError == nil && r.terms.count == 4)
        let q = r.questions[0]
        #expect(q.id == "волнат" && q.title == "«волната» — 2 раза (ещё: Волнату)")
        #expect(q.suggestions[0].button == "Это walnut (сходство 89%)")
        #expect(q.places[0].caption == "00:01, Матвей" && q.places[0].clip == "/r/s/clips/word_1_1.mp3")
        #expect(q.places[1].caption == "1:02:05, Спикер 1" && q.places[1].clip == nil && q.places[0].id != q.places[1].id)
        #expect(r.questions[1].title == "«волнении»")
        #expect(WordText.times(1) == "1 раз" && WordText.times(3) == "3 раза" && WordText.times(12) == "12 раз" && WordText.times(22) == "22 раза")
        #expect(WordText.places(1) == "1 место" && WordText.places(2) == "2 места" && WordText.places(5) == "5 мест" && WordText.places(11) == "11 мест")
    }

    @Test func answers() throws {
        func answer(_ json: String) throws -> WordAnswer { try JSONDecoder().decode(WordAnswer.self, from: Data(json.utf8)) }
        let fixed = try answer(#"{"session": "s", "word": "волната", "action": "fixed", "to": "walnut", "changed": 2, "learned": "волнат", "glossary": "/v/glossary.yaml", "glossary_error": null, "left": 1}"#)
        #expect(fixed.note == "«волната» → walnut: исправлено в стенограмме (2 места), вариант «волнат» записан в глоссарий" && fixed.left == 1)
        let person = try answer(#"{"session": "s", "word": "матвэя", "action": "fixed", "to": "Матвей", "changed": 1, "learned": null, "glossary": "/v/g.yaml", "glossary_error": null, "left": 0}"#)
        #expect(person.note == "«матвэя» → Матвей: исправлено в стенограмме (1 место)")
        let kept = try answer(#"{"session": "s", "word": "волнении", "action": "kept", "to": null, "changed": 0, "learned": "волнении", "glossary": "/v/g.yaml", "glossary_error": null, "left": 0}"#)
        #expect(kept.note == "«волнении» — обычное слово: записано в исключения глоссария")
        let skipped = try answer(#"{"session": "s", "word": "волнении", "action": "skipped", "to": null, "changed": 0, "learned": null, "glossary": "/v/g.yaml", "glossary_error": null, "left": 0}"#)
        #expect(skipped.note == "«волнении» — пропущено")
        let failed = try answer(#"{"session": "s", "word": "волната", "action": "fixed", "to": "walnut", "changed": 1, "learned": null, "glossary": "/v/g.yaml", "glossary_error": "g.yaml не читается", "left": 0}"#)
        #expect(failed.note.hasSuffix("Глоссарий не изменён: g.yaml не читается"))
    }

    @Test func menuOffersTheWindowOnlyWhenThereAreQuestions() throws {
        let json = #"[{"session": "2026-12-08 11.02 — Планёрка", "dir": "/r/a", "state": "done", "txt": "/r/a/a.txt", "unknown_speakers": 0, "word_questions": 3}, {"session": "2026-12-07_1000", "dir": "/r/b", "state": "done", "txt": "/r/b/b.txt", "word_questions": 0}, {"session": "2026-12-06_1000", "dir": "/r/c", "state": "done", "txt": "/r/c/c.txt"}]"#
        let sessions = try JSONDecoder().decode([SessionInfo].self, from: Data(json.utf8))
        #expect(sessions.map(\.hasWordQuestions) == [true, false, false] && sessions[2].wordQuestions == nil)
        let items = MenuModel.build(status: EngineStatus(state: .idle), engineStopped: nil, sessions: sessions)
        let recent = try #require(items.first { $0.title == "Последние встречи" })
        #expect(recent.children[0].children.first { $0.title == "Что это за слово?… (3)" }?.action == .words(session: "2026-12-08 11.02 — Планёрка"))
        #expect(!recent.children[1].children.contains { $0.title.hasPrefix("Что это за слово") })
        #expect(!recent.children[2].children.contains { $0.title.hasPrefix("Что это за слово") })
        #expect(items.first { $0.title.hasPrefix("Что это за слово?…") }?.title == "Что это за слово?… (08.12.2026 11:02 — Планёрка, слов: 3)")
        let quiet = MenuModel.build(status: EngineStatus(state: .idle), engineStopped: nil, sessions: Array(sessions.dropFirst()))
        #expect(!quiet.contains { $0.title.hasPrefix("Что это за слово") })      // вопросов нет — строки в меню нет
    }
}

@Suite struct CalendarForEngine {
    @Test func snapshotForTheEngine() throws {
        let tz = TimeZone(secondsFromGMT: 3 * 3600)!
        let now = Date(timeIntervalSince1970: 1_796_371_200)              // 2026-12-04 08:00 UTC = 11:00 по Москве
        let events = [CalendarEvent(title: "Позже", start: now.addingTimeInterval(3600), end: now.addingTimeInterval(5400)),
                      CalendarEvent(title: "Планёрка по Mango", start: now, end: now.addingTimeInterval(1800))]
        let data = CalendarSnapshot.json(access: .full, now: now, events: events, timeZone: tz)
        let obj = try #require(try JSONSerialization.jsonObject(with: data) as? [String: Any])
        #expect(obj["access"] as? String == "full" && obj["updated_at"] as? String == "2026-12-04T11:00:00+03:00")
        #expect(obj["from"] as? String == "2026-11-20T11:00:00+03:00" && obj["to"] as? String == "2026-12-05T11:00:00+03:00")
        let list = try #require(obj["events"] as? [[String: String]])
        #expect(list.map { $0["title"] } == ["Планёрка по Mango", "Позже"])          // по времени начала
        #expect(list[0]["start"] == "2026-12-04T11:00:00+03:00" && list[0]["end"] == "2026-12-04T11:30:00+03:00")

        // без доступа — ни событий, ни диапазона: прежние события в файле затираются
        let denied = try #require(try JSONSerialization.jsonObject(
            with: CalendarSnapshot.json(access: .denied, now: now, events: events, timeZone: tz)) as? [String: Any])
        #expect(denied["access"] as? String == "denied" && denied["events"] == nil && denied["from"] == nil)
    }

    @Test func permissionTexts() {
        #expect(CalendarPermission.notDetermined.canAsk && !CalendarPermission.denied.canAsk)
        #expect(CalendarPermission.full.note.contains("из события календаря"))
        #expect(CalendarPermission.denied.note.contains("придумывает модель итогов"))
        #expect(CalendarPermission.notDetermined.note.contains("«Разрешить…»"))
    }
}

@Suite struct SettingsTabsAndTexts {
    @Test func tabs() {
        #expect(SettingsTab.allCases.map(\.title) == ["Запись", "Распознавание", "Итоги", "Люди", "Система"])
        #expect(SettingsTab.named("people") == .people && SettingsTab.named("итоги") == .summary)
        #expect(SettingsTab.named(nil) == nil && SettingsTab.named("") == nil && SettingsTab.named("нет такой") == nil)
    }

    @Test func notificationPermission() {
        #expect(NotificationPermission.authorized.warning == nil && NotificationPermission.unavailable.warning == nil)
        let denied = NotificationPermission.denied
        #expect(denied.text == "запрещены" && !denied.canAsk && denied.warning?.contains("«Стенограмма готова»") == true)
        #expect(NotificationPermission.notDetermined.canAsk && NotificationPermission.notDetermined.warning?.contains("«Разрешить…»") == true)
    }

    @Test func savedToAndSystemProblems() throws {
        #expect(SettingsText.saved(to: "/p/config.local.toml") == "Сохранено в config.local.toml.")
        #expect(SettingsText.saved(to: nil) == "Сохранено.")
        let json = #"{"config": "/p/config.toml", "local_config": "/p/config.local.toml", "values": {}, "editable": [], "saved_to": "/p/config.toml"}"#
        let snap = try JSONDecoder().decode(ConfigSnapshot.self, from: Data(json.utf8))
        #expect(snap.savedTo == "/p/config.toml" && snap.localConfig == "/p/config.local.toml")
        #expect(SettingsText.systemProblems(screenRecording: true, notifications: .authorized) == nil)
        #expect(SettingsText.systemProblems(screenRecording: true, notifications: .denied)
                == "⚠ Уведомления выключены — подробнее на вкладке «Система».")
        #expect(SettingsText.systemProblems(screenRecording: false, notifications: .notDetermined)
                == "⚠ Нет разрешения «Запись экрана», уведомления выключены — подробнее на вкладке «Система».")
    }
}

@Suite struct Presence {
    // Окно настроек должно находиться по Cmd+Tab, а без окон приложение — только значок в строке меню.
    @Test func regularWhileAnyWindowIsOpen() {
        #expect(AppPresence.forOpenWindows(0) == .menuBarOnly)
        #expect(AppPresence.forOpenWindows(1) == .regular)
        #expect(AppPresence.forOpenWindows(3) == .regular)
    }
}
