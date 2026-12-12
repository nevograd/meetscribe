import EventKit
import Foundation
import MeetscribeCore

/// Снимок событий календаря для движка (`<папка записей>/.calendar.json`): из него берётся тема встречи для имени
/// папки. Читает календарь только приложение — у него и спрашивает разрешение macOS; движок читает готовый файл.
/// Снимок обновляется при запуске движка, раз в 5 минут и когда календарь меняется. Наружу он не уходит.
@MainActor
final class CalendarFeed {
    private let store = EKEventStore()
    private var dir: URL?
    private var timer: Timer?
    private var observer: NSObjectProtocol?
    private var lastNote: String?
    var log: (String) -> Void = { _ in }

    var permission: CalendarPermission {
        switch EKEventStore.authorizationStatus(for: .event) {
        case .fullAccess: return .full
        case .denied: return .denied
        case .notDetermined: return .notDetermined
        case .writeOnly: return .writeOnly
        case .restricted: return .restricted
        @unknown default: return .unknown
        }
    }

    /// Папка записей известна, когда движок сообщил о запуске; при её смене снимок пишется в новую.
    func start(recordings: String) {
        dir = URL(fileURLWithPath: recordings)
        if observer == nil {
            observer = NotificationCenter.default.addObserver(forName: .EKEventStoreChanged, object: store,
                                                              queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.write() }
            }
        }
        if timer == nil {
            let t = Timer(timeInterval: 300, repeats: true) { [weak self] _ in
                MainActor.assumeIsolated { self?.write() }
            }
            RunLoop.main.add(t, forMode: .common)
            timer = t
        }
        write()
    }

    /// Спросить разрешение (macOS покажет вопрос один раз) и сразу обновить снимок.
    func requestAccess(_ done: @escaping @MainActor (CalendarPermission) -> Void = { _ in }) {
        store.requestFullAccessToEvents { [weak self] granted, error in
            onMain {
                guard let self else { return }
                self.log("доступ к календарю: \(granted ? "дан" : "нет")" + (error.map { " (\($0.localizedDescription))" } ?? ""))
                self.write()
                done(self.permission)
            }
        }
    }

    func write() {
        guard let dir else { return }
        let access = permission
        let now = Date()
        var events: [CalendarEvent] = []
        if access == .full {
            let r = CalendarSnapshot.range(now: now)
            let found = store.events(matching: store.predicateForEvents(withStart: r.from, end: r.to, calendars: nil))
            events = found.compactMap { e in
                guard !e.isAllDay, e.status != .canceled, !Self.declined(e),
                      let title = e.title?.trimmingCharacters(in: .whitespacesAndNewlines), !title.isEmpty,
                      let start = e.startDate, let end = e.endDate else { return nil }
                return CalendarEvent(title: title, start: start, end: end)
            }
        }
        let url = dir.appendingPathComponent(CalendarSnapshot.fileName)
        do {
            try CalendarSnapshot.json(access: access, now: now, events: events).write(to: url, options: .atomic)
        } catch {
            log("не удалось записать снимок календаря: \(error.localizedDescription)")
            return
        }
        // в журнал — при смене доступа или папки: доступ и число событий, без названий
        let key = "\(access.rawValue) \(dir.path)"
        if key != lastNote {
            log("календарь: доступ \(access.text), событий в снимке: \(events.count)")
            lastNote = key
        }
    }

    private static func declined(_ e: EKEvent) -> Bool {
        e.attendees?.first(where: { $0.isCurrentUser })?.participantStatus == .declined
    }
}
