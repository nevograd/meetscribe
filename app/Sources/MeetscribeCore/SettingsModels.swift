import Foundation

/// Размеры файлов по-русски: «895 МБ», «2,5 ГБ» (десятичные единицы, как в Finder).
public enum ByteFormat {
    public static func text(_ bytes: Int64) -> String {
        let b = Double(max(0, bytes))
        if b >= 999_500_000 {
            return String(format: "%.1f", b / 1e9).replacingOccurrences(of: ".", with: ",") + " ГБ"
        }
        if b >= 999_500 { return "\(Int((b / 1e6).rounded())) МБ" }
        if b >= 1000 { return "\(Int((b / 1e3).rounded())) КБ" }
        return "\(Int(b)) Б"
    }
}

/// Итог проверочного прогона модели (`meetscribe compare`, файл models_checked.json).
public struct ModelCheck: Codable, Equatable, Sendable {
    public var ok: Bool
    public var error: String?
    public var session: String?
    public var audioS: Double?
    public var asrS: Double?
    public var speedX: Double?
    public var wordsTotal: Int?
    public var utterances: Int?
    public var checkedAt: String?

    enum CodingKeys: String, CodingKey {
        case ok, error, session, utterances
        case audioS = "audio_s"
        case asrS = "asr_s"
        case speedX = "speed_x"
        case wordsTotal = "words_total"
        case checkedAt = "checked_at"
    }

    /// «04.12.2026» по времени этого Mac.
    public func dateText(timeZone: TimeZone = .current) -> String? {
        guard let date = StatusPresenter.parseDate(checkedAt) else { return nil }
        let f = DateFormatter()
        f.locale = Locale(identifier: "ru_RU")
        f.timeZone = timeZone
        f.dateFormat = "dd.MM.yyyy"
        return f.string(from: date)
    }
}

/// Модель распознавания из `meetscribe models list --json`.
public struct AsrModel: Codable, Equatable, Sendable, Identifiable {
    public var id: String
    public var title: String
    public var repo: String
    public var note: String
    public var usesGlossary: Bool
    public var selected: Bool
    public var installed: Bool
    public var installHint: String
    public var downloaded: Bool
    public var sizeBytes: Int64?
    public var expectedBytes: Int64
    public var verified: ModelCheck?
    public var lastCheck: ModelCheck?

    enum CodingKeys: String, CodingKey {
        case id, title, repo, note, selected, installed, downloaded, verified
        case usesGlossary = "uses_glossary"
        case installHint = "install_hint"
        case sizeBytes = "size_bytes"
        case expectedBytes = "expected_bytes"
        case lastCheck = "last_check"
    }

    /// «скачана, 1,6 ГБ» или «не скачана, ≈ 2,5 ГБ».
    public var sizeText: String {
        if downloaded { return "скачана, " + ByteFormat.text(sizeBytes ?? expectedBytes) }
        return "не скачана, ≈ " + ByteFormat.text(expectedBytes)
    }

    /// Отметка ставится только по прошедшему прогону; всё остальное — «не проверена».
    public var isVerified: Bool { verified?.ok == true }

    /// Что именно стоит за отметкой: когда, на какой записи и сколько слов получилось.
    public func checkText(timeZone: TimeZone = .current) -> String {
        if let v = verified, v.ok {
            var parts: [String] = []
            if let d = v.dateText(timeZone: timeZone) { parts.append(d) }
            if let s = v.session { parts.append("запись \(s)") }
            if let w = v.wordsTotal { parts.append("\(w) слов") }
            if let t = v.asrS, t > 0 {
                // Время — на все дорожки записи; «во сколько раз быстрее» движок считает по распознанному звуку.
                var speed = "распознавание заняло \(StatusPresenter.speech(t))"
                if let x = v.speedX, x > 0 {
                    speed += " (в " + String(format: "%.1f", x).replacingOccurrences(of: ".", with: ",") + " раза быстрее звука)"
                }
                parts.append(speed)
            }
            return "прошла проверочный прогон: " + parts.joined(separator: ", ")
        }
        if let c = lastCheck, !c.ok {
            return "проверочный прогон не прошла: " + (c.error ?? "причина не записана")
        }
        return "проверочного прогона не было"
    }

    /// Можно ли выбрать прямо сейчас, и если нет — почему.
    public var blocker: String? {
        installed ? nil : "не установлен пакет Python: \(installHint)"
    }
}

public struct ModelList: Codable, Equatable, Sendable {
    public var selected: String
    public var models: [AsrModel]
}

/// Строка `meetscribe models download --progress-json`.
public struct DownloadProgress: Codable, Equatable, Sendable {
    public var model: String
    public var phase: String                 // download | done | error | cancelled
    public var done: Int64?
    public var total: Int64?
    public var message: String?

    public init(model: String, phase: String, done: Int64? = nil, total: Int64? = nil, message: String? = nil) {
        self.model = model
        self.phase = phase
        self.done = done
        self.total = total
        self.message = message
    }

    public static func parse(line: String) -> DownloadProgress? {
        let t = line.trimmingCharacters(in: .whitespacesAndNewlines)
        guard t.hasPrefix("{") else { return nil }
        return try? JSONDecoder().decode(DownloadProgress.self, from: Data(t.utf8))
    }

    /// Доля от 0 до 1; nil — пока размер неизвестен.
    public var fraction: Double? {
        guard let done, let total, total > 0 else { return nil }
        return min(1, max(0, Double(done) / Double(total)))
    }

    /// «312 МБ из 895 МБ, 35%»
    public var text: String {
        guard let done, let total, total > 0 else { return "подключаюсь…" }
        return "\(ByteFormat.text(done)) из \(ByteFormat.text(total)), \(Int((fraction ?? 0) * 100))%"
    }
}

/// Человек из базы голосов (`meetscribe voices list --json`). Самих отпечатков в ответе нет.
public struct Person: Codable, Equatable, Sendable, Identifiable {
    public var name: String
    public var samples: Int
    public var speechS: Double
    public var lastAdded: String?
    public var sources: [String]

    public var id: String { name }

    enum CodingKeys: String, CodingKey {
        case name, samples, sources
        case speechS = "speech_s"
        case lastAdded = "last_added"
    }

    /// «образцов голоса: 3 · 4:10 речи · встреч: 2»
    public var detail: String {
        var parts = ["образцов голоса: \(samples)", "\(StatusPresenter.speech(speechS)) речи"]
        if !sources.isEmpty { parts.append("встреч: \(sources.count)") }
        return parts.joined(separator: " · ")
    }
}

public struct PeopleList: Codable, Equatable, Sendable {
    public var path: String
    public var people: [Person]
}

/// Ответ `meetscribe voices rename`.
public struct RenameResult: Codable, Equatable, Sendable {
    public var name: String
    public var samples: Int
    public var merged: Bool
}

/// Правка списка терминов в окне настроек. Окончательную проверку делает движок (`config set`);
/// здесь — то, что видно сразу, без запуска команды.
public enum Glossary {
    /// Список с добавленным термином или причина, почему добавить нельзя.
    public static func adding(_ raw: String, to list: [String], maxTerms: Int, maxLength: Int) -> Result<[String], GlossaryError> {
        let term = raw.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
        if term.isEmpty { return .failure(.empty) }
        if term.count > maxLength { return .failure(.tooLong(maxLength)) }
        if list.contains(where: { $0.caseInsensitiveCompare(term) == .orderedSame }) { return .failure(.duplicate(term)) }
        if list.count >= maxTerms { return .failure(.tooMany(maxTerms)) }
        return .success(list + [term])
    }

    public static func removing(_ term: String, from list: [String]) -> [String] {
        list.filter { $0 != term }
    }

    /// JSON-массив для `meetscribe config set asr.glossary '<…>'`.
    public static func json(_ list: [String]) -> String {
        let data = (try? JSONSerialization.data(withJSONObject: list, options: [.withoutEscapingSlashes])) ?? Data("[]".utf8)
        return String(decoding: data, as: UTF8.self)
    }
}

public enum GlossaryError: Error, Equatable, Sendable {
    case empty, duplicate(String), tooLong(Int), tooMany(Int)

    public var text: String {
        switch self {
        case .empty: return "Введите термин."
        case .duplicate(let t): return "«\(t)» уже есть в списке."
        case .tooLong(let n): return "Слишком длинно: термин — это слово или короткое название, не больше \(n) знаков."
        case .tooMany(let n): return "В списке уже \(n) терминов — больше Whisper не учтёт. Уберите редкие."
        }
    }
}

/// Замена после распознавания (`asr.replacements`): как модель пишет слово на слух -> как его писать.
public struct Replacement: Equatable, Sendable, Identifiable {
    public var to: String
    public var from: [String]

    public init(to: String, from: [String]) {
        self.to = to
        self.from = from
    }

    public var id: String { to }
    /// «эйт-вейв, эйтвэйв»
    public var fromText: String { from.joined(separator: ", ") }
}

/// Правка словаря замен в окне настроек. Как и с терминами, окончательно словарь проверяет движок
/// (`config set asr.replacements`): допустимые знаки, цепочки замен. Здесь — то, что видно сразу.
public enum Replacements {
    /// Из ответа `config get`: `[{"to": "8Wave", "from": ["эйт-вейв", "эйтвэйв"]}]`.
    public static func parse(_ value: JSONValue?) -> [Replacement] {
        guard case .array(let items)? = value else { return [] }
        return items.compactMap { item in
            guard case .object(let o) = item, let to = o["to"]?.string, case .array(let from)? = o["from"] else { return nil }
            return Replacement(to: to, from: from.compactMap(\.string))
        }
    }

    /// Словарь с новой заменой. Варианты — через запятую; если такое правильное написание уже есть,
    /// варианты добавляются к нему.
    public static func adding(variants raw: String, to rawTarget: String, list: [Replacement],
                              maxRules: Int, maxVariants: Int, maxLength: Int) -> Result<[Replacement], ReplacementError> {
        let target = squeeze(rawTarget)
        let variants = raw.split(whereSeparator: { ",;\n".contains($0) }).map { squeeze(String($0)) }.filter { !$0.isEmpty }
        if variants.isEmpty { return .failure(.noVariants) }
        if target.isEmpty { return .failure(.noTarget) }
        if let long = ([target] + variants).first(where: { $0.count > maxLength }) { return .failure(.tooLong(long, maxLength)) }
        var out = list
        let index = out.firstIndex(where: { $0.to == target })
        if index == nil, let other = out.first(where: { key($0.to) == key(target) }) { return .failure(.caseClash(other.to)) }
        var current = index.map { out[$0].from } ?? []
        var added = 0
        for v in variants {
            if v == target { return .failure(.sameAsTarget(v)) }
            if let owner = list.first(where: { r in r.to != target && r.from.contains(where: { key($0) == key(v) }) }) {
                return .failure(.taken(v, owner.to))
            }
            if current.contains(where: { key($0) == key(v) }) { continue }
            current.append(v)
            added += 1
        }
        if added == 0 { return .failure(.duplicate) }
        if current.count > maxVariants { return .failure(.tooManyVariants(maxVariants)) }
        if let i = index {
            out[i].from = current
        } else {
            if out.count >= maxRules { return .failure(.tooManyRules(maxRules)) }
            out.append(Replacement(to: target, from: current))
        }
        return .success(out)
    }

    public static func removing(_ target: String, from list: [Replacement]) -> [Replacement] {
        list.filter { $0.to != target }
    }

    /// JSON-массив для `meetscribe config set asr.replacements '<…>'`.
    public static func json(_ list: [Replacement]) -> String {
        let object = list.map { ["to": $0.to, "from": $0.from] as [String: Any] }
        let data = (try? JSONSerialization.data(withJSONObject: object, options: [.sortedKeys, .withoutEscapingSlashes])) ?? Data("[]".utf8)
        return String(decoding: data, as: UTF8.self)
    }

    private static func squeeze(_ text: String) -> String {
        text.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
    }

    /// Вид для сравнения: движок не различает регистр, «ё» и «е», пробел и дефис.
    private static func key(_ text: String) -> String {
        text.lowercased().replacingOccurrences(of: "ё", with: "е").replacingOccurrences(of: "-", with: " ")
    }
}

public enum ReplacementError: Error, Equatable, Sendable {
    case noVariants, noTarget, duplicate
    case tooLong(String, Int), sameAsTarget(String), taken(String, String), caseClash(String)
    case tooManyVariants(Int), tooManyRules(Int)

    public var text: String {
        switch self {
        case .noVariants: return "Впишите, как слово распознаётся: один или несколько вариантов через запятую."
        case .noTarget: return "Впишите, как писать правильно."
        case .duplicate: return "Такие варианты у этой замены уже есть."
        case .tooLong(let t, let n): return "«\(t.prefix(20))…» — слишком длинно: не больше \(n) знаков."
        case .sameAsTarget(let v): return "Вариант «\(v)» совпадает с правильным написанием."
        case .taken(let v, let to): return "«\(v)» уже заменяется на «\(to)»."
        case .caseClash(let to): return "Замена на «\(to)» уже есть — напишите так же, с тем же регистром."
        case .tooManyVariants(let n): return "У одной замены не больше \(n) вариантов."
        case .tooManyRules(let n): return "В словаре уже \(n) замен — больше нельзя."
        }
    }
}

/// Подпись в настройках про срок хранения сырых дорожек (`output.raw_keep_days`).
public enum RawRetention {
    public static func caption(days: Int) -> String {
        guard days > 0 else {
            return "Срок хранения не задан: сырые дорожки лежат, пока вы не удалите их сами."
        }
        let word = days % 10 == 1 && days % 100 != 11 ? "день"
            : (2...4).contains(days % 10) && !(12...14).contains(days % 100) ? "дня" : "дней"
        return "Сырые дорожки удаляются сами через \(days) \(word) после готовой стенограммы (config.toml, raw_keep_days; 0 — хранить всегда). Остаются mp3 и стенограмма. Чтобы сохранить дорожки одной встречи, положите в её папку файл .keep."
    }
}
