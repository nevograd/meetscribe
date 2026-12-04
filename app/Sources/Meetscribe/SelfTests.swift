import AppKit
import MeetscribeCore

// Проверки без экрана и без нажатий: тот же код, что стоит за кнопками окна настроек, на настоящем движке.

/// `--selftest-download <модель> [секунд]`: скачивание тем же кодом, что и в окне настроек, без самого окна.
/// Печатает прогресс; если задано число секунд — через столько отменяет (проверка «Отмены»).
@MainActor func selftestDownload(_ id: String, cancelAfter: TimeInterval?) -> Int32 {
    let engine = EngineConfig.resolve(env: ProcessInfo.processInfo.environment, info: Bundle.main.infoDictionary ?? [:],
                                      home: FileManager.default.homeDirectoryForCurrentUser.path)
    guard let list = EngineCLI.run(engine, ["models", "list", "--json"]).decode(ModelList.self),
          let model = list.models.first(where: { $0.id == id }) else {
        print("нет модели \(id)")
        return 2
    }
    print("до: \(model.title) — \(model.sizeText), выбрана: \(list.selected)")
    let downloads = ModelDownloads(config: engine) { print("[журнал] \($0)") }
    var finished = false
    downloads.onFinished = { finished = true }
    downloads.start(model, select: false)
    let started = Date()
    var last = ""
    var cancelSent = false
    while !finished && Date().timeIntervalSince(started) < 3600 {
        RunLoop.main.run(until: Date().addingTimeInterval(0.25))
        if let text = downloads.progress?.text, text != last {
            last = text
            print(String(format: "%5.1f с  ", Date().timeIntervalSince(started)) + text)
        }
        if let cancelAfter, !cancelSent, Date().timeIntervalSince(started) >= cancelAfter {
            cancelSent = true
            print("--- отмена ---")
            downloads.cancel()
        }
        if downloads.activeID == nil && downloads.error != nil { break }
    }
    print("итог: \(downloads.note ?? downloads.error ?? "нет сообщения")")
    if let after = EngineCLI.run(engine, ["models", "list", "--json"]).decode(ModelList.self)?.models.first(where: { $0.id == id }) {
        print("после: \(after.sizeText)")
    }
    return downloads.error == nil ? 0 : 1
}

/// Крутит главный цикл, пока условие не выполнится (ответы движка приходят на главный поток).
@MainActor private func wait(_ what: String, timeout: TimeInterval = 30, _ condition: () -> Bool) -> Bool {
    let deadline = Date().addingTimeInterval(timeout)
    while !condition() && Date() < deadline { RunLoop.main.run(until: Date().addingTimeInterval(0.05)) }
    if !condition() { print("  НЕ ДОЖДАЛСЯ: \(what)") }
    return condition()
}

/// `--selftest-settings`: вызывает методы, которые стоят за кнопками разделов «Модель распознавания»,
/// «Термины» и «Люди», и сверяет результат с тем, что отвечает движок. МЕНЯЕТ конфиг и базу голосов,
/// поэтому работает только на черновом конфиге во временной папке.
@MainActor func selftestSettings() -> Int32 {
    let engine = EngineConfig.resolve(env: ProcessInfo.processInfo.environment, info: Bundle.main.infoDictionary ?? [:],
                                      home: FileManager.default.homeDirectoryForCurrentUser.path)
    let path = URL(fileURLWithPath: engine.configPath).resolvingSymlinksInPath().path
    // resolvingSymlinksInPath у /private/tmp отрезает «/private» — принимаем оба написания.
    guard ["/tmp/", "/private/tmp/", "/var/folders/", "/private/var/folders/"].contains(where: { path.hasPrefix($0) }) else {
        print("отказ: --selftest-settings меняет настройки и базу голосов; конфиг должен лежать во временной папке, а это \(path)")
        return 2
    }
    var failed = 0
    func check(_ ok: Bool, _ what: String) {
        print((ok ? "  ok   " : "  СБОЙ ") + what)
        if !ok { failed += 1 }
    }
    let downloads = ModelDownloads(config: engine) { print("[журнал] \($0)") }
    let m = SettingsModel(config: engine, logPath: "", downloads: downloads, notifications: { $0("") }, onChanged: { "движок перезапущен" })
    m.load()
    guard wait("загрузка настроек", { m.snapshot != nil && m.models.count == 3 && !m.voicesPath.isEmpty }) else { return 1 }
    let terms0 = m.glossary, people0 = m.people.map(\.name), backend0 = m.snapshot?.string("asr.backend") ?? ""
    print("загружено: моделей \(m.models.count), терминов \(terms0.count), людей \(people0.count), модель \(backend0)")

    print("приложения для встреч:")
    func appEnabled(_ key: String) -> Bool? {
        EngineCLI.run(engine, ["config", "get"]).decode(ConfigSnapshot.self)?.apps.first { $0.key == key }?.enabled
    }
    if let app = m.apps.first(where: { $0.configured }) {
        let was = app.enabled
        m.setApp(app.key, enabled: !was)
        _ = wait("выключатель приложения", { appEnabled(app.key) == !was && m.note != nil })
        check(m.apps.first { $0.key == app.key }?.enabled == !was && m.error == nil, "«записывать встречи в \(app.key)» переключён на \(!was)")
        m.setApp(app.key, enabled: was)
        _ = wait("возврат выключателя", { appEnabled(app.key) == was })
        check(appEnabled(app.key) == was && m.apps.count == (m.snapshot?.apps.count ?? -1), "возвращён на \(was), приложений в списке \(m.apps.count)")
    } else {
        print("  пропуск: в настройках нет приложения с заданными именем и bundle ID")
    }

    print("термины:")
    m.newTerm = "  Papaya   Tree "
    m.addTerm()
    _ = wait("добавление термина", { !m.glossaryBusy && m.glossary.count == terms0.count + 1 })
    check(m.glossary.last == "Papaya Tree" && m.newTerm.isEmpty && m.glossaryError == nil, "добавлен «Papaya Tree», поле очищено")
    check(EngineCLI.run(engine, ["config", "get"]).decode(ConfigSnapshot.self)?.strings("asr.glossary") == m.glossary, "config get отдаёт тот же список")
    m.newTerm = "papaya tree"
    m.addTerm()
    check(m.glossaryError == "«papaya tree» уже есть в списке." && m.glossary.count == terms0.count + 1, "повтор не добавлен: \(m.glossaryError ?? "")")
    m.newTerm = String(repeating: "ы", count: 41)
    m.addTerm()
    check(m.glossaryError?.contains("Слишком длинно") == true, "слишком длинный отклонён")
    m.removeTerm("Papaya Tree")
    _ = wait("удаление термина", { !m.glossaryBusy && m.glossary == terms0 })
    check(m.glossary == terms0 && m.glossaryNote != nil, "убран, список как был: \(m.glossary.count)")

    print("замены после распознавания:")
    let rules0 = m.replacements
    let config = { EngineCLI.run(engine, ["config", "get"]).decode(ConfigSnapshot.self) }
    m.newVariants = "  Папайя-три,  папайятри "
    m.newTarget = " Papaya  Tree"
    m.addReplacement()
    _ = wait("добавление замены", { !m.replacementsBusy && m.replacements.count == rules0.count + 1 })
    check(m.replacements.last == Replacement(to: "Papaya Tree", from: ["Папайя-три", "папайятри"])
          && m.newVariants.isEmpty && m.newTarget.isEmpty && m.replacementsError == nil, "добавлена замена на «Papaya Tree», поля очищены")
    check(Replacements.parse(config()?.values["asr.replacements"]) == m.replacements, "config get отдаёт тот же словарь")
    m.newVariants = "папайя тры"
    m.newTarget = "Papaya Tree"
    m.addReplacement()
    _ = wait("второй вариант", { !m.replacementsBusy && m.replacements.last?.from.count == 3 })
    check(m.replacements.count == rules0.count + 1 && m.replacements.last?.from.last == "папайя тры", "вариант добавлен к той же замене")
    m.newVariants = "папайя три"
    m.newTarget = "Папайя"
    m.addReplacement()
    check(m.replacementsError == "«папайя три» уже заменяется на «Papaya Tree»." && m.replacements.count == rules0.count + 1,
          "вариант, занятый другой заменой, отклонён сразу")
    m.newVariants = "си++"
    m.newTarget = "C++"
    m.addReplacement()
    _ = wait("отказ движка", { !m.replacementsBusy && m.replacementsError?.contains("буквы, цифры") == true })
    check(m.replacementsError?.contains("буквы, цифры") == true && Replacements.parse(config()?.values["asr.replacements"]) == m.replacements
          && m.replacements.count == rules0.count + 1, "негодный вариант отклонил движок, словарь не изменился")
    m.removeReplacement("Papaya Tree")
    _ = wait("удаление замены", { !m.replacementsBusy && m.replacements == rules0 })
    check(m.replacements == rules0 && Replacements.parse(config()?.values["asr.replacements"]) == rules0 && m.replacementsNote != nil,
          "замена убрана, словарь как был: \(rules0.count)")

    print("модель распознавания:")
    if let other = m.models.first(where: { !$0.selected && $0.downloaded && $0.blocker == nil }) {
        m.choose(other)
        _ = wait("выбор модели", { m.models.first(where: { $0.id == other.id })?.selected == true })
        check(m.snapshot?.string("asr.backend") == other.id && m.modelNote?.contains(other.title) == true, "выбрана \(other.id): \(m.modelNote ?? "")")
        check(m.models.filter(\.selected).count == 1, "выбрана ровно одна")
        if let back = m.models.first(where: { $0.id == backend0 }) {
            m.choose(back)
            _ = wait("возврат модели", { m.models.first(where: { $0.id == backend0 })?.selected == true })
            check(m.snapshot?.string("asr.backend") == backend0, "возвращена \(backend0)")
        }
    } else {
        print("  пропуск: нет второй скачанной модели")
    }
    var ghost = m.models[0]
    ghost.installed = false
    ghost.selected = false
    m.choose(ghost)
    check(m.modelsError?.contains("не установлен пакет") == true, "модель без пакета Python не выбирается")

    print("люди:")
    guard people0.count >= 3 else {
        print("  пропуск: в черновой базе меньше трёх человек")
        return failed == 0 ? 0 : 1
    }
    let (a, b, c) = (m.people[0], m.people[1], m.people[2])
    m.startRename(c)
    check(m.renaming == c.name && m.renameText == c.name, "правка имени открыта")
    m.commitRename(from: c.name, to: "  Новое Имя ")
    _ = wait("переименование", { !m.peopleBusy && m.people.contains { $0.name == "Новое Имя" } })
    check(m.renaming == nil && !m.people.contains { $0.name == c.name } && m.people.count == 3,
          "переименован: \(m.peopleNote ?? "") \(m.peopleError.map { "ОШИБКА: " + $0 } ?? "")")
    m.commitRename(from: "Новое Имя", to: b.name)
    _ = wait("вопрос об объединении", { m.confirmMerge })
    check(m.confirmMerge && m.mergeFrom == "Новое Имя" && m.mergeTo == b.name && m.people.count == 3, "имя занято: без согласия ничего не объединено")
    m.confirmMerge = false
    m.commitRename(from: m.mergeFrom, to: m.mergeTo, merge: true)
    _ = wait("объединение", { !m.peopleBusy && m.people.count == 2 })
    check(m.people.first { $0.name == b.name }?.samples == b.samples + c.samples, "объединены, образцов \(b.samples + c.samples): \(m.peopleNote ?? "")")
    check(FileManager.default.fileExists(atPath: m.voicesPath + ".bak"), "прежняя база сохранена в .bak")
    m.askRemove(a)
    check(m.confirmRemove && m.removeTarget?.name == a.name && m.people.count == 2, "удаление ждёт подтверждения")
    m.removeConfirmed()
    _ = wait("удаление", { !m.peopleBusy && m.people.count == 1 })
    check(m.people.map(\.name) == [b.name] && m.peopleError == nil, "удалён: \(m.peopleNote ?? "")")
    print(failed == 0 ? "итог: всё сошлось" : "итог: сбоев \(failed)")
    return failed == 0 ? 0 : 1
}
