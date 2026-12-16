import Foundation

/// Элемент `meetscribe list --json`.
public struct SessionInfo: Codable, Equatable, Sendable, Identifiable {
    public var session: String
    public var dir: String
    public var state: String?
    public var message: String?
    public var unknownSpeakers: Int?
    public var lowSpeechSpeakers: Int?
    public var txt: String?
    public var mp3: String?
    /// В каком приложении шла встреча; nil — неизвестно (записана до того, как это стало сохраняться).
    public var app: String?
    /// Файл итогов встречи; nil — итогов нет.
    public var summaryPath: String?
    /// Что с итогами: queued | running | done | error | skipped; nil — их не писали.
    public var summaryState: String?
    public var summaryMessage: String?
    /// Сколько места занимает звук встречи (дорожки, mp3, фрагменты); 0 — аудио уже удалено, nil — движок не сообщил.
    public var audioBytes: Int64?
    /// Сколько слов встречи ждут ответа в окне «Что это за слово?»; nil — движок не сообщил.
    public var wordQuestions: Int?

    public var id: String { session }

    enum CodingKeys: String, CodingKey {
        case session, dir, state, message, txt, mp3, app
        case summaryPath = "summary"
        case unknownSpeakers = "unknown_speakers"
        case lowSpeechSpeakers = "low_speech_speakers"
        case summaryState = "summary_state"
        case summaryMessage = "summary_message"
        case audioBytes = "audio_bytes"
        case wordQuestions = "word_questions"
    }

    public init(session: String, dir: String, state: String? = nil, message: String? = nil,
                unknownSpeakers: Int? = nil, lowSpeechSpeakers: Int? = nil, txt: String? = nil, mp3: String? = nil,
                app: String? = nil, summaryPath: String? = nil, summaryState: String? = nil, summaryMessage: String? = nil,
                audioBytes: Int64? = nil, wordQuestions: Int? = nil) {
        self.audioBytes = audioBytes
        self.wordQuestions = wordQuestions
        self.app = app
        self.summaryPath = summaryPath
        self.summaryState = summaryState
        self.summaryMessage = summaryMessage
        self.session = session
        self.dir = dir
        self.state = state
        self.message = message
        self.unknownSpeakers = unknownSpeakers
        self.lowSpeechSpeakers = lowSpeechSpeakers
        self.txt = txt
        self.mp3 = mp3
    }

    /// «2026-12-04_1426» -> «04.12.2026 14:26»; имена другого вида показываем как есть.
    /// Имя встречи для меню: «2026-12-08 11.02 — Тема» -> «08.12.2026 11:02 — Тема» (длинная тема обрезается);
    /// старое «2026-12-08_1102_2» -> «08.12.2026 11:02 (2)».
    public static func prettyName(_ session: String, maxTitle: Int = 48) -> String {
        let chars = Array(session)
        if chars.count >= 16, chars[4] == "-", chars[7] == "-", chars[10] == " ", chars[13] == ".",
           [0, 1, 2, 3, 5, 6, 8, 9, 11, 12, 14, 15].allSatisfy({ chars[$0].isNumber }),
           chars.count == 16 || chars[16] == " " {
            let s = String(chars[0..<16])
            let date = "\(s.dropFirst(8).prefix(2)).\(s.dropFirst(5).prefix(2)).\(s.prefix(4)) \(s.dropFirst(11).prefix(2)):\(s.suffix(2))"
            var rest = String(chars.dropFirst(16))
            if rest.count > maxTitle + 3 {
                rest = String(rest.prefix(maxTitle + 3))
                while rest.last == " " { rest.removeLast() }
                rest += "…"
            }
            return date + rest
        }
        let p = session.split(separator: "_", maxSplits: 1).map(String.init)
        guard p.count == 2 else { return session }
        let d = p[0].split(separator: "-").map(String.init)
        let time = p[1].prefix(4)
        guard d.count == 3, d[0].count == 4, d[1].count == 2, d[2].count == 2, time.count == 4,
              (d + [String(time)]).allSatisfy({ $0.allSatisfy(\.isNumber) }) else { return session }
        let rest = p[1].dropFirst(4)                       // «_2» у второй записи за ту же минуту
        return "\(d[2]).\(d[1]).\(d[0]) \(time.prefix(2)):\(time.suffix(2))" + (rest.isEmpty ? "" : " (\(rest.dropFirst()))")
    }

    /// Короткое описание состояния для меню.
    public var summary: String {
        switch state {
        case "done": return (message?.isEmpty == false ? message : nil) ?? "стенограмма готова"
        case "recorded", "queued": return "ждёт обработки"
        case "running": return "обрабатывается"
        case "recording": return "идёт запись"
        case "error": return "ошибка обработки"
        case "discarded": return "не обрабатывается"
        default: return txt != nil ? "стенограмма готова" : "нет статуса"
        }
    }

    /// Строка для списка «Последние встречи»: время, приложение (если известно), состояние.
    public var menuTitle: String {
        let name = app.flatMap { $0.isEmpty ? nil : $0 }.map { ", \($0)" } ?? ""
        return "\(SessionInfo.prettyName(session))\(name) — \(summary)"
    }

    /// Есть ли кого называть в окне «Кто это?» (включая спикеров с малой речью — их можно послушать и подписать).
    public var hasUnnamed: Bool { (unknownSpeakers ?? 0) + (lowSpeechSpeakers ?? 0) > 0 && txt != nil }

    /// Есть ли слова, о которых программа хочет спросить («Что это за слово?»).
    public var hasWordQuestions: Bool { (wordQuestions ?? 0) > 0 && txt != nil }
}

public struct Clip: Codable, Equatable, Sendable, Identifiable {
    public var path: String
    public var start: Double
    public var end: Double
    public var text: String
    public var id: String { path }
}

/// Спикер из `meetscribe who`.
public struct WhoSpeaker: Codable, Equatable, Sendable, Identifiable {
    public var key: String
    public var label: String
    public var speechS: Double
    public var status: String?
    public var candidate: String?
    public var score: Double?
    public var lowSpeech: Bool
    public var clips: [Clip]
    public var id: String { key }

    enum CodingKeys: String, CodingKey {
        case key, label, status, candidate, score, clips
        case speechS = "speech_s"
        case lowSpeech = "low_speech"
    }

    /// «Спикер 2 — 4:10 речи»
    public var title: String { "\(label) — \(StatusPresenter.speech(speechS)) речи" }

    /// «похоже на: Иван, 58%». Имя не склоняем — программа не знает падежей.
    public var candidateText: String? {
        guard let candidate, !candidate.isEmpty else { return nil }
        guard let score else { return "похоже на: \(candidate)" }
        return "похоже на: \(candidate), \(Int((score * 100).rounded()))%"
    }
}

public struct WhoResult: Codable, Equatable, Sendable {
    public var session: String
    public var dir: String
    public var txt: String?
    public var speakers: [WhoSpeaker]
    public var knownNames: [String]

    enum CodingKeys: String, CodingKey {
        case session, dir, txt, speakers
        case knownNames = "known_names"
    }
}

/// Ответ `meetscribe name`.
public struct NameResult: Codable, Equatable, Sendable {
    public var speaker: String
    public var name: String
    public var samplesInDb: Int?
    public var warnings: [String]

    enum CodingKeys: String, CodingKey {
        case speaker, name, warnings
        case samplesInDb = "samples_in_db"
    }
}

/// Ответ `meetscribe config get|set`.
public struct ConfigSnapshot: Codable, Equatable, Sendable {
    public var config: String
    public var values: [String: JSONValue]
    public var editable: [String]
    public var limits: [String: Int]?
    /// Личный файл настроек (config.local.toml), даже если его ещё нет.
    public var localConfig: String?
    /// Только в ответе `config set`: файл, куда записано значение.
    public var savedTo: String?

    enum CodingKeys: String, CodingKey {
        case config, values, editable, limits
        case localConfig = "local_config"
        case savedTo = "saved_to"
    }

    public func string(_ key: String) -> String { values[key]?.string ?? "" }
    /// Список строк.
    public func strings(_ key: String) -> [String] {
        guard case .array(let items)? = values[key] else { return [] }
        return items.compactMap(\.string)
    }
    public func limit(_ key: String, default fallback: Int) -> Int { limits?[key] ?? fallback }
    public func bool(_ key: String) -> Bool { values[key]?.bool ?? false }
    public func int(_ key: String) -> Int { values[key]?.int ?? 0 }
    public func double(_ key: String) -> Double { values[key]?.number ?? 0 }
    /// Знает ли движок такую настройку (старый — нет: тогда и показывать её незачем).
    public func has(_ key: String) -> Bool { values[key] != nil }
    /// Глоссарий: где лежит и что в нём; nil — движок старый и о глоссарии не сообщает.
    public var glossary: GlossaryInfo? { GlossaryInfo.parse(values["glossary"]) }
    public var llmFix: LlmFixInfo { LlmFixInfo.parse(values["llm_fix"]) }
    /// Приложения для встреч (`values["apps"]`), в порядке настроек.
    public var apps: [MeetingApp] { MeetingApp.parse(values["apps"]) }
}

/// Приложение для встреч из `config get`. Окно настроек показывает их и переключает только «записывать».
public struct MeetingApp: Equatable, Sendable, Identifiable {
    public var key: String
    public var name: String
    public var bundleID: String
    public var titleRegex: String
    public var excludeTitleRegex: String
    public var minWidth: Int
    public var minHeight: Int
    public var layer: Int
    public var enabled: Bool
    /// Заданы имя в списке окон и bundle ID; без них приложение не записывается, сколько ни включай.
    public var configured: Bool

    public var id: String { key }
    /// Ключ для `meetscribe config set`.
    public var enabledKey: String { "apps.\(key).enabled" }

    public init(key: String, name: String, bundleID: String = "", titleRegex: String = "", excludeTitleRegex: String = "",
                minWidth: Int = 300, minHeight: Int = 200, layer: Int = 0, enabled: Bool = true, configured: Bool = true) {
        self.key = key
        self.name = name
        self.bundleID = bundleID
        self.titleRegex = titleRegex
        self.excludeTitleRegex = excludeTitleRegex
        self.minWidth = minWidth
        self.minHeight = minHeight
        self.layer = layer
        self.enabled = enabled
        self.configured = configured
    }

    public static func parse(_ value: JSONValue?) -> [MeetingApp] {
        guard case .array(let items)? = value else { return [] }
        return items.compactMap { item in
            guard case .object(let o) = item, let key = o["key"]?.string, !key.isEmpty else { return nil }
            let name = o["name"]?.string ?? ""
            return MeetingApp(key: key, name: name.isEmpty ? key : name, bundleID: o["bundle_id"]?.string ?? "",
                              titleRegex: o["title_regex"]?.string ?? "", excludeTitleRegex: o["exclude_title_regex"]?.string ?? "",
                              minWidth: o["min_width"]?.int ?? 0, minHeight: o["min_height"]?.int ?? 0, layer: o["layer"]?.int ?? 0,
                              enabled: o["enabled"]?.bool ?? true, configured: o["configured"]?.bool ?? true)
        }
    }

    /// Правило окна встречи словами — для строки «только просмотр».
    public var rule: String {
        var parts = [titleRegex.isEmpty ? "любое окно" : "заголовок подходит под «\(titleRegex)»"]
        if !excludeTitleRegex.isEmpty { parts.append("кроме «\(excludeTitleRegex)»") }
        parts.append("не мельче \(minWidth)×\(minHeight)")
        if layer >= 0 { parts.append("слой \(layer)") }
        return parts.joined(separator: ", ")
    }
}

/// Где лежит движок и как его запускать.
public struct EngineConfig: Equatable, Sendable {
    public var python: String
    public var configPath: String

    public init(python: String, configPath: String) {
        self.python = python
        self.configPath = configPath
    }

    /// Порядок: переменные окружения (для проверок) -> Info.plist (вписывает build.sh) -> умолчания.
    public static func resolve(env: [String: String], info: [String: Any], home: String) -> EngineConfig {
        func pick(_ envKey: String, _ infoKey: String, _ fallback: String) -> String {
            if let v = env[envKey], !v.isEmpty { return v }
            if let v = info[infoKey] as? String, !v.isEmpty { return v }
            return fallback
        }
        return EngineConfig(
            python: pick("MEETSCRIBE_PYTHON", "MeetscribePython", home + "/.local/share/meetscribe-venv/bin/python"),
            configPath: pick("MEETSCRIBE_CONFIG", "MeetscribeConfig", home + "/meetscribe/config.toml"))
    }

    public func arguments(_ sub: [String]) -> [String] {
        ["-m", "meetscribe", "--config", configPath] + sub
    }

    /// Окружение дочернего процесса. У приложения, запущенного из Finder, в PATH нет Homebrew,
    /// а движку нужны конвертер звука и рекордер.
    public func environment(base: [String: String]) -> [String: String] {
        var env = base
        let extra = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
        var parts = (base["PATH"] ?? "").split(separator: ":").map(String.init)
        for p in extra where !parts.contains(p) { parts.append(p) }
        env["PATH"] = parts.joined(separator: ":")
        env["PYTHONUNBUFFERED"] = "1"            // иначе строки статуса застревают в буфере
        env["PYTHONIOENCODING"] = "utf-8"
        env["MEETSCRIBE_CONFIG"] = configPath
        return env
    }
}

/// Режет поток байтов из трубы на строки. Режем по байту перевода строки, а в текст переводим уже
/// целую строку: кириллица, разорванная границей блока, не портится.
public struct LineBuffer: Sendable {
    private var pending = Data()

    public init() {}

    public mutating func feed(_ chunk: Data) -> [String] {
        pending.append(chunk)
        var lines: [String] = []
        while let nl = pending.firstIndex(of: 0x0A) {
            let line = pending[pending.startIndex..<nl]
            lines.append(String(decoding: line, as: UTF8.self))
            pending = Data(pending[pending.index(after: nl)...])
        }
        return lines
    }

    /// Остаток без завершающего перевода строки (когда процесс завершился).
    public mutating func flush() -> String? {
        defer { pending = Data() }
        return pending.isEmpty ? nil : String(decoding: pending, as: UTF8.self)
    }
}
