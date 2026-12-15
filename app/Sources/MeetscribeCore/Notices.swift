import Foundation

/// Уведомление, которое оболочка показывает по событию движка.
public struct Notice: Equatable, Sendable {
    public enum Kind: String, Sendable {
        case recordingStarted, micSilent, systemSilent, silenceStopped, transcriptReady, summaryReady, recordingDeleted, error
    }

    public var kind: Kind
    public var title: String
    public var body: String
    public var session: String?
    /// Для transcriptReady: сколько спикеров стоит назвать (без «мало речи»).
    public var unknownSpeakers: Int
    /// Файл, который открывается по нажатию: стенограмма (transcriptReady) или итоги (summaryReady).
    public var txt: String?

    public init(kind: Kind, title: String, body: String, session: String? = nil, unknownSpeakers: Int = 0,
                txt: String? = nil) {
        self.kind = kind
        self.title = title
        self.body = body
        self.session = session
        self.unknownSpeakers = unknownSpeakers
        self.txt = txt
    }

    /// nil — событие не требует уведомления (или строка — просто «пульс»).
    public static func from(_ s: EngineStatus) -> Notice? {
        guard let event = s.event else { return nil }
        let d = s.data ?? [:]
        let session = d["session"]?.string
        let message = d["message"]?.string
        switch event {
        case "recording_started":
            return Notice(kind: .recordingStarted, title: "Запись началась",
                          body: (d["manual"]?.bool == true ? "Записываю по вашей команде." : "Идёт встреча.")
                              + (d["app"]?.string.flatMap { $0.isEmpty ? nil : " Приложение: \($0)." } ?? ""),
                          session: session)
        case "mic_silent":
            return Notice(kind: .micSilent, title: "Микрофон вас не слышит",
                          body: "Крышка закрыта или выбран не тот вход. Собеседники записываются, вы — нет.",
                          session: session)
        case "system_silent":
            return Notice(kind: .systemSilent, title: "Не слышно собеседников",
                          body: "В звуке встречи тишина. Если пока никто не говорил — это нормально.", session: session)
        case "silence_stop":
            let minutes = (d["silent_s"]?.int ?? 600) / 60
            return Notice(kind: .silenceStopped, title: "Запись остановлена",
                          body: "Обе дорожки молчат \(minutes) мин — похоже, встреча кончилась. Записанное пойдёт "
                              + "в обработку. Если встреча ещё идёт — «Записать сейчас».", session: session)
        case "processing_done":
            let unknown = d["unknown_speakers"]?.int ?? 0
            let words = d["word_questions"]?.int ?? 0
            // о словах, в которых программа не уверена, она спрашивает: меню встречи → «Что это за слово?»
            let ask = words > 0 ? ". Слов под вопросом: \(words) — «Что это за слово?» в меню встречи" : ""
            return Notice(kind: .transcriptReady, title: "Стенограмма готова",
                          body: (message ?? (session ?? "")) + ask, session: session, unknownSpeakers: unknown,
                          txt: d["txt"]?.string)
        case "processing_failed":
            return Notice(kind: .error, title: "Стенограмма не получилась",
                          body: [session, message].compactMap { $0 }.joined(separator: ": "), session: session)
        case "summary_done":
            return Notice(kind: .summaryReady, title: "Итоги встречи готовы",
                          body: session.map { "Встреча \(SessionInfo.prettyName($0))." } ?? "", session: session,
                          txt: d["md"]?.string)
        case "summary_failed":
            return Notice(kind: .error, title: "Итоги встречи не получились",
                          body: [session.map { SessionInfo.prettyName($0) }, message].compactMap { $0 }.joined(separator: ": "),
                          session: session)
        case "recording_stopped":
            guard d["result"]?.string == "deleted" else { return nil }
            return Notice(kind: .recordingDeleted, title: "Запись удалена",
                          body: "Встреча не записана; файлы убраны в Корзину.", session: session)
        case "recorder_crashed":
            return Notice(kind: .error, title: "Запись прервалась",
                          body: "Рекордер завершился с кодом \(d["rc"]?.int.map(String.init) ?? "?").", session: session)
        case "recorder_hung":
            let restarted = d["restarted"]?.bool == true
            return Notice(kind: .error, title: restarted ? "Запись перезапущена" : "Запись прервалась",
                          body: "Захват звука завис. Часть встречи до сбоя сохранена отдельной записью"
                              + (restarted ? ", дальше пишу в новую." : "."), session: session)
        case "error":
            return Notice(kind: .error, title: "Meetscribe: ошибка", body: message ?? "см. журнал")
        case "fatal":
            return Notice(kind: .error, title: "Meetscribe: движок не запустился", body: s.message ?? "см. журнал")
        default:
            return nil
        }
    }
}

/// Что делать, когда процесс движка завершился сам.
public struct CrashPolicy: Equatable, Sendable {
    public enum Decision: Equatable, Sendable {
        case restart(after: TimeInterval)
        case giveUp(reason: String)
    }

    public static let alreadyRunningExitCode: Int32 = 3

    public var maxCrashes: Int
    public var stableAfter: TimeInterval
    public var restartDelay: TimeInterval
    public private(set) var crashes = 0

    public init(maxCrashes: Int = 3, stableAfter: TimeInterval = 60, restartDelay: TimeInterval = 5) {
        self.maxCrashes = maxCrashes
        self.stableAfter = stableAfter
        self.restartDelay = restartDelay
    }

    /// Движок проработал `ranFor` секунд и вышел с кодом `code`.
    public mutating func engineExited(code: Int32, ranFor: TimeInterval) -> Decision {
        if code == Self.alreadyRunningExitCode {
            return .giveUp(reason: "движок уже запущен в другом месте (например, `meetscribe watch` в Терминале)")
        }
        crashes = ranFor >= stableAfter ? 1 : crashes + 1     // долгая работа обнуляет счёт подряд идущих падений
        if crashes >= maxCrashes {
            return .giveUp(reason: "движок упал \(crashes) раза подряд (последний код \(code))")
        }
        return .restart(after: restartDelay)
    }

    public mutating func reset() { crashes = 0 }
}
