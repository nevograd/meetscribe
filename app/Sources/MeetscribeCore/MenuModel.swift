import Foundation

public enum PauseKind: String, Equatable, Sendable {
    case hour, endOfDay, forever
}

/// Что делает пункт меню. Само действие выполняет приложение (AppController.perform).
public enum MenuAction: Equatable, Sendable {
    case none
    case recordNow, stopRecording
    case pause(PauseKind), resume
    case who(session: String)
    /// Окно «Что это за слово?»: слова встречи, в которых программа не уверена.
    case words(session: String)
    /// Заявка движку «напиши итоги этой встречи»; force — переписать готовые (прежние останутся в .bak).
    case summarize(session: String, force: Bool)
    /// В Корзину: только аудио встречи (стенограмма и итоги остаются) или папку встречи целиком. Сначала — подтверждение.
    case trashAudio(session: String), trashMeeting(session: String)
    case open(path: String)
    case reveal(path: String)
    case openRecordings, settings, log, restartEngine
    case grantScreenRecording, grantMicrophone
    case quit
}

public struct MenuEntry: Equatable, Sendable {
    public var title: String
    public var action: MenuAction
    public var enabled: Bool
    public var children: [MenuEntry]
    public var isSeparator: Bool

    public init(_ title: String, _ action: MenuAction = .none, enabled: Bool = true, children: [MenuEntry] = []) {
        self.title = title
        self.action = action
        self.enabled = enabled && (action != .none || !children.isEmpty)
        self.children = children
        self.isSeparator = false
    }

    public static let separator: MenuEntry = {
        var e = MenuEntry("")
        e.isSeparator = true
        return e
    }()

    /// Текстовый вид — для проверки меню без экрана (`Meetscribe --dump-menu`) и для тестов.
    public func dump(indent: String = "") -> [String] {
        if isSeparator { return [indent + "────"] }
        let mark = enabled ? "" : "  (неактивен)"
        return [indent + title + mark] + children.flatMap { $0.dump(indent: indent + "    ") }
    }
}

public struct Permissions: Equatable, Sendable {
    public var screenRecording: Bool
    public var microphone: Bool

    public init(screenRecording: Bool = true, microphone: Bool = true) {
        self.screenRecording = screenRecording
        self.microphone = microphone
    }
}

/// Вопрос перед «Удалить все аудио» и «Удалить встречу». Всё уходит в Корзину — место освободится, когда её очистят.
public struct RemovalPrompt: Equatable, Sendable {
    public var title: String
    public var body: String
    public var button: String

    public static func make(session: String, audioOnly: Bool, audioBytes: Int64? = nil) -> RemovalPrompt {
        let name = SessionInfo.prettyName(session)
        let freed = "\n\nФайлы уйдут в Корзину; место на диске освободится, когда вы её очистите."
        if audioOnly {
            let size = audioBytes.flatMap { $0 > 0 ? " — \(ByteFormat.text($0))" : nil } ?? ""
            return RemovalPrompt(
                title: "Удалить аудио встречи \(name)?",
                body: "Удалятся обе дорожки записи, mp3 и фрагменты для «Кто это?»\(size). Стенограмма и итоги останутся, "
                    + "но заново распознать встречу и послушать голоса в «Кто это?» будет нельзя." + freed,
                button: "Удалить аудио")
        }
        return RemovalPrompt(
            title: "Удалить встречу \(name)?",
            body: "Удалится вся папка встречи: запись, стенограмма и итоги. Голоса, уже записанные в базу, останутся." + freed,
            button: "Удалить встречу")
    }
}

public enum MenuModel {
    public static let recentLimit = 5

    /// - Parameters:
    ///   - status: последнее состояние движка; nil — движок ещё ничего не сообщил.
    ///   - engineStopped: причина, если оболочка перестала перезапускать движок.
    public static func build(status: EngineStatus?, engineStopped: String?, sessions: [SessionInfo],
                             permissions: Permissions = Permissions(), now: Date = Date(),
                             timeZone: TimeZone = .current) -> [MenuEntry] {
        var items: [MenuEntry] = []
        let recording = status?.state == .recording

        if let engineStopped {
            items.append(MenuEntry("Движок остановлен: \(engineStopped)"))
            items.append(MenuEntry("Перезапустить движок", .restartEngine))
        } else if let status {
            items.append(MenuEntry(StatusPresenter.line(status, now: now, timeZone: timeZone)))
            if recording, let session = status.session { items.append(MenuEntry("Сессия \(session)")) }
            if let queue = queueEntry(status) { items.append(queue) }
        } else {
            items.append(MenuEntry("Запускаю движок…"))
        }
        if !permissions.screenRecording {
            items.append(MenuEntry("⚠ Нет разрешения «Запись экрана» — открыть настройки…", .grantScreenRecording))
        }
        if !permissions.microphone {
            items.append(MenuEntry("⚠ Нет разрешения «Микрофон» — открыть настройки…", .grantMicrophone))
        }
        items.append(.separator)

        let live = engineStopped == nil && status != nil
        if recording {
            items.append(MenuEntry("Остановить запись", .stopRecording, enabled: live))
        } else {
            items.append(MenuEntry("Записать сейчас", .recordNow, enabled: live))
        }
        if status?.autoRecord == false {
            items.append(MenuEntry("Автозапись выключена в настройках"))
        } else if status?.pausedUntil != nil {
            items.append(MenuEntry("Возобновить автозапись", .resume, enabled: live))
        } else {
            items.append(MenuEntry("Пауза автозаписи", enabled: live, children: [
                MenuEntry("На 1 час", .pause(.hour)),
                MenuEntry("До конца дня", .pause(.endOfDay)),
                MenuEntry("Выключить (пока не включу сам)", .pause(.forever)),
            ]))
        }
        items.append(.separator)

        let recent = Array(sessions.prefix(recentLimit))
        if recent.isEmpty {
            items.append(MenuEntry("Последние встречи: пока нет"))
        } else {
            items.append(MenuEntry("Последние встречи", children: recent.map(sessionEntry)))
        }
        if let s = sessions.first(where: { ($0.unknownSpeakers ?? 0) > 0 && $0.txt != nil }) {
            items.append(MenuEntry("Кто это?… (\(SessionInfo.prettyName(s.session)), не названо: \(s.unknownSpeakers ?? 0))",
                                   .who(session: s.session)))
        } else {
            items.append(MenuEntry("Кто это?… (все названы)"))
        }
        if let s = sessions.first(where: \.hasWordQuestions) {
            items.append(MenuEntry("Что это за слово?… (\(SessionInfo.prettyName(s.session)), слов: \(s.wordQuestions ?? 0))",
                                   .words(session: s.session)))
        }
        items.append(MenuEntry("Открыть папку записей", .openRecordings))
        items.append(.separator)
        items.append(MenuEntry("Настройки…", .settings))
        items.append(MenuEntry("Журнал", .log))
        items.append(.separator)
        items.append(MenuEntry(recording ? "Выход (запись будет остановлена и сохранена)" : "Выход", .quit))
        return items
    }

    /// «Очередь обработки: 2» с перечнем; nil — показывать нечего (пусто или идёт одна работа: она в строке статуса).
    static func queueEntry(_ status: EngineStatus) -> MenuEntry? {
        guard let queue = status.queue, queue.contains(where: { $0.state != "running" }) else { return nil }
        let why = status.meeting.map { " — ждёт: \($0)" } ?? ""
        return MenuEntry("Очередь обработки: \(queue.count)\(why)", children: queue.map { MenuEntry($0.title) })
    }

    static func sessionEntry(_ s: SessionInfo) -> MenuEntry {
        var children: [MenuEntry] = []
        if let txt = s.txt { children.append(MenuEntry("Открыть стенограмму", .open(path: txt))) }
        if let md = s.summaryPath { children.append(MenuEntry("Открыть итоги", .open(path: md))) }
        if let mp3 = s.mp3 { children.append(MenuEntry("Открыть запись (mp3)", .open(path: mp3))) }
        children.append(MenuEntry("Показать в Finder", .reveal(path: s.dir)))
        if s.hasUnnamed { children.append(MenuEntry("Кто это?…", .who(session: s.session))) }
        if s.hasWordQuestions { children.append(MenuEntry(WordText.menu(s.wordQuestions ?? 0), .words(session: s.session))) }
        if s.txt != nil { children += summaryEntries(s) }
        children += removalEntries(s)
        return MenuEntry(s.menuTitle, children: children)
    }

    /// Освободить место: аудио встречи или всю встречу — в Корзину. Пока встреча пишется, обрабатывается или по ней
    /// пишутся итоги, трогать её нельзя. Аудио отдельно — только у готовой стенограммы: иначе от встречи ничего не останется.
    static func removalEntries(_ s: SessionInfo) -> [MenuEntry] {
        let busy = s.state == "recording" || s.state == "running" || s.summaryState == "running"
        var out: [MenuEntry] = [.separator]
        if s.state == "done", s.txt != nil {
            if s.audioBytes == 0 {
                out.append(MenuEntry("Аудио удалено"))
            } else {
                let size = s.audioBytes.map { " (\(ByteFormat.text($0)))" } ?? ""
                out.append(MenuEntry("Удалить все аудио\(size)…", .trashAudio(session: s.session), enabled: !busy))
            }
        }
        out.append(MenuEntry("Удалить встречу…", .trashMeeting(session: s.session), enabled: !busy))
        return out
    }

    /// Итоги встречи: что с ними сейчас и что можно сделать. Писать их можно только по готовой стенограмме.
    static func summaryEntries(_ s: SessionInfo) -> [MenuEntry] {
        let why = (s.summaryMessage ?? "").prefix(90)
        switch s.summaryState {
        case "queued":
            return [MenuEntry("Итоги в очереди…")]
        case "running":
            return [MenuEntry("Итоги пишутся…")]
        case "error":
            return [MenuEntry("Итоги не получились" + (why.isEmpty ? "" : ": \(why)")),
                    MenuEntry("Написать итоги ещё раз", .summarize(session: s.session, force: s.summaryPath != nil))]
        case "skipped" where s.summaryPath == nil:
            return [MenuEntry("Итогов нет" + (why.isEmpty ? "" : ": \(why)"))]
        default:
            return s.summaryPath != nil
                ? [MenuEntry("Написать итоги заново", .summarize(session: s.session, force: true))]
                : [MenuEntry("Написать итоги", .summarize(session: s.session, force: false))]
        }
    }
}
