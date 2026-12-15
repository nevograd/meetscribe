import Foundation
import Testing
@testable import MeetscribeCore

@Suite struct StatusParsing {
    @Test func heartbeat() throws {
        let line = #"{"state": "idle", "session": null, "since": null, "progress": null, "message": "жду встречу", "paused_until": null, "auto_record": true, "ts": "2026-12-04T16:00:00+03:00"}"#
        let s = try #require(EngineStatus.parse(line: line))
        #expect(s.state == .idle)
        #expect(s.session == nil && s.event == nil && s.autoRecord == true)
        #expect(StatusPresenter.line(s) == "Жду встречу")
        #expect(StatusPresenter.symbol(s) == "waveform.circle")
        #expect(Notice.from(s) == nil)
    }

    @Test func recordingStartedEvent() throws {
        let line = #"{"state": "recording", "session": "2026-12-04_1100", "since": "2026-12-04T11:00:00+03:00", "progress": null, "message": "идёт запись", "paused_until": null, "auto_record": true, "event": "recording_started", "data": {"session": "2026-12-04_1100", "manual": false}, "ts": "2026-12-04T11:00:02+03:00"}"#
        let s = try #require(EngineStatus.parse(line: line))
        #expect(s.state == .recording && s.event == "recording_started")
        #expect(s.data?["manual"] == .bool(false))
        let now = try #require(StatusPresenter.parseDate("2026-12-04T11:23:15+03:00"))
        #expect(StatusPresenter.line(s, now: now) == "● Запись 00:23:15")
        #expect(StatusPresenter.symbol(s) == "record.circle.fill")
        let n = try #require(Notice.from(s))
        #expect(n.kind == .recordingStarted && n.session == "2026-12-04_1100")
    }

    @Test func processingWithProgress() throws {
        let s = try #require(EngineStatus.parse(line: #"{"state":"processing","session":"2026-12-04_1100","since":"2026-12-04T12:00:00+03:00","progress":0.35,"message":"распознаю system"}"#))
        #expect(StatusPresenter.line(s) == "Обработка 2026-12-04_1100… 35%")
    }

    @Test func transcriptReadyCarriesUnknownCount() throws {
        let line = #"{"state":"idle","message":"жду встречу","event":"processing_done","data":{"session":"2026-12-04_1100","message":"29 реплик, спикеров: 2, неопознано: 1, с малой речью: 1","unknown_speakers":1,"low_speech_speakers":1,"txt":"/r/2026-12-04_1100/2026-12-04_1100.txt"}}"#
        let s = try #require(EngineStatus.parse(line: line))
        let n = try #require(Notice.from(s))
        #expect(n.kind == .transcriptReady && n.unknownSpeakers == 1)
        #expect(n.body.contains("29 реплик") && n.txt == "/r/2026-12-04_1100/2026-12-04_1100.txt")
        #expect(!n.body.contains("под вопросом"))                 // вопросов о словах нет — про них ни слова
        let asked = #"{"state":"idle","event":"processing_done","data":{"session":"s","message":"12 реплик","unknown_speakers":0,"word_questions":3,"txt":"/r/s/s.txt"}}"#
        let status = try #require(EngineStatus.parse(line: asked))
        let q = try #require(Notice.from(status))
        #expect(q.body == "12 реплик. Слов под вопросом: 3 — «Что это за слово?» в меню встречи")
    }

    @Test func silenceAndErrors() throws {
        func notice(_ json: String) -> Notice? { EngineStatus.parse(line: json).flatMap(Notice.from) }
        #expect(notice(#"{"state":"recording","event":"mic_silent","data":{"session":"s","peak_db":-90.3}}"#)?.kind == .micSilent)
        // захват звука завис: запись перезапущена (или нет, если перезапусков уже слишком много)
        let hung = notice(#"{"state":"recording","event":"recorder_hung","data":{"session":"s","tracks":["system"],"idle_s":16,"restarted":true}}"#)
        #expect(hung?.kind == .error && hung?.title == "Запись перезапущена" && hung?.session == "s")
        #expect(notice(#"{"state":"idle","event":"recorder_hung","data":{"session":"s","tracks":["mic","system"],"idle_s":16,"restarted":false}}"#)?.title == "Запись прервалась")
        #expect(notice(#"{"state":"recording","event":"system_silent","data":{"session":"s","peak_db":null}}"#)?.kind == .systemSilent)
        #expect(notice(#"{"state":"recording","event":"levels_ok","data":{"session":"s"}}"#) == nil)
        #expect(notice(#"{"state":"idle","event":"recording_stopped","data":{"session":"s","result":"recorded"}}"#) == nil)
        #expect(notice(#"{"state":"idle","event":"recording_stopped","data":{"session":"s","result":"deleted"}}"#)?.kind == .recordingDeleted)
        // обе дорожки молчат: запись остановлена, хотя окно встречи осталось
        let quiet = notice(#"{"state":"idle","event":"silence_stop","data":{"session":"s","silent_s":610,"window_left":true}}"#)
        #expect(quiet?.kind == .silenceStopped && quiet?.title == "Запись остановлена" && quiet?.session == "s")
        #expect(quiet?.body.hasPrefix("Обе дорожки молчат 10 мин") == true)
        let err = notice(#"{"state":"error","message":"нет разрешения","event":"error","data":{"code":"screen_recording","message":"нет разрешения «Запись экрана»"}}"#)
        #expect(err?.kind == .error && err?.body == "нет разрешения «Запись экрана»")
        #expect(notice(#"{"state":"idle","event":"processing_failed","data":{"session":"s","message":"GatedRepoError"}}"#)?.body == "s: GatedRepoError")
    }

    @Test func pauseTexts() throws {
        let tz = try #require(TimeZone(identifier: "Europe/Moscow"))
        var s = EngineStatus(state: .idle, pausedUntil: "2026-12-04T17:30:00+03:00", autoRecord: true)
        #expect(StatusPresenter.line(s, timeZone: tz) == "Автозапись на паузе до 17:30")
        #expect(StatusPresenter.symbol(s) == "pause.circle")
        s.pausedUntil = "forever"
        #expect(StatusPresenter.line(s) == "Автозапись на паузе")
        s = EngineStatus(state: .idle, autoRecord: false)
        #expect(StatusPresenter.line(s) == "Автозапись выключена")
        #expect(StatusPresenter.line(EngineStatus(state: .error, message: "движок не запущен")) == "Ошибка: движок не запущен")
    }

    @Test func garbageIsNotAStatus() {
        #expect(EngineStatus.parse(line: "meetscribe watch: записи в /x") == nil)
        #expect(EngineStatus.parse(line: #"{"state":"flying"}"#) == nil)
        #expect(EngineStatus.parse(line: "") == nil)
        #expect(EngineStatus.parse(line: #"{"message":"без состояния"}"#) == nil)
    }

    @Test func coreIgnoresHeartbeatNoise() throws {
        let a = try #require(EngineStatus.parse(line: #"{"state":"idle","message":"x","ts":"2026-12-04T16:00:00+03:00"}"#))
        let b = try #require(EngineStatus.parse(line: #"{"state":"idle","message":"x","ts":"2026-12-04T16:00:05+03:00","event":"levels_ok","data":{}}"#))
        #expect(a != b && a.core == b.core)
    }

    @Test func formatting() {
        #expect(StatusPresenter.duration(3 * 3600 + 5 * 60 + 9) == "03:05:09")
        #expect(StatusPresenter.duration(-4) == "00:00:00")
        #expect(StatusPresenter.speech(250) == "4:10")
        #expect(StatusPresenter.speech(3.8) == "0:04")
    }
}

@Suite struct Restarts {
    @Test func threeQuickCrashesGiveUp() {
        var p = CrashPolicy()
        #expect(p.engineExited(code: 1, ranFor: 2) == .restart(after: 5))
        #expect(p.engineExited(code: 1, ranFor: 3) == .restart(after: 5))
        guard case .giveUp = p.engineExited(code: 1, ranFor: 1) else {
            Issue.record("после трёх падений подряд попытки должны прекратиться")
            return
        }
    }

    @Test func longRunResetsTheCount() {
        var p = CrashPolicy()
        _ = p.engineExited(code: 1, ranFor: 2)
        _ = p.engineExited(code: 1, ranFor: 2)
        #expect(p.engineExited(code: -9, ranFor: 3600) == .restart(after: 5))
        #expect(p.crashes == 1)
        p.reset()
        #expect(p.crashes == 0)
    }

    @Test func alreadyRunningElsewhereIsNotRetried() {
        var p = CrashPolicy()
        guard case .giveUp(let reason) = p.engineExited(code: 3, ranFor: 0.5) else {
            Issue.record("код 3 — второй экземпляр, перезапускать бессмысленно")
            return
        }
        #expect(reason.contains("уже запущен"))
    }
}
