import Foundation

/// Произвольное значение JSON — для поля `data` события движка.
public enum JSONValue: Codable, Equatable, Sendable {
    case string(String), number(Double), bool(Bool), null
    case array([JSONValue]), object([String: JSONValue])

    public init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if c.decodeNil() {
            self = .null
        } else if let b = try? c.decode(Bool.self) {
            self = .bool(b)
        } else if let n = try? c.decode(Double.self) {
            self = .number(n)
        } else if let s = try? c.decode(String.self) {
            self = .string(s)
        } else if let a = try? c.decode([JSONValue].self) {
            self = .array(a)
        } else {
            self = .object(try c.decode([String: JSONValue].self))
        }
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        switch self {
        case .string(let s): try c.encode(s)
        case .number(let n): try c.encode(n)
        case .bool(let b): try c.encode(b)
        case .null: try c.encodeNil()
        case .array(let a): try c.encode(a)
        case .object(let o): try c.encode(o)
        }
    }

    public var string: String? { if case .string(let s) = self { return s } else { return nil } }
    public var number: Double? { if case .number(let n) = self { return n } else { return nil } }
    public var bool: Bool? { if case .bool(let b) = self { return b } else { return nil } }
    public var int: Int? { number.map { Int($0) } }
}

public enum EngineState: String, Codable, Sendable {
    case idle, recording, processing, error
}

/// Работа в очереди обработки (поле `queue` статуса движка, см. jobqueue.py).
public struct QueueItem: Codable, Equatable, Sendable {
    public var session: String
    /// transcript — стенограмма, summary — итоги.
    public var job: String
    /// running — идёт, waiting — ждёт своей очереди, deferred — отложена, причина в reason.
    public var state: String
    public var message: String?
    public var reason: String?

    public init(session: String, job: String, state: String, message: String? = nil, reason: String? = nil) {
        self.session = session
        self.job = job
        self.state = state
        self.message = message
        self.reason = reason
    }

    /// «08.12.2026 11:02 — Тема: итоги — отложено (идёт встреча)».
    public var title: String {
        let what = job == "summary" ? "итоги" : "стенограмма"
        let how: String
        switch state {
        case "running": how = "идёт"
        case "deferred": how = "отложено"
        default: how = "в очереди"
        }
        let note = [reason, message].compactMap { $0 }.first { !$0.isEmpty }
        return "\(SessionInfo.prettyName(session)): \(what) — \(how)" + (note.map { " (\($0))" } ?? "")
    }
}

/// Строка, которую `meetscribe watch --status-json` пишет в stdout (см. daemon.py).
public struct EngineStatus: Codable, Equatable, Sendable {
    public var state: EngineState
    public var session: String?
    public var since: String?
    public var progress: Double?
    public var message: String?
    public var pausedUntil: String?
    public var autoRecord: Bool?
    /// Чем занят движок в состоянии processing: "summary" — пишет итоги встречи; nil — делает стенограмму.
    public var job: String?
    /// Почему тяжёлая обработка сейчас ждёт (идёт встреча); nil — не ждёт.
    public var meeting: String?
    /// Очередь обработки: что идёт, что ждёт, что отложено. nil — движок старый и о ней не сообщает.
    public var queue: [QueueItem]?
    public var event: String?
    public var data: [String: JSONValue]?
    public var ts: String?

    enum CodingKeys: String, CodingKey {
        case state, session, since, progress, message, event, data, ts, job, meeting, queue
        case pausedUntil = "paused_until"
        case autoRecord = "auto_record"
    }

    public init(state: EngineState, session: String? = nil, since: String? = nil, progress: Double? = nil,
                message: String? = nil, pausedUntil: String? = nil, autoRecord: Bool? = nil, job: String? = nil,
                event: String? = nil, data: [String: JSONValue]? = nil, ts: String? = nil,
                meeting: String? = nil, queue: [QueueItem]? = nil) {
        self.meeting = meeting
        self.queue = queue
        self.job = job
        self.state = state
        self.session = session
        self.since = since
        self.progress = progress
        self.message = message
        self.pausedUntil = pausedUntil
        self.autoRecord = autoRecord
        self.event = event
        self.data = data
        self.ts = ts
    }

    /// nil — строка не является статусом (мусор в stdout, незнакомое состояние): её просто пишем в журнал.
    public static func parse(line: String) -> EngineStatus? {
        let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed.hasPrefix("{"), let data = trimmed.data(using: .utf8) else { return nil }
        return try? JSONDecoder().decode(EngineStatus.self, from: data)
    }

    /// Состояние без «пульса» и события — чтобы не перерисовывать меню, когда ничего не изменилось.
    public var core: EngineStatus {
        var s = self
        s.ts = nil
        s.event = nil
        s.data = nil
        return s
    }
}

/// Тексты и значки по состоянию движка.
public enum StatusPresenter {
    public static let foreverPause = "forever"

    public static func parseDate(_ iso: String?) -> Date? {
        guard let iso else { return nil }
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        if let d = f.date(from: iso) { return d }
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f.date(from: iso)
    }

    public static func duration(_ seconds: TimeInterval) -> String {
        let s = max(0, Int(seconds))
        return String(format: "%02d:%02d:%02d", s / 3600, s % 3600 / 60, s % 60)
    }

    public static func speech(_ seconds: Double) -> String {
        let s = max(0, Int(seconds.rounded()))
        return String(format: "%d:%02d", s / 60, s % 60)
    }

    static func clock(_ date: Date, timeZone: TimeZone = .current) -> String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "ru_RU")
        f.timeZone = timeZone
        f.dateFormat = "HH:mm"
        return f.string(from: date)
    }

    public static func pauseText(_ s: EngineStatus, timeZone: TimeZone = .current) -> String? {
        if s.autoRecord == false { return "Автозапись выключена" }
        guard let p = s.pausedUntil else { return nil }
        if p == foreverPause { return "Автозапись на паузе" }
        if let d = parseDate(p) { return "Автозапись на паузе до \(clock(d, timeZone: timeZone))" }
        return "Автозапись на паузе"
    }

    /// Работа начата, но ждёт памяти или конца встречи: движок сообщает об этом словами «отложено: …».
    public static func deferredReason(_ s: EngineStatus) -> String? {
        let mark = "отложено: "
        guard s.state == .processing, let m = s.message, m.hasPrefix(mark) else { return nil }
        return String(m.dropFirst(mark.count))
    }

    /// Строка статуса в меню.
    public static func line(_ s: EngineStatus, now: Date = Date(), timeZone: TimeZone = .current) -> String {
        switch s.state {
        case .recording:
            if let start = parseDate(s.since) { return "● Запись \(duration(now.timeIntervalSince(start)))" }
            return "● Запись"
        case .processing:
            if let reason = deferredReason(s) {
                return "\(s.job == "summary" ? "Итоги" : "Обработка") \(s.session ?? ""): отложено — \(reason)"
            }
            if s.job == "summary" {
                let step = s.message.flatMap { $0.isEmpty || $0 == "пишу итоги" ? nil : " (\($0))" } ?? ""
                return "Пишу итоги \(s.session ?? "")…\(step)"
            }
            var text = "Обработка \(s.session ?? "")…"
            if let p = s.progress { text += " \(Int((p * 100).rounded()))%" }
            return text
        case .error:
            return "Ошибка: \(s.message ?? "неизвестная")"
        case .idle:
            return pauseText(s, timeZone: timeZone) ?? "Жду встречу"
        }
    }

    /// SF Symbol для значка в строке меню.
    public static func symbol(_ s: EngineStatus) -> String {
        switch s.state {
        case .recording: return "record.circle.fill"
        case .processing: return "waveform.badge.magnifyingglass"
        case .error: return "exclamationmark.triangle.fill"
        case .idle: return pauseText(s) == nil ? "waveform.circle" : "pause.circle"
        }
    }
}
