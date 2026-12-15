import Foundation

/// Что предложить вместо непонятного слова: термин из глоссария и насколько слово на него похоже.
public struct WordSuggestion: Codable, Equatable, Sendable, Identifiable {
    public var term: String
    public var score: Double
    public var id: String { term }

    public init(term: String, score: Double) {
        self.term = term
        self.score = score
    }

    /// «Это Pelican (сходство 78%)». Процент — созвучие, а не вероятность.
    public var button: String { "Это \(term) (сходство \(Int((score * 100).rounded()))%)" }
}

/// Место в стенограмме, где слово встретилось: реплика и фрагмент, чтобы послушать.
public struct WordPlace: Codable, Equatable, Sendable, Identifiable {
    public var utterance: Int
    public var time: Double
    public var speaker: String
    public var text: String
    public var heard: String
    /// Звуковой фрагмент; nil — звука встречи уже нет.
    public var clip: String?
    public var id: String { "\(utterance):\(heard)" }

    /// «12:05, Иван»
    public var caption: String { "\(WordText.time(time)), \(speaker)" }
}

/// Вопрос из `meetscribe words list --json`: слово, в котором программа не уверена.
public struct WordQuestion: Codable, Equatable, Sendable, Identifiable {
    public var id: String
    public var word: String
    public var forms: [String]
    public var count: Int
    public var suggestions: [WordSuggestion]
    public var places: [WordPlace]

    /// «пеликена» — 3 раза (ещё пишется: пеликену)
    public var title: String {
        var out = "«\(word)»"
        if count > 1 { out += " — \(WordText.times(count))" }
        let other = forms.filter { $0.lowercased() != word.lowercased() }
        if !other.isEmpty { out += " (ещё: \(other.joined(separator: ", ")))" }
        return out
    }
}

public struct WordQuestions: Codable, Equatable, Sendable {
    public var session: String
    public var dir: String
    public var txt: String?
    public var glossary: String
    public var glossaryOk: Bool
    public var glossaryError: String?
    /// Все термины и имена глоссария — для выбора из списка.
    public var terms: [String]
    public var questions: [WordQuestion]

    enum CodingKeys: String, CodingKey {
        case session, dir, txt, glossary, terms, questions
        case glossaryOk = "glossary_ok"
        case glossaryError = "glossary_error"
    }
}

/// Ответ `meetscribe words answer`.
public struct WordAnswer: Codable, Equatable, Sendable {
    public var session: String
    public var word: String
    /// fixed — исправлено, kept — обычное слово, skipped — пропущено.
    public var action: String
    public var to: String?
    public var changed: Int
    /// Что дописано в глоссарий: вариант «как слышится» или исключение; nil — глоссарий не менялся.
    public var learned: String?
    public var glossary: String
    public var glossaryError: String?
    public var left: Int

    enum CodingKeys: String, CodingKey {
        case session, word, action, to, changed, learned, glossary, left
        case glossaryError = "glossary_error"
    }

    /// Строка «что сделано» для окна.
    public var note: String {
        var out: String
        switch action {
        case "fixed":
            out = "«\(word)» → \(to ?? "?"): " + (changed > 0 ? "исправлено в стенограмме (\(WordText.places(changed)))"
                                                             : "в стенограмме такого слова уже нет")
            if let learned { out += ", вариант «\(learned)» записан в глоссарий" }
        case "kept":
            out = "«\(word)» — обычное слово" + (learned != nil ? ": записано в исключения глоссария" : "")
        default:
            out = "«\(word)» — пропущено"
        }
        if let glossaryError, !glossaryError.isEmpty { out += ". Глоссарий не изменён: \(glossaryError)" }
        return out
    }
}

public enum WordText {
    /// «2 раза», «5 раз», «21 раз».
    public static func times(_ n: Int) -> String {
        let few = (2...4).contains(n % 10) && !(12...14).contains(n % 100)
        return "\(n) \(few ? "раза" : "раз")"
    }

    /// «1 место», «2 места», «5 мест».
    public static func places(_ n: Int) -> String {
        let d = n % 10, h = n % 100
        if d == 1 && h != 11 { return "\(n) место" }
        if (2...4).contains(d) && !(12...14).contains(h) { return "\(n) места" }
        return "\(n) мест"
    }

    /// Время в записи: «05:07», «1:02:30».
    public static func time(_ seconds: Double) -> String {
        let s = max(0, Int(seconds))
        let (h, m, sec) = (s / 3600, s % 3600 / 60, s % 60)
        let mm = m < 10 ? "0\(m)" : "\(m)", ss = sec < 10 ? "0\(sec)" : "\(sec)"
        return h > 0 ? "\(h):\(mm):\(ss)" : "\(mm):\(ss)"
    }

    /// Пункт меню встречи.
    public static func menu(_ n: Int) -> String { "Что это за слово?… (\(n))" }
}

/// Состояние глоссария из `config get` (`values["glossary"]`): где лежит, читается ли, сколько в нём.
public struct GlossaryInfo: Equatable, Sendable {
    public var path: String
    public var exists: Bool
    public var ok: Bool
    public var error: String?
    public var terms: Int
    public var aliases: Int
    public var people: Int
    public var exceptions: Int

    public init(path: String = "", exists: Bool = false, ok: Bool = true, error: String? = nil,
                terms: Int = 0, aliases: Int = 0, people: Int = 0, exceptions: Int = 0) {
        self.path = path
        self.exists = exists
        self.ok = ok
        self.error = error
        self.terms = terms
        self.aliases = aliases
        self.people = people
        self.exceptions = exceptions
    }

    public static func parse(_ value: JSONValue?) -> GlossaryInfo? {
        guard case .object(let o)? = value, let path = o["path"]?.string else { return nil }
        return GlossaryInfo(path: path, exists: o["exists"]?.bool ?? false, ok: o["ok"]?.bool ?? true,
                            error: o["error"]?.string, terms: o["terms"]?.int ?? 0, aliases: o["aliases"]?.int ?? 0,
                            people: o["people"]?.int ?? 0, exceptions: o["exceptions"]?.int ?? 0)
    }

    /// Строка под путём: что в файле или что с ним не так.
    public var status: String {
        if !ok { return "Файл не читается: \(error ?? "ошибка")" }
        let counts = "терминов: \(terms), вариантов «как слышится»: \(aliases), имён: \(people), исключений: \(exceptions)"
        return exists ? counts.prefixUppercased + "." : "Файла ещё нет — он появится, когда вы его откроете. Пока " + counts + " (из прежних настроек)."
    }
}

/// Чем делается проход языковой модели (`postprocess.llm.*`).
public enum LlmFixChoice: String, CaseIterable, Identifiable, Sendable {
    /// Модель, которой пишутся итоги: она уже на диске.
    case summaryModel
    /// Другая модель MLX: имя в кэше моделей или папка.
    case otherModel
    /// Сервер моделей на этом же Mac (адрес вида http://localhost:…/v1).
    case server

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .summaryModel: return "Та же, что пишет итоги"
        case .otherModel: return "Другая модель на этом Mac"
        case .server: return "Сервер моделей на этом Mac"
        }
    }

    public static func current(backend: String, model: String) -> LlmFixChoice {
        if backend == "server" { return .server }
        return model.isEmpty ? .summaryModel : .otherModel
    }
}

/// Сведения о модели для прохода из `config get` (`values["llm_fix"]`).
public struct LlmFixInfo: Equatable, Sendable {
    public var defaultModel: String
    public var defaultReady: Bool
    /// Найдена ли на диске «другая модель»; nil — не проверялось (модель по умолчанию или сервер).
    public var modelReady: Bool?

    public init(defaultModel: String = "", defaultReady: Bool = false, modelReady: Bool? = nil) {
        self.defaultModel = defaultModel
        self.defaultReady = defaultReady
        self.modelReady = modelReady
    }

    public static func parse(_ value: JSONValue?) -> LlmFixInfo {
        guard case .object(let o)? = value else { return LlmFixInfo() }
        return LlmFixInfo(defaultModel: o["default_model"]?.string ?? "", defaultReady: o["default_ready"]?.bool ?? false,
                          modelReady: o["model_ready"]?.bool)
    }

    /// Предупреждение под выбором модели; nil — всё на месте.
    public func warning(_ choice: LlmFixChoice) -> String? {
        switch choice {
        case .summaryModel:
            return defaultReady ? nil : "Модель «\(defaultModel)» не скачана — скачайте её на вкладке «Итоги» (способ «на этом Mac»). Пока её нет, проход пропускается."
        case .otherModel:
            return modelReady == false ? "Такой модели на диске нет — проход будет пропускаться. Программа сама её не скачивает." : nil
        case .server:
            return nil
        }
    }
}
