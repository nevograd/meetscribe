import Foundation
import MeetscribeCore
import UserNotifications

/// Уведомления macOS с кнопками действий.
@MainActor
final class Notifier: NSObject, UNUserNotificationCenterDelegate {
    static let discardAction = "meetscribe.discard"
    static let whoAction = "meetscribe.who"
    static let txtAction = "meetscribe.txt"
    static let summaryAction = "meetscribe.summary"
    static let logAction = "meetscribe.log"
    private static let whoCategory = "transcriptWho"

    /// (вид уведомления, действие, сессия, путь к .txt, есть ли кого называть)
    var onResponse: (Notice.Kind, String, String?, String?, Bool) -> Void = { _, _, _, _, _ in }
    var log: (String) -> Void = { _ in }

    /// Вне .app (голый исполняемый файл) центра уведомлений нет — обращение к нему роняет процесс.
    private var center: UNUserNotificationCenter? {
        Bundle.main.bundleIdentifier == nil ? nil : UNUserNotificationCenter.current()
    }

    func setup(askPermission: Bool) {
        guard let center else { return }
        center.delegate = self
        let discard = UNNotificationAction(identifier: Self.discardAction, title: "Не записывать эту встречу",
                                           options: [.destructive])
        let who = UNNotificationAction(identifier: Self.whoAction, title: "Кто это?", options: [.foreground])
        let txt = UNNotificationAction(identifier: Self.txtAction, title: "Открыть стенограмму", options: [.foreground])
        let openLog = UNNotificationAction(identifier: Self.logAction, title: "Открыть журнал", options: [.foreground])
        let summary = UNNotificationAction(identifier: Self.summaryAction, title: "Открыть итоги", options: [.foreground])
        center.setNotificationCategories([
            UNNotificationCategory(identifier: Notice.Kind.recordingStarted.rawValue, actions: [discard], intentIdentifiers: []),
            UNNotificationCategory(identifier: Self.whoCategory, actions: [who, txt], intentIdentifiers: []),
            UNNotificationCategory(identifier: Notice.Kind.transcriptReady.rawValue, actions: [txt], intentIdentifiers: []),
            UNNotificationCategory(identifier: Notice.Kind.summaryReady.rawValue, actions: [summary], intentIdentifiers: []),
            UNNotificationCategory(identifier: Notice.Kind.error.rawValue, actions: [openLog], intentIdentifiers: []),
        ])
        guard askPermission else { return }
        center.requestAuthorization(options: [.alert, .sound]) { [weak self] granted, error in
            let text = "разрешение на уведомления: \(granted ? "есть" : "нет")"
                + (error.map { " (\($0.localizedDescription))" } ?? "")
            onMain { [weak self] in self?.log(text) }
        }
    }

    func post(_ notice: Notice) {
        log("уведомление: \(notice.title) — \(notice.body)")
        guard let center else { return }
        let content = UNMutableNotificationContent()
        content.title = notice.title
        content.body = notice.body
        let canName = notice.kind == .transcriptReady && notice.unknownSpeakers > 0
        content.categoryIdentifier = canName ? Self.whoCategory : notice.kind.rawValue
        var info = ["kind": notice.kind.rawValue, "who": canName ? "1" : "0"]
        if let session = notice.session { info["session"] = session }
        if let txt = notice.txt { info["txt"] = txt }
        content.userInfo = info
        if [.micSilent, .systemSilent, .error].contains(notice.kind) { content.sound = .default }
        center.add(UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)) { [weak self] error in
            guard let error else { return }
            let text = "уведомление не показано: \(error.localizedDescription)"
            onMain { [weak self] in self?.log(text) }
        }
    }

    func permission(_ done: @escaping @MainActor (NotificationPermission) -> Void) {
        guard let center else { done(.unavailable); return }
        center.getNotificationSettings { settings in
            let p: NotificationPermission
            switch settings.authorizationStatus {
            case .authorized, .provisional: p = .authorized
            case .denied: p = .denied
            case .notDetermined: p = .notDetermined
            default: p = .unknown
            }
            onMain { done(p) }
        }
    }

    /// Кнопка «Разрешить…» в настройках: macOS спрашивает один раз, дальше — только в Системных настройках.
    func requestPermission(_ done: @escaping @MainActor (NotificationPermission) -> Void) {
        guard let center else { done(.unavailable); return }
        center.requestAuthorization(options: [.alert, .sound]) { [weak self] granted, error in
            let text = "разрешение на уведомления (из настроек): \(granted ? "есть" : "нет")"
                + (error.map { " (\($0.localizedDescription))" } ?? "")
            onMain { [weak self] in
                self?.log(text)
                self?.permission(done)
            }
        }
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                            withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner, .list, .sound])
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                            withCompletionHandler completionHandler: @escaping () -> Void) {
        let info = response.notification.request.content.userInfo
        let kind = (info["kind"] as? String).flatMap(Notice.Kind.init(rawValue:))
        let session = info["session"] as? String
        let txt = info["txt"] as? String
        let canName = (info["who"] as? String) == "1"
        let action = response.actionIdentifier
        onMain { [weak self] in
            if let kind { self?.onResponse(kind, action, session, txt, canName) }
        }
        completionHandler()
    }
}
