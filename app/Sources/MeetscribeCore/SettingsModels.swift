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
    /// Итоги встречи: включены ли и кто их пишет. nil — движок прежней версии.
    public var summary: SummaryInfo?
}

/// Что у способа можно настроить в окне: модель, а у внешней службы ещё адрес и ключ (сам ключ сюда не приходит).
public struct SummaryConnection: Codable, Equatable, Sendable {
    public var model: String
    public var modelDefault: String?
    public var modelHint: String?
    public var baseURL: String?
    public var baseURLDefault: String?
    public var hasKey: Bool?
    /// Откуда ключ: `keychain` — связка ключей macOS, `env` — переменная окружения; nil — ключа нет.
    public var keySource: String?

    enum CodingKeys: String, CodingKey {
        case model
        case modelDefault = "model_default"
        case modelHint = "model_hint"
        case baseURL = "base_url"
        case baseURLDefault = "base_url_default"
        case hasKey = "has_key"
        case keySource = "key_source"
    }

    public init(model: String, modelDefault: String? = nil, modelHint: String? = nil, baseURL: String? = nil,
                baseURLDefault: String? = nil, hasKey: Bool? = nil, keySource: String? = nil) {
        self.model = model
        self.modelDefault = modelDefault
        self.modelHint = modelHint
        self.baseURL = baseURL
        self.baseURLDefault = baseURLDefault
        self.hasKey = hasKey
        self.keySource = keySource
    }
}

/// Способ писать итоги встречи: внешняя программа или служба (текст встречи уходит наружу) или модель на этом Mac.
public struct SummaryBackend: Codable, Equatable, Sendable, Identifiable {
    public var id: String
    public var title: String
    public var note: String
    /// Что известно о готовности словами (для внешней программы — где она найдена, для службы — есть ли ключ).
    public var detail: String
    public var selected: Bool
    public var ready: Bool
    /// Локальная модель, которую нужно скачать; nil — у способа модели на диске нет.
    public var model: AsrModel?
    /// `program` — внешняя программа, `api` — внешняя служба с ключом, `local` — модель на этом Mac.
    public var kind: String?
    public var connection: SummaryConnection?

    public init(id: String, title: String, note: String = "", detail: String = "", selected: Bool = false,
                ready: Bool = false, model: AsrModel? = nil, kind: String? = nil, connection: SummaryConnection? = nil) {
        self.id = id
        self.title = title
        self.note = note
        self.detail = detail
        self.selected = selected
        self.ready = ready
        self.model = model
        self.kind = kind
        self.connection = connection
    }

    public var isService: Bool { kind == "api" }

    /// «скачана, 6,0 ГБ» у локальной модели, иначе — что известно о программе или службе.
    public var statusText: String { model?.sizeText ?? detail }

    /// Почему способ сейчас не сработает; nil — готов.
    public var blocker: String? {
        if ready { return nil }
        if let m = model { return m.blocker ?? (m.downloaded ? nil : "модель не скачана") }
        return detail.isEmpty ? "не готов" : detail
    }

    /// Подпись кнопки в строке способа; nil — кнопки нет (способ уже выбран и готов).
    public var buttonTitle: String? {
        if let m = model, !m.downloaded { return selected ? "Скачать" : "Скачать и выбрать" }
        if isService && !ready { return "Подключить…" }          // сначала ключ: без него выбирать нечего
        return selected ? nil : "Выбрать"
    }

    /// Можно ли убрать ключ из окна: только тот, что лежит в связке (переменную окружения окно не меняет).
    public var canForgetKey: Bool { connection?.keySource == "keychain" }

    /// Ключ настройки, в котором лежит модель (`summary.openai_model`) или адрес способа.
    public func settingKey(_ what: String) -> String { "summary.\(id)_\(what)" }
}

/// Ответ `meetscribe summary-backend check <способ>`: отвечает ли способ на короткий проверочный запрос.
public struct SummaryCheck: Codable, Equatable, Sendable {
    public var backend: String
    public var ok: Bool
    public var message: String
    public var model: String?

    public init(backend: String, ok: Bool, message: String, model: String? = nil) {
        self.backend = backend
        self.ok = ok
        self.message = message
        self.model = model
    }

    /// «ChatGPT: отвечает за 2 с, модель …» или «ChatGPT не отвечает: причина».
    public func text(title: String) -> String {
        ok ? "\(title): \(message)" : "\(title) не отвечает: \(message)"
    }
}

/// Ответ `meetscribe models remove <модель>`.
public struct ModelRemoval: Codable, Equatable, Sendable {
    public var model: String
    public var removed: Bool
    public var freedBytes: Int64

    enum CodingKeys: String, CodingKey {
        case model, removed
        case freedBytes = "freed_bytes"
    }

    public var text: String { "Модель удалена с диска, освободилось " + ByteFormat.text(freedBytes) + "." }
}

public struct SummaryInfo: Codable, Equatable, Sendable {
    public var enabled: Bool
    public var backend: String
    public var backends: [SummaryBackend]

    public init(enabled: Bool, backend: String, backends: [SummaryBackend]) {
        self.enabled = enabled
        self.backend = backend
        self.backends = backends
    }

    /// Итоги включены, но выбранный способ не готов: предупреждение под выключателем.
    public var warning: String? {
        guard enabled, let b = backends.first(where: \.selected), let why = b.blocker else { return nil }
        return "Сейчас итоги писаться не будут: \(why)."
    }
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

/// Вкладки окна настроек, по порядку.
public enum SettingsTab: String, CaseIterable, Identifiable, Sendable {
    case record, recognition, summary, people, system

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .record: return "Запись"
        case .recognition: return "Распознавание"
        case .summary: return "Итоги"
        case .people: return "Люди"
        case .system: return "Система"
        }
    }

    /// Значок SF Symbols для вкладки.
    public var icon: String {
        switch self {
        case .record: return "record.circle"
        case .recognition: return "waveform"
        case .summary: return "doc.text"
        case .people: return "person.2"
        case .system: return "gearshape"
        }
    }

    /// Вкладка по имени (`recognition`) или заголовку («Распознавание») — для `MEETSCRIBE_SETTINGS_TAB` на снимках.
    public static func named(_ name: String?) -> SettingsTab? {
        guard let name = name?.trimmingCharacters(in: .whitespaces), !name.isEmpty else { return nil }
        return allCases.first { $0.rawValue == name || $0.title.lowercased() == name.lowercased() }
    }
}

/// Разрешение на уведомления macOS — как его показывать в настройках.
public enum NotificationPermission: String, Sendable {
    case authorized, denied, notDetermined, unavailable, unknown

    public var text: String {
        switch self {
        case .authorized: return "разрешены"
        case .denied: return "запрещены"
        case .notDetermined: return "ещё не спрашивали"
        case .unavailable: return "недоступны вне .app"
        case .unknown: return "неизвестно"
        }
    }

    /// Можно попросить разрешение прямо из приложения (macOS спросит один раз); иначе — только в Системных настройках.
    public var canAsk: Bool { self == .notDetermined }

    /// Чем грозит, если уведомлений нет. nil — всё в порядке или проверить нельзя.
    public var warning: String? {
        let lost = "«Стенограмма готова», «Итоги встречи готовы», «Микрофон вас не слышит» и сообщения об ошибках не появятся"
        switch self {
        case .denied:
            return "Уведомления выключены: \(lost). Включить: «Открыть…» → Meetscribe → «Разрешить уведомления»."
        case .notDetermined:
            return "Meetscribe ещё не спрашивал разрешения на уведомления: \(lost), пока вы не нажмёте «Разрешить…»."
        default:
            return nil
        }
    }
}

/// Тексты окна настроек, которые стоит проверять тестами.
public enum SettingsText {
    /// После `config set`: в какой файл ушло значение (личное — в config.local.toml, остальное — в config.toml).
    public static func saved(to path: String?) -> String {
        guard let path, !path.isEmpty else { return "Сохранено." }
        return "Сохранено в \(URL(fileURLWithPath: path).lastPathComponent)."
    }

    /// Подсказка на вкладке «Запись», если на вкладке «Система» что-то не так.
    public static func systemProblems(screenRecording: Bool, notifications: NotificationPermission) -> String? {
        var what: [String] = []
        if !screenRecording { what.append("нет разрешения «Запись экрана»") }
        if notifications.warning != nil { what.append("уведомления выключены") }
        guard !what.isEmpty else { return nil }
        return "⚠ " + what.joined(separator: ", ").prefixUppercased + " — подробнее на вкладке «Система»."
    }
}

extension String {
    var prefixUppercased: String { prefix(1).uppercased() + dropFirst() }
}
