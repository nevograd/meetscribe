import AppKit
import MeetscribeCore

// Meetscribe.app — оболочка в строке меню. Запись и распознавание делает движок на Python
// (`meetscribe watch --status-json`), оболочка его запускает, показывает состояние и уведомления.

/// Проверка без экрана: `Meetscribe --selftest` печатает, что видит оболочка, и выходит.
@MainActor
func selftest() -> Int32 {
    let engine = EngineConfig.resolve(env: ProcessInfo.processInfo.environment, info: Bundle.main.infoDictionary ?? [:],
                                      home: FileManager.default.homeDirectoryForCurrentUser.path)
    print("bundle id: \(Bundle.main.bundleIdentifier ?? "нет (запуск вне .app)")")
    print("python:    \(engine.python)  [\(FileManager.default.isExecutableFile(atPath: engine.python) ? "есть" : "НЕТ")]")
    print("config:    \(engine.configPath)  [\(FileManager.default.isReadableFile(atPath: engine.configPath) ? "читается" : "НЕ ЧИТАЕТСЯ")]")
    var ok = true
    for status in [EngineStatus(state: .idle), EngineStatus(state: .idle, pausedUntil: "forever"),
                   EngineStatus(state: .recording), EngineStatus(state: .processing), EngineStatus(state: .error)] {
        let name = StatusPresenter.symbol(status)
        let found = AppController.symbolImage(name, red: status.state == .recording) != nil
        ok = ok && found
        print("значок \(status.state.rawValue)\(status.pausedUntil == nil ? "" : " (пауза)"): \(name)  [\(found ? "есть" : "НЕТ в этой macOS")]")
    }
    let list = EngineCLI.run(engine, ["list", "--json", "--limit", "20"])
    guard let sessions = list.decode([SessionInfo].self) else {
        print("meetscribe list --json: ОШИБКА (код \(list.code)): \(list.failure)")
        return 1
    }
    print("meetscribe list --json: встреч \(sessions.count)")
    let config = EngineCLI.run(engine, ["config", "get"])
    guard let snapshot = config.decode(ConfigSnapshot.self) else {
        print("meetscribe config get: ОШИБКА (код \(config.code)): \(config.failure)")
        return 1
    }
    print("meetscribe config get: папка записей \(snapshot.string("recordings_dir")), приложений для встреч: \(snapshot.apps.count), включено: \(snapshot.apps.filter { $0.enabled && $0.configured }.count)")
    // Настройки: модели распознавания, термины, люди — на настоящем выводе движка.
    let models = EngineCLI.run(engine, ["models", "list", "--json"])
    guard let modelList = models.decode(ModelList.self) else {
        print("meetscribe models list --json: ОШИБКА (код \(models.code)): \(models.failure)")
        return 1
    }
    print("meetscribe models list --json: выбрана \(modelList.selected)")
    for m in modelList.models {
        print("  \(m.selected ? "●" : "○") \(m.title) — \(m.sizeText) — \(m.isVerified ? "проверена" : "не проверена") — \(m.checkText())"
              + (m.blocker.map { " — \($0)" } ?? ""))
    }
    if let s = modelList.summary {
        print("итоги встречи: \(s.enabled ? "пишутся после каждой встречи" : "выключены"), способ \(s.backend)" + (s.warning.map { " — \($0)" } ?? ""))
        for b in s.backends {
            print("  \(b.selected ? "●" : "○") \(b.title) — \(b.ready ? "готов" : "не готов") — \(b.statusText)")
        }
    } else {
        print("итоги встречи: движок не отдал настройки")
    }
    let voices = EngineCLI.run(engine, ["voices", "list", "--json"])
    guard let people = voices.decode(PeopleList.self) else {
        print("meetscribe voices list --json: ОШИБКА (код \(voices.code)): \(voices.failure)")
        return 1
    }
    print("meetscribe voices list --json: людей \(people.people.count) (имена не печатаю), образцов \(people.people.map(\.samples).reduce(0, +))")
    let rules = Replacements.parse(snapshot.values["asr.replacements"])
    print("замены после распознавания: \(rules.count), вариантов \(rules.map(\.from.count).reduce(0, +))")
    print("термины: \(snapshot.strings("asr.glossary").count) из \(snapshot.limit("glossary_max_terms", default: 0)); менять можно: \(snapshot.editable.joined(separator: ", "))")
    print("--- меню (движок ждёт встречу) ---")
    let menu = MenuModel.build(status: EngineStatus(state: .idle, autoRecord: snapshot.bool("watch.auto_record")),
                               engineStopped: nil, sessions: sessions,
                               permissions: Permissions(screenRecording: SystemPermissions.screenRecording, microphone: true))
    for line in menu.flatMap({ $0.dump() }) { print(line) }
    return ok ? 0 : 1
}

MainActor.assumeIsolated {
    if CommandLine.arguments.contains("--selftest") {
        exit(selftest())
    }
    if let i = CommandLine.arguments.firstIndex(of: "--selftest-download"), i + 1 < CommandLine.arguments.count {
        let secs = i + 2 < CommandLine.arguments.count ? TimeInterval(CommandLine.arguments[i + 2]) : nil
        exit(selftestDownload(CommandLine.arguments[i + 1], cancelAfter: secs))
    }
    if CommandLine.arguments.contains("--selftest-settings") {
        exit(selftestSettings())
    }
    let app = NSApplication.shared
    let controller = AppController()
    app.delegate = controller
    app.setActivationPolicy(.accessory)            // без значка в Dock (в Info.plist ещё и LSUIElement)
    app.run()
}
