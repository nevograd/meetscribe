import AVFoundation
import AppKit
import MeetscribeCore
import UserNotifications

private final class ActionBox: NSObject {
    let action: MenuAction
    init(_ action: MenuAction) { self.action = action }
}

/// Значок в строке меню, меню, уведомления и связь с движком.
@MainActor
final class AppController: NSObject, NSApplicationDelegate, NSMenuDelegate {
    let engine: EngineConfig
    let log: LogFile
    let supervisor: EngineSupervisor
    let notifier = Notifier()
    /// Снимок событий календаря для движка: тема встречи в имени папки.
    let calendar = CalendarFeed()
    let windows: WindowManager
    /// Проверочный запуск: не просить разрешений и не трогать уведомления (MEETSCRIBE_NO_PROMPTS=1).
    let quiet: Bool

    private var statusItem: NSStatusItem!
    private let menu = NSMenu()
    private var menuOpen = false
    private var status: EngineStatus?
    private var sessions: [SessionInfo] = []
    private var recordingsDir: String?
    private var timer: Timer?
    private var restartPending = false
    /// `--log-menu`: писать в журнал состав меню при каждой перестройке (проверка без экрана).
    private let logMenu = CommandLine.arguments.contains("--log-menu")
    private var signalSources: [DispatchSourceSignal] = []

    override init() {
        let env = ProcessInfo.processInfo.environment
        engine = EngineConfig.resolve(env: env, info: Bundle.main.infoDictionary ?? [:],
                                      home: FileManager.default.homeDirectoryForCurrentUser.path)
        log = LogFile(url: env["MEETSCRIBE_LOG"].map { URL(fileURLWithPath: $0) } ?? LogFile.standard)
        supervisor = EngineSupervisor(config: engine, log: log)
        let logFile = log
        windows = WindowManager(config: engine, logPath: log.url.path) { logFile.line($0) }
        quiet = env["MEETSCRIBE_NO_PROMPTS"] == "1"
        super.init()
    }

    // MARK: запуск и выход

    func applicationDidFinishLaunching(_ notification: Notification) {
        log.line("=== Meetscribe запущен (pid \(getpid()), версия \(Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "?")) ===")
        if let id = Bundle.main.bundleIdentifier,
           NSRunningApplication.runningApplications(withBundleIdentifier: id).contains(where: { $0.processIdentifier != getpid() }) {
            log.line("уже запущен другой экземпляр — выхожу")
            log.flush()
            exit(0)
        }
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        menu.autoenablesItems = false
        menu.delegate = self
        statusItem.menu = menu
        updateIcon()
        rebuildMenu()

        notifier.log = { [weak self] in self?.log.line($0) }
        notifier.onResponse = { [weak self] kind, action, session, txt, canName in
            self?.notificationChosen(kind, action, session, txt, canName)
        }
        notifier.setup(askPermission: !quiet)
        windows.onDataChanged = { [weak self] in self?.refreshSessions() }
        windows.onSettingsChanged = { [weak self] in self?.settingsChanged() ?? "" }
        windows.notifications = { [weak self] done in
            if let self { self.notifier.permission(done) } else { done(.unknown) }
        }
        windows.askNotifications = { [weak self] done in
            if let self { self.notifier.requestPermission(done) } else { done(.unknown) }
        }
        calendar.log = { [weak self] in self?.log.line($0) }
        windows.calendar = { [weak self] in self?.calendar.permission ?? .unknown }
        windows.askCalendar = { [weak self] done in
            if let self { self.calendar.requestAccess(done) } else { done(.unknown) }
        }
        if !quiet { requestPermissions() }

        supervisor.onStatus = { [weak self] in self?.engineStatus($0) }
        supervisor.onGaveUp = { [weak self] reason in
            self?.notifier.post(Notice(kind: .error, title: "Meetscribe: движок остановлен", body: reason))
            self?.refreshUI()
        }
        supervisor.onExit = { [weak self] in
            self?.status = nil
            self?.refreshUI()
        }
        supervisor.start()
        refreshSessions()

        let t = Timer(timeInterval: 1.0, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.tick() }
        }
        RunLoop.main.add(t, forMode: .common)           // .common — чтобы время записи шло и при открытом меню
        timer = t
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) {
            MainActor.assumeIsolated { [weak self] in self?.logStatusItem() }
        }

        // kill/выход из системы — тоже аккуратный выход: остановить запись, дописать файлы и журнал.
        for sig in [SIGTERM, SIGINT] {
            signal(sig, SIG_IGN)
            let source = DispatchSource.makeSignalSource(signal: sig, queue: .main)
            source.setEventHandler { MainActor.assumeIsolated { NSApp.terminate(nil) } }
            source.resume()
            signalSources.append(source)
        }

        let args = CommandLine.arguments
        if let i = args.firstIndex(of: "--show-who"), i + 1 < args.count { windows.showWho(session: args[i + 1]) }
        if let i = args.firstIndex(of: "--show-words"), i + 1 < args.count { windows.showWords(session: args[i + 1]) }
        if args.contains("--show-settings") { windows.showSettings() }
    }

    func applicationWillTerminate(_ notification: Notification) {
        log.line("выход: останавливаю движок")
        windows.downloads.cancel()                 // недокачанную модель не оставляем качаться без приложения
        supervisor.stop()
        log.line("=== Meetscribe завершён ===")
        log.flush()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    /// Просим разрешения сразу и от имени приложения: движок и рекордер работают как его дочерние
    /// процессы, и macOS спрашивает с того приложения, которое их запустило.
    private func requestPermissions() {
        if !CGPreflightScreenCaptureAccess() {
            log.line("нет разрешения «Запись экрана» — запрашиваю")
            CGRequestScreenCaptureAccess()
        }
        if calendar.permission == .notDetermined {
            log.line("доступа к календарю нет — запрашиваю (тема встречи в имени папки)")
            calendar.requestAccess()
        }
        if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
            let log = self.log
            AVCaptureDevice.requestAccess(for: .audio) { granted in
                log.line("разрешение «Микрофон»: \(granted ? "есть" : "нет")")
            }
        }
    }

    private var permissions: Permissions {
        let mic = AVCaptureDevice.authorizationStatus(for: .audio)
        return Permissions(screenRecording: SystemPermissions.screenRecording, microphone: mic != .denied && mic != .restricted)
    }

    // MARK: состояние движка

    private func engineStatus(_ s: EngineStatus) {
        let before = status?.core
        status = s
        if s.event == "started" {
            recordingsDir = s.data?["recordings"]?.string
            if let dir = recordingsDir, !quiet { calendar.start(recordings: dir) }
            let screen = s.data?["screen_capture"]?.bool
            log.line("движок сообщил о запуске: записи в \(recordingsDir ?? "?"), «Запись экрана» у движка: \(screen.map { $0 ? "есть" : "НЕТ" } ?? "неизвестно")")
        }
        if let event = s.event, event != "started" {
            log.line("событие движка: \(event)" + (s.data?["session"]?.string.map { " (\($0))" } ?? ""))
        }
        if let notice = Notice.from(s) { notifier.post(notice) }
        if s.event != nil { refreshSessions() }
        if before != s.core { refreshUI() }
        if restartPending, s.state == .idle || s.state == .error { restartEngineNow() }
    }

    private var shownStatus: EngineStatus {
        if let reason = supervisor.stoppedReason {
            return EngineStatus(state: .error, message: "движок остановлен: \(reason)")
        }
        return status ?? EngineStatus(state: .idle, message: "запуск")
    }

    private func tick() {
        guard status?.state == .recording else { return }
        statusItem.button?.toolTip = "Meetscribe: " + StatusPresenter.line(shownStatus)
        if menuOpen, let first = menu.items.first { first.title = StatusPresenter.line(shownStatus) }
    }

    private func refreshUI() {
        updateIcon()
        if menuOpen || logMenu { rebuildMenu() }
    }

    static func symbolImage(_ name: String, red: Bool) -> NSImage? {
        guard let image = NSImage(systemSymbolName: name, accessibilityDescription: "Meetscribe") else { return nil }
        if red, let colored = image.withSymbolConfiguration(NSImage.SymbolConfiguration(paletteColors: [.systemRed])) {
            colored.isTemplate = false                  // красный кружок записи, а не одноцветный шаблон
            return colored
        }
        image.isTemplate = true
        return image
    }

    /// Значок может не поместиться в строку меню (много значков, вырез экрана) — тогда его не видно,
    /// и это стоит знать из журнала.
    private func logStatusItem() {
        let frame = statusItem.button?.window?.frame
        let screen = statusItem.button?.window?.screen?.frame
        log.line("значок в строке меню: isVisible=\(statusItem.isVisible), рамка=\(frame.map { NSStringFromRect($0) } ?? "нет окна"), экран=\(screen.map { NSStringFromRect($0) } ?? "нет"), картинка=\(statusItem.button?.image != nil)")
    }

    private func updateIcon() {
        guard let button = statusItem?.button else { return }
        let shown = shownStatus
        let recording = shown.state == .recording
        if let image = Self.symbolImage(StatusPresenter.symbol(shown), red: recording) {
            button.image = image
            button.title = ""
        } else {
            button.image = nil
            button.title = recording ? "●" : "M"
        }
        button.toolTip = "Meetscribe: " + StatusPresenter.line(shown)
    }

    // MARK: меню

    func menuNeedsUpdate(_ menu: NSMenu) {
        guard menu === self.menu else { return }
        rebuildMenu()
    }

    func menuWillOpen(_ menu: NSMenu) {
        guard menu === self.menu else { return }
        menuOpen = true
        refreshSessions()
    }

    func menuDidClose(_ menu: NSMenu) {
        guard menu === self.menu else { return }
        menuOpen = false
    }

    private func rebuildMenu() {
        let model = MenuModel.build(status: supervisor.stoppedReason == nil ? status : nil,
                                    engineStopped: supervisor.stoppedReason, sessions: sessions, permissions: permissions)
        menu.removeAllItems()
        for entry in model { menu.addItem(makeItem(entry)) }
        if logMenu { log.line("меню: " + Self.titles(menu).joined(separator: " | ")) }
    }

    private static func titles(_ menu: NSMenu) -> [String] {
        menu.items.flatMap { item -> [String] in
            if item.isSeparatorItem { return ["—"] }
            let own = item.title + (item.isEnabled ? "" : " (неактивен)")
            return [own] + (item.submenu.map { titles($0).map { "› " + $0 } } ?? [])
        }
    }

    private func makeItem(_ entry: MenuEntry) -> NSMenuItem {
        if entry.isSeparator { return .separator() }
        let item = NSMenuItem(title: entry.title, action: nil, keyEquivalent: "")
        if !entry.children.isEmpty {
            let sub = NSMenu()
            sub.autoenablesItems = false
            for child in entry.children { sub.addItem(makeItem(child)) }
            item.submenu = sub
        } else if entry.action != .none {
            item.target = self
            item.action = #selector(menuItemChosen(_:))
            item.representedObject = ActionBox(entry.action)
        }
        item.isEnabled = entry.enabled
        return item
    }

    @objc private func menuItemChosen(_ sender: NSMenuItem) {
        guard let box = sender.representedObject as? ActionBox else { return }
        perform(box.action)
    }

    private func refreshSessions() {
        EngineCLI.async(engine, ["list", "--json", "--limit", String(MenuModel.recentLimit * 4)]) { [weak self] out in
            guard let self else { return }
            guard let list = out.decode([SessionInfo].self) else {
                self.log.line("не удалось получить список встреч: \(out.failure)")
                return
            }
            if list != self.sessions {
                self.sessions = list
                if self.menuOpen || self.logMenu { self.rebuildMenu() }
            }
        }
    }

    // MARK: действия

    func perform(_ action: MenuAction) {
        switch action {
        case .none:
            break
        case .recordNow:
            control(["record-now"])
        case .stopRecording:
            control(["stop"])
        case .pause(let kind):
            switch kind {
            case .hour: control(["pause", "--minutes", "60"])
            case .endOfDay: control(["pause", "--until-eod"])
            case .forever: control(["pause"])
            }
        case .resume:
            control(["resume"])
        case .who(let session):
            windows.showWho(session: session)
        case .words(let session):
            windows.showWords(session: session)
        case .summarize(let session, let force):
            // Итоги пишет движок в своей очереди: здесь только заявка (файл в папке встречи).
            log.line("заявка на итоги встречи \(session)" + (force ? " (заново)" : ""))
            EngineCLI.async(engine, ["summary", session, "--request"] + (force ? ["--force"] : [])) { [weak self] out in
                if out.code != 0 {
                    self?.log.line("заявка на итоги не принята: \(out.failure)")
                    self?.notifier.post(Notice(kind: .error, title: "Итоги встречи: заявка не принята", body: out.failure))
                }
                self?.refreshSessions()
            }
        case .trashAudio(let session):
            confirmRemoval(session, audioOnly: true)
        case .trashMeeting(let session):
            confirmRemoval(session, audioOnly: false)
        case .open(let path):
            NSWorkspace.shared.open(URL(fileURLWithPath: path))
        case .reveal(let path):
            NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
        case .openRecordings:
            if let dir = recordingsDir {
                NSWorkspace.shared.open(URL(fileURLWithPath: dir))
            } else {
                EngineCLI.async(engine, ["config", "get"]) { out in
                    if let dir = out.decode(ConfigSnapshot.self)?.string("recordings_dir"), !dir.isEmpty {
                        NSWorkspace.shared.open(URL(fileURLWithPath: dir))
                    }
                }
            }
        case .settings:
            windows.showSettings()
        case .log:
            log.flush()
            NSWorkspace.shared.open(log.url)
        case .restartEngine:
            log.line("перезапуск движка по команде из меню")
            status = nil
            supervisor.restart()
            refreshUI()
        case .grantScreenRecording:
            CGRequestScreenCaptureAccess()              // чтобы приложение появилось в списке настроек
            SystemPermissions.openSettings("Privacy_ScreenCapture")
        case .grantMicrophone:
            SystemPermissions.openSettings("Privacy_Microphone")
        case .quit:
            NSApp.terminate(nil)
        }
    }

    /// «Удалить все аудио» / «Удалить встречу»: спросить, затем движок убирает в Корзину (он же проверяет, что можно).
    private func confirmRemoval(_ session: String, audioOnly: Bool) {
        let info = sessions.first { $0.session == session }
        let prompt = RemovalPrompt.make(session: session, audioOnly: audioOnly, audioBytes: info?.audioBytes)
        let alert = NSAlert()
        alert.alertStyle = .warning
        alert.messageText = prompt.title
        alert.informativeText = prompt.body
        alert.addButton(withTitle: prompt.button).hasDestructiveAction = true
        alert.addButton(withTitle: "Отмена").keyEquivalent = "\u{1b}"
        NSApp.activate(ignoringOtherApps: true)          // у приложения без значка в Dock окна сами вперёд не выходят
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        let what = audioOnly ? "аудио встречи" : "встреча"
        log.line("в Корзину: \(what) \(session)")
        EngineCLI.async(engine, ["trash", session] + (audioOnly ? ["--audio"] : [])) { [weak self] out in
            guard let self else { return }
            if out.code == 0 {
                self.log.line("убрано в Корзину: \(what) \(session)")
            } else {
                self.log.line("не убрано в Корзину (\(what) \(session)): \(out.failure)")
                let fail = NSAlert()
                fail.messageText = audioOnly ? "Аудио не удалено" : "Встреча не удалена"
                fail.informativeText = out.failure
                NSApp.activate(ignoringOtherApps: true)
                fail.runModal()
            }
            self.refreshSessions()
        }
    }

    private func control(_ args: [String]) {
        log.line("команда движку: \(args.joined(separator: " "))")
        EngineCLI.async(engine, ["control"] + args) { [weak self] out in
            guard out.code != 0 else { return }
            self?.log.line("команда не принята: \(out.failure)")
            self?.notifier.post(Notice(kind: .error, title: "Meetscribe: команда не выполнена", body: out.failure))
        }
    }

    private func notificationChosen(_ kind: Notice.Kind, _ action: String, _ session: String?, _ txt: String?, _ canName: Bool) {
        log.line("нажато уведомление \(kind.rawValue), действие \(action)")
        switch action {
        case Notifier.discardAction:
            // Удаляем только ту запись, о которой было уведомление, и только пока она ещё идёт.
            guard let session, status?.state == .recording, status?.session == session else {
                notifier.post(Notice(kind: .recordingDeleted, title: "Запись не удалена",
                                     body: "Эта встреча уже закончилась. Запись лежит в папке записей — удалите её вручную, если она не нужна."))
                return
            }
            control(["discard", "--session", session])
        case Notifier.whoAction:
            if let session { windows.showWho(session: session) }
        case Notifier.txtAction, Notifier.summaryAction:
            if let txt { NSWorkspace.shared.open(URL(fileURLWithPath: txt)) }
        case Notifier.logAction:
            perform(.log)
        case UNNotificationDefaultActionIdentifier:          // нажали на само уведомление
            switch kind {
            case .transcriptReady:
                if canName, let session {
                    windows.showWho(session: session)
                } else if let txt {
                    NSWorkspace.shared.open(URL(fileURLWithPath: txt))
                }
            case .summaryReady:
                if let txt { NSWorkspace.shared.open(URL(fileURLWithPath: txt)) }
            case .error:
                perform(.log)
            case .micSilent, .systemSilent:
                windows.showSettings()
            default:
                break
            }
        default:
            break
        }
    }

    /// Движок читает config.toml при старте, поэтому после смены настроек его надо перезапустить —
    /// но не посреди записи или обработки.
    private func settingsChanged() -> String {
        if status?.state == .recording || status?.state == .processing {
            restartPending = true
            return "Вступит в силу, когда закончится " + (status?.state == .recording ? "запись." : "обработка.")
        }
        restartEngineNow()
        return "Движок перезапущен."
    }

    private func restartEngineNow() {
        restartPending = false
        log.line("перезапуск движка: изменились настройки")
        status = nil
        supervisor.restart()
        refreshUI()
    }
}
