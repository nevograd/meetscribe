import AppKit
import MeetscribeCore

// Проверки без экрана и без нажатий: тот же код, что стоит за кнопками окна настроек, на настоящем движке.

/// `--selftest-download <модель> [секунд]`: скачивание тем же кодом, что и в окне настроек, без самого окна.
/// Печатает прогресс; если задано число секунд — через столько отменяет (проверка «Отмены»).
@MainActor func selftestDownload(_ id: String, cancelAfter: TimeInterval?) -> Int32 {
    let engine = EngineConfig.resolve(env: ProcessInfo.processInfo.environment, info: Bundle.main.infoDictionary ?? [:],
                                      home: FileManager.default.homeDirectoryForCurrentUser.path)
    // Модель распознавания или модель, которая пишет итоги (она приходит в разделе summary того же ответа).
    func find(_ list: ModelList) -> AsrModel? {
        list.models.first { $0.id == id } ?? list.summary?.backends.compactMap(\.model).first { $0.id == id }
    }
    guard let list = EngineCLI.run(engine, ["models", "list", "--json"]).decode(ModelList.self), let model = find(list) else {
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
    if let after = EngineCLI.run(engine, ["models", "list", "--json"]).decode(ModelList.self).flatMap(find) {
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
    let m = SettingsModel(config: engine, logPath: "", downloads: downloads, notifications: { $0(.unavailable) }, onChanged: { "движок перезапущен" })
    m.load()
    guard wait("загрузка настроек", { m.snapshot != nil && m.models.count == 3 && !m.voicesPath.isEmpty }) else { return 1 }
    let terms0 = m.glossary, people0 = m.people.map(\.name), backend0 = m.snapshot?.string("asr.backend") ?? ""
    print("загружено: моделей \(m.models.count), терминов \(terms0.count), людей \(people0.count), модель \(backend0)")

    print("поля ввода без Enter:")
    func savedName() -> String { EngineCLI.run(engine, ["config", "get"]).decode(ConfigSnapshot.self)?.string("speakers.self_name") ?? "?" }
    let name0 = m.selfName
    m.selfName = name0 + " Проверка"
    check(m.selfNamePending && !m.recordingsPending, "имя вписано без Enter — помечено несохранённым")
    let autoProcess0 = m.autoProcess
    m.set("watch.auto_process", autoProcess0 ? "false" : "true")          // рядом переключили выключатель
    _ = wait("выключатель рядом", { m.snapshot?.bool("watch.auto_process") == !autoProcess0 })
    check(m.selfName == name0 + " Проверка" && m.selfNamePending && savedName() == name0,
          "переключение рядом не затёрло вписанное имя, в файле — прежнее")
    check(m.note?.hasPrefix("Сохранено в config.toml.") == true, "выключатель — в config.toml: «\(m.note ?? "")»")
    m.set("watch.auto_process", autoProcess0 ? "true" : "false")
    _ = wait("возврат выключателя", { m.snapshot?.bool("watch.auto_process") == autoProcess0 })
    m.commitPending()                                                    // так делает закрытие окна
    _ = wait("сохранение при закрытии", { savedName() == name0 + " Проверка" && !m.selfNamePending })
    check(savedName() == name0 + " Проверка" && m.note?.hasPrefix("Сохранено в config.local.toml.") == true,
          "при закрытии окна имя сохранено в личный файл")
    m.selfName = name0
    m.saveSelfName()
    _ = wait("возврат имени", { savedName() == name0 && !m.selfNamePending })
    check(savedName() == name0, "имя возвращено")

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

    print("итоги встречи:")
    func summaryNow() -> SummaryInfo? { EngineCLI.run(engine, ["models", "list", "--json"]).decode(ModelList.self)?.summary }
    if let s0 = m.summary {
        check(s0.backends.map(\.id) == ["claude", "openai", "deepseek", "local"] && s0.backends.filter(\.selected).count == 1,
              "способов \(s0.backends.count), выбран \(s0.backend), включены: \(s0.enabled)")
        m.setSummaryEnabled(!s0.enabled)
        _ = wait("выключатель итогов", { summaryNow()?.enabled == !s0.enabled && m.summaryNote != nil })
        check(m.summary?.enabled == !s0.enabled && m.summaryError == nil, "«писать итоги после каждой встречи» переключён на \(!s0.enabled)")
        m.setSummaryEnabled(s0.enabled)
        _ = wait("возврат выключателя итогов", { summaryNow()?.enabled == s0.enabled && m.summary?.enabled == s0.enabled })
        check(summaryNow()?.enabled == s0.enabled, "возвращён на \(s0.enabled)")
        if let other = s0.backends.first(where: { !$0.selected && $0.ready }) {
            m.chooseSummary(other)
            _ = wait("выбор способа", { summaryNow()?.backend == other.id && m.summary?.backend == other.id })
            check(m.summary?.backends.first { $0.selected }?.id == other.id && m.summaryNote?.contains(other.title) == true,
                  "выбран способ \(other.id)")
            if let back = m.summary?.backends.first(where: { $0.id == s0.backend }), back.ready {
                m.chooseSummary(back)
            } else {
                // прежний способ не готов (модель не скачана): кнопка начала бы скачивание — возвращаем командой
                _ = EngineCLI.run(engine, ["config", "set", "summary.backend", s0.backend])
                m.loadModels()
            }
            _ = wait("возврат способа", { summaryNow()?.backend == s0.backend && m.summary?.backend == s0.backend })
            check(summaryNow()?.backend == s0.backend && downloads.activeID == nil, "возвращён способ \(s0.backend)")
        } else {
            print("  пропуск: второй способ не готов (нет программы или не скачана модель)")
        }
        let ghost = SummaryBackend(id: "claude", title: "Нет программы", detail: "программа не найдена")
        m.chooseSummary(ghost)
        check(m.summaryError?.contains("программа не найдена") == true && summaryNow()?.backend == s0.backend,
              "неготовый способ не выбирается")

        // Подключение службы: ключ, модель, адрес, проверка. Только на подставной службе и подставной связке
        // ключей (tests/fake_service.py, tests/fake_security.py) — настоящих ключей и служб самопроверка не трогает.
        let env = ProcessInfo.processInfo.environment
        func service() -> SummaryBackend? { summaryNow()?.backends.first { $0.id == "openai" } }
        if let url = env["MEETSCRIBE_SELFTEST_SERVICE"], env["MEETSCRIBE_SECURITY"] != nil, let svc = service() {
            check(svc.isService && !svc.ready && svc.buttonTitle == "Подключить…" && svc.connection?.hasKey == false,
                  "служба без ключа не готова, кнопка — «Подключить…»")
            m.chooseSummary(svc)
            check(m.summaryOpen == svc.id && m.summaryError?.contains("нет ключа") == true && summaryNow()?.backend == s0.backend
                  && m.summaryModelText == svc.connection?.model && m.summaryURLText == svc.connection?.baseURL,
                  "нажатие раскрывает подключение с текущими моделью и адресом, способ не выбран")
            m.summaryURLText = "http://example.com/v1"
            m.saveConnection(svc, "base_url")
            _ = wait("отказ адреса", { m.summaryError != nil })
            check(m.summaryError?.contains("http://") == true && service()?.connection?.baseURL == svc.connection?.baseURL,
                  "адрес без шифрования отклонён, прежний остался")
            m.summaryURLText = url + "/"
            m.saveConnection(svc, "base_url")
            _ = wait("запись адреса", { service()?.connection?.baseURL == url && m.summaryNote != nil })
            m.summaryModelText = " pelican-2 "
            m.saveConnection(service() ?? svc, "model")
            _ = wait("запись модели", { service()?.connection?.model == "pelican-2" && m.summary?.backends.first { $0.id == "openai" }?.connection?.model == "pelican-2" })
            check(service()?.connection?.baseURL == url && service()?.connection?.model == "pelican-2" && m.summaryError == nil,
                  "адрес и модель службы записаны")
            m.summaryKey = "ключ с пробелом"
            m.saveSummaryKey(svc)
            _ = wait("отказ ключа", { !m.summaryBusy && m.summaryError != nil })
            check(m.summaryError?.contains("не похож на ключ") == true && m.summaryError?.contains("пробелом") == false
                  && service()?.ready == false, "негодный ключ отклонён, в сообщении его нет")
            let key = env["MEETSCRIBE_SELFTEST_KEY"] ?? "sk-selftest-0123456789"
            m.summaryKey = key
            m.saveSummaryKey(svc)
            _ = wait("запись ключа", { !m.summaryBusy && service()?.ready == true && m.summary?.backends.first { $0.id == "openai" }?.ready == true })
            let ready = service()
            check(ready?.ready == true && ready?.connection?.keySource == "keychain" && ready?.canForgetKey == true
                  && m.summaryKey.isEmpty && ready?.buttonTitle == "Выбрать", "ключ сохранён в связке, поле очищено, способ готов")
            if let ready {
                m.checkSummary(ready)
                _ = wait("проверка подключения", timeout: 90, { m.summaryChecking == nil && m.summaryChecks["openai"] != nil })
                check(m.summaryChecks["openai"]?.ok == true && m.summaryChecks["openai"]?.text(title: ready.title).contains(key) == false,
                      "проверка подключения: " + (m.summaryChecks["openai"]?.text(title: ready.title) ?? "нет ответа"))
                m.chooseSummary(ready)
                _ = wait("выбор службы", { summaryNow()?.backend == "openai" && m.summary?.backend == "openai" })
                check(summaryNow()?.backend == "openai", "служба выбрана способом")
                _ = EngineCLI.run(engine, ["config", "set", "summary.backend", s0.backend])
                m.forgetSummaryKey(ready)
                _ = wait("удаление ключа", { !m.summaryBusy && service()?.ready == false && m.summary?.backend == s0.backend })
                check(service()?.connection?.hasKey == false && summaryNow()?.backend == s0.backend, "ключ убран, способ возвращён на \(s0.backend)")
                m.checkSummary(service() ?? ready)
                _ = wait("проверка без ключа", timeout: 90, { m.summaryChecking == nil && m.summaryChecks["openai"] != nil })
                check(m.summaryChecks["openai"]?.ok == false && m.summaryChecks["openai"]?.message.contains("нет ключа") == true,
                      "без ключа проверка отвечает «нет ключа»")
            }
        } else {
            print("  пропуск подключения служб: нужны MEETSCRIBE_SELFTEST_SERVICE (подставная служба) и MEETSCRIBE_SECURITY (подставная связка)")
        }

        // Удаление локальной модели — только в черновом кэше моделей, настоящие 6 ГБ самопроверка не удаляет.
        let cache = URL(fileURLWithPath: env["HF_HUB_CACHE"] ?? "/").resolvingSymlinksInPath().path
        if env["HF_HUB_CACHE"] != nil, ["/tmp/", "/private/tmp/", "/var/folders/", "/private/var/folders/"].contains(where: { cache.hasPrefix($0) }) {
            m.loadModels()
            _ = wait("список моделей", { m.summary != nil })
            if let onDisk = m.summaryModelOnDisk {
                m.removeSummaryModel()
                _ = wait("удаление модели", { !m.summaryBusy && summaryNow()?.backends.last?.model?.downloaded == false && m.summaryModelOnDisk == nil })
                check(m.summaryNote?.contains("освободилось") == true && m.summaryError == nil && m.summaryModelOnDisk == nil,
                      "модель \(onDisk.id) удалена из чернового кэша: \(m.summaryNote ?? "")")
                m.removeSummaryModel()
                check(!m.summaryBusy, "повторное удаление ничего не запускает")
            } else {
                print("  пропуск удаления: в черновом кэше нет модели для итогов")
            }
        } else {
            print("  пропуск удаления модели: HF_HUB_CACHE должен указывать на черновой кэш во временной папке")
        }
    } else {
        check(false, "движок не отдал настройки итогов")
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
