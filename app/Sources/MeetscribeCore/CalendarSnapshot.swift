import Foundation

/// Доступ приложения к календарю macOS. Тема встречи в имени папки берётся из события, которое идёт во время записи
/// (решение владельца 12.12.2026); без доступа тему даст модель итогов.
public enum CalendarPermission: String, Sendable {
    case full, denied, notDetermined, writeOnly, restricted, unknown

    public var text: String {
        switch self {
        case .full: return "есть"
        case .denied: return "нет"
        case .notDetermined: return "ещё не спрашивали"
        case .writeOnly: return "только добавление событий"
        case .restricted: return "запрещён правилами Mac"
        case .unknown: return "неизвестно"
        }
    }

    /// macOS спросит один раз; потом — только в Системных настройках.
    public var canAsk: Bool { self == .notDetermined }

    public var note: String {
        switch self {
        case .full:
            return "Тема встречи в имени папки — из события календаря, которое идёт во время записи; нет события — из итогов."
        case .notDetermined:
            return "Тема встречи в имени папки может браться из календаря — нажмите «Разрешить…». Пока — из итогов встречи."
        default:
            return "Без доступа к календарю тему встречи в имени папки придумывает модель итогов. Включить: «Открыть…» → Meetscribe."
        }
    }
}

public struct CalendarEvent: Equatable, Sendable {
    public var title: String
    public var start: Date
    public var end: Date
    public init(title: String, start: Date, end: Date) {
        self.title = title
        self.start = start
        self.end = end
    }
}

/// Снимок событий для движка: `<папка записей>/.calendar.json`. Движок берёт из него тему, когда начинается запись
/// и когда переименовывает встречу (titles.calendar_title). Отклонённые, отменённые события и события на весь день
/// сюда не попадают. Без доступа в файле только `access` — прежние события затираются.
public enum CalendarSnapshot {
    public static let fileName = ".calendar.json"
    /// За сколько дней назад: встречу переименовывают и после итогов, а они у длинной встречи пишутся не сразу.
    public static let pastDays = 14
    public static let futureDays = 1

    public static func range(now: Date) -> (from: Date, to: Date) {
        (now.addingTimeInterval(-Double(pastDays) * 86_400), now.addingTimeInterval(Double(futureDays) * 86_400))
    }

    public static func json(access: CalendarPermission, now: Date, events: [CalendarEvent],
                            timeZone: TimeZone = .current) -> Data {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        f.timeZone = timeZone
        var obj: [String: Any] = ["access": access.rawValue, "updated_at": f.string(from: now)]
        if access == .full {
            let r = range(now: now)
            obj["from"] = f.string(from: r.from)
            obj["to"] = f.string(from: r.to)
            obj["events"] = events.sorted { $0.start < $1.start }.map {
                ["title": $0.title, "start": f.string(from: $0.start), "end": f.string(from: $0.end)]
            }
        }
        return (try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys])) ?? Data("{}".utf8)
    }
}
