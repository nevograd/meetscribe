import AVFoundation
import AppKit
import MeetscribeCore
import ServiceManagement
import SwiftUI

/// Настройки: читаются и пишутся через `meetscribe config get|set` (движок сам правит config.toml,
/// сохраняя комментарии). Bundle ID приложения встреч и правило окна здесь только показываются.
@MainActor
final class SettingsModel: ObservableObject {
    private let config: EngineConfig
    let logPath: String
    private let notifications: (@escaping @MainActor (NotificationPermission) -> Void) -> Void
    /// «Разрешить…» у уведомлений: задаёт окно, которое создало модель (в самопроверке его нет).
    var askNotificationsHandler: ((@escaping @MainActor (NotificationPermission) -> Void) -> Void)?
    /// Доступ к календарю (тема встречи в имени папки): узнать и попросить — через CalendarFeed приложения.
    var calendarHandler: (() -> CalendarPermission)? { didSet { calendar = calendarHandler?() ?? .unknown } }
    var askCalendarHandler: ((@escaping @MainActor (CalendarPermission) -> Void) -> Void)?
    /// Настройка изменена: движок должен перечитать конфиг. Возвращает текст о том, когда это случится.
    private let onChanged: () -> String

    @Published var snapshot: ConfigSnapshot?
    @Published var error: String?
    @Published var note: String?
    @Published var recordings = ""
    @Published var selfName = ""
    @Published var autoRecord = true
    /// Приложения для встреч и их выключатели «записывать встречи в…».
    @Published var apps: [MeetingApp] = []
    @Published var autoProcess = true
    @Published var deleteRaw = false
    @Published var launchAtLogin = false
    @Published var loginNote: String?
    @Published var screenOK = false
    @Published var micText = ""
    @Published var notify: NotificationPermission = .unknown
    @Published var calendar: CalendarPermission = .unknown
    /// Открытая вкладка. MEETSCRIBE_SETTINGS_TAB — только для проверки: какую вкладку показать на снимке.
    @Published var tab: SettingsTab = SettingsTab.named(ProcessInfo.processInfo.environment["MEETSCRIBE_SETTINGS_TAB"]) ?? .record
    /// Показан ли вопрос «точно удалять сырые дорожки?». Держим в модели, а не в @State: с одними
    /// Command Line Tools макрос @State не собирается (нет плагина SwiftUIMacros).
    @Published var confirmDeleteRaw = false

    // Модель распознавания
    let downloads: ModelDownloads
    @Published var models: [AsrModel] = []
    @Published var modelsError: String?
    @Published var modelNote: String?
    // Итоги встречи: включены ли и кто их пишет (приходит вместе со списком моделей)
    @Published var summary: SummaryInfo?
    @Published var summaryError: String?
    @Published var summaryNote: String?
    /// У какого способа раскрыт блок «Подключение», и его поля. Ключ живёт только в поле: в настройки он не
    /// пишется, движок кладёт его в связку ключей macOS.
    @Published var summaryOpen: String?
    @Published var summaryKey = ""
    @Published var summaryModelText = ""
    @Published var summaryURLText = ""
    @Published var summaryBusy = false
    /// Идёт проверка подключения этого способа; её последний ответ по каждому способу.
    @Published var summaryChecking: String?
    @Published var summaryChecks: [String: SummaryCheck] = [:]
    @Published var confirmRemoveSummaryModel = false
    private var summaryRefill = false
    private var summaryOpenedForShot = false
    // Глоссарий и правка терминов
    @Published var glossaryInfo: GlossaryInfo?
    @Published var glossaryPath = ""
    @Published var glossaryEnabled = true
    @Published var llmEnabled = false
    @Published var llmChoice: LlmFixChoice = .summaryModel
    @Published var llmModelText = ""
    @Published var llmURLText = ""
    @Published var llmInfo = LlmFixInfo()
    @Published var termsError: String?
    @Published var termsNote: String?
    @Published var termsBusy = false
    // Качество: громкость перед распознаванием, строгие правила глоссария, итоги с проверкой цитат
    @Published var normalizeSound = false
    @Published var biasTerms = false
    @Published var glossaryStrict = false
    @Published var summaryChecked = false
    @Published var summaryContinuity = false
    @Published var weakVoicePercent = 70
    @Published var fallbackModelText = ""
    /// Выбрана «другая модель», а её имя ещё не вписано: в настройках такого состояния нет, держим его здесь.
    private var llmOtherPending = false
    @Published var rawKeepDays = 0
    // Люди (база голосов)
    @Published var people: [Person] = []
    @Published var voicesPath = ""
    @Published var peopleError: String?
    @Published var peopleNote: String?
    @Published var peopleBusy = false
    @Published var renaming: String?
    @Published var renameText = ""
    @Published var confirmRemove = false
    @Published var removeTarget: Person?
    @Published var confirmMerge = false
    @Published var mergeFrom = ""
    @Published var mergeTo = ""

    /// Модель и термины читает процесс обработки, а он запускается на каждую встречу заново —
    /// поэтому движок из-за них не перезапускаем.
    static let nextRunNote = "Действует со следующей обработки; встреча, которая обрабатывается сейчас, доделается по-старому."

    init(config: EngineConfig, logPath: String, downloads: ModelDownloads,
         notifications: @escaping (@escaping @MainActor (NotificationPermission) -> Void) -> Void, onChanged: @escaping () -> String) {
        self.config = config
        self.logPath = logPath
        self.downloads = downloads
        self.notifications = notifications
        self.onChanged = onChanged
        downloads.onFinished = { [weak self] in self?.load() }
    }

    var configPath: String { config.configPath }
    var pythonPath: String { config.python }

    func load() {
        EngineCLI.async(config, ["config", "get"]) { [weak self] out in self?.apply(out, changed: false) }
        loadModels()
        loadPeople()
        refreshSystem()
    }

    func set(_ key: String, _ value: String) {
        EngineCLI.async(config, ["config", "set", key, value]) { [weak self] out in self?.apply(out, changed: true, key: key) }
    }

    // MARK: поля ввода: сохраняются по Enter, кнопкой «Сохранить» и при закрытии окна

    static let selfNameKey = "speakers.self_name"
    static let recordingsKey = "paths.recordings"

    /// Текст в поле отличается от того, что в настройках.
    var selfNamePending: Bool { snapshot.map { selfName != $0.string(Self.selfNameKey) } ?? false }
    var recordingsPending: Bool { snapshot.map { recordings != $0.string(Self.recordingsKey) } ?? false }

    func saveSelfName() { if selfNamePending { set(Self.selfNameKey, selfName) } }
    func saveRecordings() { if recordingsPending { set(Self.recordingsKey, recordings) } }

    /// Окно закрывают, а в поле осталось несохранённое: сохраняем. Модель живёт, пока движок не ответит, —
    /// иначе не перезапустился бы движок; отказ показываем отдельным окном (настроек уже нет на экране).
    func commitPending() {
        saveGlossaryPath()
        let pending = [(Self.selfNameKey, selfName, selfNamePending, "Имя в стенограмме"),
                       (Self.recordingsKey, recordings, recordingsPending, "Папка записей")].filter { $0.2 }
        for (key, value, _, what) in pending {
            EngineCLI.async(config, ["config", "set", key, value]) { out in
                self.apply(out, changed: true, key: key)
                guard out.code != 0 else { return }
                let alert = NSAlert()
                alert.messageText = "\(what) не сохранено"
                alert.informativeText = out.failure
                NSApp.activate(ignoringOtherApps: true)
                alert.runModal()
            }
        }
    }

    func askNotifications() {
        askNotificationsHandler? { [weak self] p in self?.notify = p }
    }

    func askCalendar() {
        askCalendarHandler? { [weak self] p in self?.calendar = p }
    }

    /// Выключатель «записывать встречи в этом приложении». Если движок откажет, apply вернёт прежнее положение.
    func setApp(_ key: String, enabled: Bool) {
        guard let i = apps.firstIndex(where: { $0.key == key }), apps[i].enabled != enabled else { return }
        apps[i].enabled = enabled
        set(apps[i].enabledKey, enabled ? "true" : "false")
    }

    // MARK: модель распознавания

    func loadModels() {
        EngineCLI.async(config, ["models", "list", "--json"]) { [weak self] out in
            guard let self else { return }
            guard let list = out.decode(ModelList.self) else {
                self.modelsError = out.failure
                return
            }
            self.models = list.models
            self.summary = list.summary
            // MEETSCRIBE_SUMMARY_OPEN — только для проверки: какой способ показать с раскрытым подключением на снимке.
            if self.summaryOpen == nil, !self.summaryOpenedForShot,
               let id = ProcessInfo.processInfo.environment["MEETSCRIBE_SUMMARY_OPEN"],
               let b = list.summary?.backends.first(where: { $0.id == id }) {
                self.openConnection(b)
                self.tab = .summary
            }
            self.summaryOpenedForShot = true
            if self.summaryRefill, let b = list.summary?.backends.first(where: { $0.id == self.summaryOpen }) {
                self.openConnection(b)                // движок мог поправить значение (убрать пробелы, косую черту)
            }
            self.summaryRefill = false
        }
    }

    // MARK: итоги встречи

    /// Итоги пишет отдельный процесс, который читает настройки заново, — движок перезапускать не нужно.
    private func setSummary(_ key: String, _ value: String, note: String) {
        summaryError = nil
        summaryNote = nil
        EngineCLI.async(config, ["config", "set", key, value]) { [weak self] out in
            guard let self else { return }
            if let snap = out.decode(ConfigSnapshot.self) {
                self.adopt(snap, key: key)
                self.summaryNote = note
            } else {
                self.summaryError = out.failure
            }
            self.loadModels()                         // вернёт выключатель и выбор к тому, что реально в файле
        }
    }

    func setSummaryEnabled(_ on: Bool) {
        guard summary?.enabled != on else { return }
        summary?.enabled = on
        setSummary("summary.enabled", on ? "true" : "false",
                   note: on ? "Итоги будут писаться после каждой готовой стенограммы — со следующей встречи."
                            : "Итоги сами писаться не будут. Для отдельной встречи: меню → Последние встречи → Написать итоги.")
    }

    /// Раскрыть или свернуть «Подключение» способа; поля заполняются тем, что сейчас в настройках.
    func toggleConnection(_ b: SummaryBackend) {
        if summaryOpen == b.id {
            summaryOpen = nil
        } else {
            openConnection(b)
        }
        summaryKey = ""
    }

    private func openConnection(_ b: SummaryBackend) {
        summaryOpen = b.id
        summaryModelText = b.connection?.model ?? ""
        summaryURLText = b.connection?.baseURL ?? ""
    }

    /// Модель или адрес способа (`what` — `model` или `base_url`): проверяет и записывает движок.
    func saveConnection(_ b: SummaryBackend, _ what: String) {
        let value = (what == "model" ? summaryModelText : summaryURLText).trimmingCharacters(in: .whitespacesAndNewlines)
        let old = what == "model" ? b.connection?.model : b.connection?.baseURL
        guard value != old else { return }
        summaryChecks[b.id] = nil                       // прежняя проверка была с другими настройками
        summaryRefill = true
        setSummary(b.settingKey(what), value,
                   note: "«\(b.title)»: " + (what == "model" ? "модель — \(value.isEmpty ? "выбранная в самой программе" : value)"
                                                             : "адрес — \(value)") + ". Действует со следующих итогов.")
    }

    /// Ключ службы уходит движку через stdin (не аргументом) и ложится в связку ключей macOS.
    func saveSummaryKey(_ b: SummaryBackend) {
        let key = summaryKey.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !key.isEmpty, !summaryBusy else { return }
        summaryError = nil
        summaryNote = nil
        summaryBusy = true
        EngineCLI.async(config, ["summary-backend", "key", b.id], input: Data((key + "\n").utf8)) { [weak self] out in
            guard let self else { return }
            self.summaryBusy = false
            if out.code == 0 {
                self.summaryKey = ""
                self.summaryChecks[b.id] = nil
                self.summaryNote = "Ключ для «\(b.title)» сохранён в связке ключей macOS."
            } else {
                self.summaryError = out.failure
            }
            self.loadModels()
        }
    }

    func forgetSummaryKey(_ b: SummaryBackend) {
        guard !summaryBusy else { return }
        summaryError = nil
        summaryNote = nil
        summaryBusy = true
        EngineCLI.async(config, ["summary-backend", "forget", b.id]) { [weak self] out in
            guard let self else { return }
            self.summaryBusy = false
            if out.code == 0 {
                self.summaryChecks[b.id] = nil
                self.summaryNote = "Ключ для «\(b.title)» убран из связки ключей macOS."
            } else {
                self.summaryError = out.failure
            }
            self.loadModels()
        }
    }

    /// Короткий настоящий запрос к способу (текста встреч в нём нет): отвечает ли он с этими настройками.
    func checkSummary(_ b: SummaryBackend) {
        guard summaryChecking == nil else { return }
        summaryChecking = b.id
        summaryChecks[b.id] = nil
        EngineCLI.async(config, ["summary-backend", "check", b.id]) { [weak self] out in
            guard let self else { return }
            self.summaryChecking = nil
            self.summaryChecks[b.id] = out.decodeAnyCode(SummaryCheck.self)
                ?? SummaryCheck(backend: b.id, ok: false, message: out.failure)
        }
    }

    /// Локальная модель для итогов, если она сейчас лежит на диске.
    var summaryModelOnDisk: AsrModel? {
        summary?.backends.compactMap(\.model).first { $0.downloaded }
    }

    /// Удалить файлы локальной модели с диска (после вопроса). Записей и стенограмм это не касается.
    func removeSummaryModel() {
        guard let m = summaryModelOnDisk, !summaryBusy, downloads.activeID == nil else { return }
        summaryError = nil
        summaryNote = nil
        summaryBusy = true
        EngineCLI.async(config, ["models", "remove", m.id]) { [weak self] out in
            guard let self else { return }
            self.summaryBusy = false
            if let done = out.decode(ModelRemoval.self) {
                self.summaryNote = done.text + " Скачать её снова можно здесь же."
            } else {
                self.summaryError = out.failure
            }
            self.loadModels()
        }
    }

    /// Нажатие на способ: готовый — выбрать, локальную модель без весов — скачать и выбрать,
    /// службу без ключа — раскрыть её подключение.
    func chooseSummary(_ b: SummaryBackend) {
        summaryError = nil
        summaryNote = nil
        if b.isService && !b.ready {
            openConnection(b)
            summaryError = "«\(b.title)»: \(b.blocker ?? "не готов")"
            return
        }
        if let m = b.model, !m.downloaded {
            if let blocker = m.blocker {
                summaryError = "«\(b.title)»: \(blocker)"
                return
            }
            downloads.start(m, select: !b.selected, key: "summary.backend", value: b.id)
            return
        }
        if let blocker = b.blocker {
            summaryError = "«\(b.title)»: \(blocker)"
            return
        }
        guard !b.selected else { return }
        setSummary("summary.backend", b.id, note: "Итоги пишет: \(b.title). Действует со следующих итогов.")
    }

    /// Нажатие на модель: скачанную — выбрать, нескачанную — скачать (с прогрессом) и выбрать после скачивания.
    func choose(_ m: AsrModel) {
        modelsError = nil
        modelNote = nil
        if let blocker = m.blocker {
            modelsError = "«\(m.title)»: \(blocker)"
            return
        }
        guard m.downloaded else {
            downloads.start(m, select: !m.selected)
            return
        }
        guard !m.selected else { return }
        EngineCLI.async(config, ["config", "set", "asr.backend", m.id]) { [weak self] out in
            guard let self else { return }
            guard let snap = out.decode(ConfigSnapshot.self) else {
                self.modelsError = out.failure
                return
            }
            self.snapshot = snap
            self.fill(snap)
            self.modelNote = "Выбрана «\(m.title)». " + Self.nextRunNote
                + (m.isVerified ? "" : " Эта модель не проходила проверочный прогон на этом Mac.")
            self.loadModels()
        }
    }

    // MARK: глоссарий и правка терминов

    static let glossaryKey = "paths.glossary"
    static let llmModelKey = "postprocess.llm.model"
    static let llmURLKey = "postprocess.llm.base_url"

    var glossaryPending: Bool { snapshot.map { glossaryPath != $0.string(Self.glossaryKey) } ?? false }
    var llmModelPending: Bool { snapshot.map { llmModelText != $0.string(Self.llmModelKey) } ?? false }
    var llmURLPending: Bool { snapshot.map { llmURLText != $0.string(Self.llmURLKey) } ?? false }

    /// Термины правит процесс обработки, а он читает настройки заново на каждую встречу —
    /// движок из-за них не перезапускаем.
    private func setTerms(_ key: String, _ value: String, note: String, then: (() -> Void)? = nil) {
        termsError = nil
        termsNote = nil
        termsBusy = true
        EngineCLI.async(config, ["config", "set", key, value]) { [weak self] out in
            guard let self else { return }
            self.termsBusy = false
            guard let snap = out.decode(ConfigSnapshot.self) else {
                self.termsError = out.failure
                if let old = self.snapshot { self.adopt(old, key: key) }     // вернуть к тому, что реально в файле
                return
            }
            self.adopt(snap, key: key)
            self.termsNote = note
            then?()
        }
    }

    func setGlossaryEnabled(_ on: Bool) {
        guard glossaryEnabled != on else { return }
        glossaryEnabled = on
        setTerms("postprocess.glossary_enabled", on ? "true" : "false",
                 note: on ? "Термины будут исправляться по глоссарию. " + Self.nextRunNote
                          : "Термины исправляться не будут: стенограмма останется такой, как её распознала модель. " + Self.nextRunNote)
    }

    // MARK: качество стенограммы и итогов

    static let normalizeKey = "asr.normalize"
    static let biasKey = "asr.bias"
    static let strictKey = "postprocess.glossary_v2"
    static let summaryModeKey = "summary.mode"
    static let continuityKey = "summary.continuity"
    static let weakVoiceKey = "speakers.weak_voice_threshold"
    static let fallbackKey = "summary.local_fallback_model"

    /// Движок из приложения старой сборки этих настроек не знает — тогда их и не показываем.
    var knowsQuality: Bool { snapshot?.has(Self.summaryModeKey) == true }

    func setNormalize(_ on: Bool) {
        guard normalizeSound != on else { return }
        normalizeSound = on
        setTerms(Self.normalizeKey, on ? "true" : "false",
                 note: (on ? "Громкость будет выравниваться в копии звука для распознавания. "
                           : "Распознавание пойдёт по звуку как есть. ") + Self.nextRunNote)
    }

    /// Движок старой сборки подсветки терминов не знает — тогда выключатель не показываем.
    var knowsBias: Bool { snapshot?.has(Self.biasKey) == true }

    func setBias(_ on: Bool) {
        guard biasTerms != on else { return }
        biasTerms = on
        setTerms(Self.biasKey, on ? "true" : "false",
                 note: (on ? "GigaAM будет подсвечивать термины глоссария при распознавании. "
                           : "Распознавание пойдёт без подсветки терминов. ") + Self.nextRunNote)
    }

    func setStrict(_ on: Bool) {
        guard glossaryStrict != on else { return }
        glossaryStrict = on
        setTerms(Self.strictKey, on ? "true" : "false",
                 note: (on ? "Строгие правила глоссария включены. " : "Глоссарий работает по прежним правилам. ") + Self.nextRunNote)
    }

    /// Настройки итогов: читаются заново на каждую встречу, движок перезапускать не нужно.
    private func setSummaryOption(_ key: String, _ value: String, note: String) {
        summaryError = nil
        summaryNote = nil
        EngineCLI.async(config, ["config", "set", key, value]) { [weak self] out in
            guard let self else { return }
            if let snap = out.decode(ConfigSnapshot.self) {
                self.adopt(snap, key: key)
                self.summaryNote = note
            } else {
                self.summaryError = out.failure
                if let old = self.snapshot { self.adopt(old, key: key) }
            }
        }
    }

    func setSummaryChecked(_ on: Bool) {
        guard summaryChecked != on else { return }
        summaryChecked = on
        setSummaryOption(Self.summaryModeKey, on ? "v2" : "classic",
                         note: on ? "Итоги — с проверкой цитат, со следующей встречи." : "Итоги — прежним способом, со следующей встречи.")
    }

    func setContinuity(_ on: Bool) {
        guard summaryContinuity != on else { return }
        summaryContinuity = on
        setSummaryOption(Self.continuityKey, on ? "true" : "false",
                         note: on ? "В итогах появится раздел «С прошлой встречи»." : "Прошлые итоги учитываться не будут.")
    }

    func setWeakVoice(_ percent: Int) {
        let value = min(95, max(40, percent))
        guard weakVoicePercent != value else { return }
        weakVoicePercent = value
        setSummaryOption(Self.weakVoiceKey, String(format: "%.2f", Double(value) / 100),
                         note: "Голос, похожий на образец меньше чем на \(value)%, считается опознанным неуверенно.")
    }

    var fallbackPending: Bool { snapshot.map { fallbackModelText != $0.string(Self.fallbackKey) } ?? false }

    func saveFallbackModel() {
        guard fallbackPending else { return }
        let value = fallbackModelText.trimmingCharacters(in: .whitespacesAndNewlines)
        setSummaryOption(Self.fallbackKey, value,
                         note: value.isEmpty ? "Запасной модели нет: при нехватке памяти итоги подождут."
                                             : "Запасная модель: \(value). Сама она не скачивается.")
    }

    func saveGlossaryPath() {
        let value = glossaryPath.trimmingCharacters(in: .whitespacesAndNewlines)
        guard glossaryPending, !value.isEmpty else { return }
        setTerms(Self.glossaryKey, value, note: "Глоссарий: \(value). " + Self.nextRunNote)
    }

    func chooseGlossary() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = false
        panel.canChooseFiles = true
        panel.allowsOtherFileTypes = true
        panel.prompt = "Выбрать"
        panel.message = "Файл глоссария (glossary.yaml)"
        if let path = glossaryInfo?.path, !path.isEmpty {
            panel.directoryURL = URL(fileURLWithPath: path).deletingLastPathComponent()
        }
        if panel.runModal() == .OK, let url = panel.url {
            glossaryPath = url.path
            setTerms(Self.glossaryKey, url.path, note: "Глоссарий: \(url.path). " + Self.nextRunNote)
        }
    }

    /// Открывает файл глоссария в текстовом редакторе.
    func openGlossary() {
        ensureGlossary { Self.openInEditor($0) }
    }

    /// Файл глоссария для правки. Если его ещё нет, движок создаёт его: из прежних списков терминов и замен,
    /// а если их не было — пустой, с примером в комментарии.
    func ensureGlossary(_ then: @escaping (String) -> Void) {
        guard let info = glossaryInfo else { return }
        if info.exists {
            then(info.path)
            return
        }
        termsError = nil
        termsBusy = true
        EngineCLI.async(config, ["glossary", "init", "--json"]) { [weak self] out in
            guard let self else { return }
            guard out.code == 0 else {
                self.termsBusy = false
                self.termsError = out.failure
                return
            }
            EngineCLI.async(self.config, ["config", "get"]) { [weak self] out in
                guard let self else { return }
                self.termsBusy = false
                if let snap = out.decode(ConfigSnapshot.self) { self.adopt(snap) }
                self.termsNote = "Глоссарий создан: \(info.path)."
                then(info.path)
            }
        }
    }

    func revealGlossary() {
        guard let path = glossaryInfo?.path, !path.isEmpty else { return }
        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
    }

    /// После правки файла в редакторе: перечитать, сколько в нём терминов и читается ли он.
    func reloadGlossary() {
        EngineCLI.async(config, ["config", "get"]) { [weak self] out in
            guard let self, let snap = out.decode(ConfigSnapshot.self) else { return }
            self.adopt(snap)
            self.termsNote = "Глоссарий перечитан."
        }
    }

    /// У файла .yaml может не быть программы по умолчанию — тогда открываем его в TextEdit.
    static func openInEditor(_ path: String) {
        let url = URL(fileURLWithPath: path)
        if NSWorkspace.shared.urlForApplication(toOpen: url) != nil, NSWorkspace.shared.open(url) { return }
        NSWorkspace.shared.open([url], withApplicationAt: URL(fileURLWithPath: "/System/Applications/TextEdit.app"),
                                configuration: NSWorkspace.OpenConfiguration())
    }

    func setLlmEnabled(_ on: Bool) {
        guard llmEnabled != on else { return }
        llmEnabled = on
        setTerms("postprocess.llm.enabled", on ? "true" : "false",
                 note: on ? "После правки по глоссарию стенограмму будет читать языковая модель на этом Mac. " + Self.nextRunNote
                          : "Проход языковой модели выключен. " + Self.nextRunNote)
    }

    /// Чем делать проход: моделью для итогов, другой моделью с диска или сервером моделей на этом Mac.
    func chooseLlm(_ choice: LlmFixChoice) {
        guard choice != llmChoice, let snap = snapshot else { return }
        let backend = snap.string("postprocess.llm.backend")
        llmChoice = choice
        llmOtherPending = choice == .otherModel
        switch choice {
        case .summaryModel:
            let clear = { [weak self] in
                guard let self, self.snapshot?.string(Self.llmModelKey).isEmpty == false else { return }
                self.setTerms(Self.llmModelKey, "", note: "Проход — моделью, которой пишутся итоги. " + Self.nextRunNote)
            }
            if backend != "mlx" {
                setTerms("postprocess.llm.backend", "mlx", note: "Проход — моделью, которой пишутся итоги. " + Self.nextRunNote, then: clear)
            } else {
                clear()
            }
        case .otherModel:
            if backend != "mlx" {
                setTerms("postprocess.llm.backend", "mlx", note: "Впишите имя модели в кэше моделей или папку модели.")
            } else {
                termsNote = "Впишите имя модели в кэше моделей или папку модели."
            }
        case .server:
            setTerms("postprocess.llm.backend", "server",
                     note: "Проход — через сервер моделей на этом Mac: впишите его адрес и имя модели. " + Self.nextRunNote)
        }
    }

    func saveLlmModel() {
        let value = llmModelText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard llmModelPending else { return }
        llmOtherPending = llmChoice == .otherModel && value.isEmpty
        setTerms(Self.llmModelKey, value, note: "Модель для прохода: \(value.isEmpty ? "та же, что пишет итоги" : value). " + Self.nextRunNote)
    }

    func saveLlmURL() {
        let value = llmURLText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard llmURLPending, !value.isEmpty else { return }
        setTerms(Self.llmURLKey, value, note: "Адрес сервера моделей: \(value). " + Self.nextRunNote)
    }

    // MARK: люди

    func loadPeople() {
        EngineCLI.async(config, ["voices", "list", "--json"]) { [weak self] out in
            guard let self else { return }
            guard let list = out.decode(PeopleList.self) else {
                self.peopleError = out.failure
                return
            }
            self.people = list.people
            self.voicesPath = list.path
        }
    }

    func startRename(_ p: Person) {
        peopleError = nil
        peopleNote = nil
        renaming = p.name
        renameText = p.name
    }

    /// merge = true — человек уже подтвердил объединение с тем, кто носит новое имя.
    func commitRename(from old: String, to raw: String, merge: Bool = false) {
        let new = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !new.isEmpty, !peopleBusy else { return }
        guard new != old else {
            renaming = nil
            return
        }
        peopleBusy = true
        // «--» перед именами: имя, начинающееся с дефиса, не должно стать ключом команды.
        let args = ["voices", "rename"] + (merge ? ["--merge"] : []) + ["--", old, new]
        EngineCLI.async(config, args) { [weak self] out in
            guard let self else { return }
            self.peopleBusy = false
            if out.code == 3 && !merge {                  // имя занято: объединять только с согласия
                self.mergeFrom = old
                self.mergeTo = new
                self.confirmMerge = true
                return
            }
            guard let r = out.decode(RenameResult.self) else {
                self.peopleError = out.failure
                return
            }
            self.renaming = nil
            self.peopleError = nil
            self.peopleNote = r.merged
                ? "«\(old)» объединён с «\(r.name)»: образцов голоса теперь \(r.samples). Прежняя база — в voices.json.bak."
                : "«\(old)» теперь «\(r.name)». В готовых стенограммах имя осталось прежним."
            self.loadPeople()
        }
    }

    func askRemove(_ p: Person) {
        removeTarget = p
        confirmRemove = true
    }

    func removeConfirmed() {
        guard let p = removeTarget, !peopleBusy else { return }
        removeTarget = nil
        peopleBusy = true
        EngineCLI.async(config, ["voices", "remove", "--", p.name]) { [weak self] out in
            guard let self else { return }
            self.peopleBusy = false
            if out.code == 0 {
                self.peopleError = nil
                self.peopleNote = "«\(p.name)» удалён из базы голосов. Прежняя база — в voices.json.bak."
                if self.renaming == p.name { self.renaming = nil }
            } else {
                self.peopleError = out.failure
            }
            self.loadPeople()
        }
    }

    /// Поля ввода и их ключи: несохранённый текст в них не затирается, когда сохраняется что-то другое.
    private static let textFields: [(ReferenceWritableKeyPath<SettingsModel, String>, String)] = [
        (\.selfName, selfNameKey), (\.recordings, recordingsKey), (\.glossaryPath, glossaryKey),
        (\.llmModelText, llmModelKey), (\.llmURLText, llmURLKey), (\.fallbackModelText, fallbackKey),
    ]

    /// Принимает снимок настроек от движка. key — что сейчас сохранялось: его поле берётся из снимка.
    private func adopt(_ snap: ConfigSnapshot, key: String? = nil) {
        let old = snapshot
        let kept = Self.textFields.compactMap { field -> (ReferenceWritableKeyPath<SettingsModel, String>, String)? in
            guard field.1 != key, let old, self[keyPath: field.0] != old.string(field.1) else { return nil }
            return (field.0, self[keyPath: field.0])
        }
        snapshot = snap
        fill(snap)
        for (path, text) in kept { self[keyPath: path] = text }
    }

    private func apply(_ out: CLIOutput, changed: Bool, key: String? = nil) {
        guard let snap = out.decode(ConfigSnapshot.self) else {
            error = out.failure
            if let old = snapshot { adopt(old, key: key) }   // вернуть переключатели к тому, что реально в файле
            return
        }
        error = nil
        adopt(snap, key: key)
        if changed { note = SettingsText.saved(to: snap.savedTo) + " " + onChanged() }
    }

    private func fill(_ snap: ConfigSnapshot) {
        recordings = snap.string("paths.recordings")
        selfName = snap.string("speakers.self_name")
        autoRecord = snap.bool("watch.auto_record")
        apps = snap.apps
        autoProcess = snap.bool("watch.auto_process")
        deleteRaw = snap.bool("output.delete_raw")
        rawKeepDays = snap.int("output.raw_keep_days")
        glossaryInfo = snap.glossary
        glossaryPath = snap.string(Self.glossaryKey)
        glossaryEnabled = snap.bool("postprocess.glossary_enabled")
        llmEnabled = snap.bool("postprocess.llm.enabled")
        normalizeSound = snap.has(Self.normalizeKey) && snap.string(Self.normalizeKey) != "off"
        biasTerms = snap.has(Self.biasKey) && snap.string(Self.biasKey) != "off"
        glossaryStrict = snap.bool(Self.strictKey)
        summaryChecked = snap.string(Self.summaryModeKey) == "v2"
        summaryContinuity = snap.bool(Self.continuityKey)
        if snap.has(Self.weakVoiceKey) { weakVoicePercent = Int((snap.double(Self.weakVoiceKey) * 100).rounded()) }
        fallbackModelText = snap.string(Self.fallbackKey)
        llmModelText = snap.string(Self.llmModelKey)
        llmURLText = snap.string(Self.llmURLKey)
        llmInfo = snap.llmFix
        let choice = LlmFixChoice.current(backend: snap.string("postprocess.llm.backend"), model: llmModelText)
        if choice != .summaryModel { llmOtherPending = false }
        llmChoice = llmOtherPending ? .otherModel : choice
    }

    func refreshSystem() {
        screenOK = SystemPermissions.screenRecording
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized: micText = "разрешён"
        case .denied, .restricted: micText = "запрещён"
        default: micText = "ещё не спрашивали"
        }
        notifications { [weak self] p in self?.notify = p }
        if let calendarHandler { calendar = calendarHandler() }
        switch SMAppService.mainApp.status {
        case .enabled:
            launchAtLogin = true
            loginNote = nil
        case .requiresApproval:
            launchAtLogin = true
            loginNote = "Ждёт подтверждения: Системные настройки → Основные → Объекты входа."
        default:
            launchAtLogin = false
        }
    }

    func setLaunchAtLogin(_ on: Bool) {
        do {
            if on { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }
            loginNote = nil
        } catch {
            loginNote = "Не получилось: \(error.localizedDescription)"
        }
        refreshSystem()
    }

    func chooseFolder() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = true
        panel.prompt = "Выбрать"
        if let dir = snapshot?.string("recordings_dir"), !dir.isEmpty { panel.directoryURL = URL(fileURLWithPath: dir) }
        if panel.runModal() == .OK, let url = panel.url { set("paths.recordings", url.path) }
    }
}

struct SettingsView: View {
    @ObservedObject var model: SettingsModel

    private func toggle(_ keyPath: ReferenceWritableKeyPath<SettingsModel, Bool>, _ key: String) -> Binding<Bool> {
        Binding(get: { model[keyPath: keyPath] },
                set: { model[keyPath: keyPath] = $0; model.set(key, $0 ? "true" : "false") })
    }

    var body: some View {
        TabView(selection: $model.tab) {
            ForEach(SettingsTab.allCases) { tab in
                page(tab)
                    .formStyle(.grouped)
                    .tabItem { Label(tab.title, systemImage: tab.icon) }
                    .tag(tab)
            }
        }
        .padding(.top, 8)
        .frame(minWidth: 600, minHeight: 520)
        .onAppear { model.load() }
        .confirmationDialog("Удалять сырые дорожки после каждой обработки?", isPresented: $model.confirmDeleteRaw) {
            Button("Удалять", role: .destructive) { model.deleteRaw = true; model.set("output.delete_raw", "true") }
            Button("Не удалять", role: .cancel) { model.deleteRaw = false }
        } message: {
            Text("mic.wav и system.wav будут удаляться безвозвратно сразу после успешной обработки. Останутся mp3 и стенограмма.")
        }
    }

    @ViewBuilder private func page(_ tab: SettingsTab) -> some View {
        switch tab {
        case .record: Form { recordPage }
        case .recognition:
            Form {
                ModelsSection(model: model, downloads: model.downloads)
                if model.knowsQuality { SoundSection(model: model) }
                TermsSection(model: model)
            }
        case .summary: Form { SummarySection(model: model, downloads: model.downloads) }
        case .people: Form { PeopleSection(model: model) }
        case .system: Form { systemPage }
        }
    }

    // MARK: «Запись»: что и куда записывать, стенограмма

    @ViewBuilder private var recordPage: some View {
        if let error = model.error {
            Section { Text(error).foregroundStyle(.red).textSelection(.enabled) }
        }
        if let note = model.note {
            Section { Label(note, systemImage: "checkmark.circle").foregroundStyle(.secondary) }
        }
        if let problem = SettingsText.systemProblems(screenRecording: model.screenOK, notifications: model.notify) {
            Section {
                HStack {
                    Text(problem).font(.callout).foregroundStyle(.red)
                    Spacer()
                    Button("Показать") { model.tab = .system }
                }
            }
        }
        Section("Запись") {
            Toggle("Записывать встречи автоматически", isOn: toggle(\.autoRecord, "watch.auto_record"))
            if model.apps.isEmpty {
                Text("Приложение для встреч не задано: впишите его в config.local.toml (образец — config.local.example.toml). Пока его нет, автозапись не начинается.")
                    .font(.caption).foregroundStyle(.red)
            } else {
                Text("Записывать встречи в:")
                ForEach(model.apps) { app in
                    Toggle(app.configured ? app.name : "\(app.name) — не заданы имя в списке окон или bundle ID",
                           isOn: Binding(get: { model.apps.first { $0.key == app.key }?.enabled ?? false },
                                         set: { model.setApp(app.key, enabled: $0) }))
                        .disabled(!app.configured)
                        .padding(.leading, 16)
                }
                if !model.apps.contains(where: { $0.enabled && $0.configured }) {
                    Text("Все приложения выключены — автозапись не начнётся.").font(.caption).foregroundStyle(.red)
                }
            }
            Toggle("Запускать Meetscribe при входе в систему",
                   isOn: Binding(get: { model.launchAtLogin }, set: { model.setLaunchAtLogin($0) }))
            if let n = model.loginNote { Text(n).font(.caption).foregroundStyle(.secondary) }
            HStack {
                TextField("Папка записей", text: $model.recordings)
                    .onSubmit { model.saveRecordings() }
                if model.recordingsPending { Button("Сохранить") { model.saveRecordings() } }
                Button("Выбрать…") { model.chooseFolder() }
            }
            if let dir = model.snapshot?.string("recordings_dir") {
                Text(dir).font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
            }
        }
        Section("Стенограмма") {
            Toggle("Делать стенограмму сразу после встречи", isOn: toggle(\.autoProcess, "watch.auto_process"))
            HStack {
                TextField("Моё имя в стенограмме", text: $model.selfName)
                    .onSubmit { model.saveSelfName() }
                if model.selfNamePending { Button("Сохранить") { model.saveSelfName() } }
            }
            Toggle("Удалять сырые дорожки после обработки",
                   isOn: Binding(get: { model.deleteRaw }, set: { on in
                       if on { model.confirmDeleteRaw = true } else { model.deleteRaw = false; model.set("output.delete_raw", "false") }
                   }))
            Text("Сырые дорожки — mic.wav и system.wav, около 575 МБ на час встречи. Без них остаётся общий mp3; заново разобрать, кто говорил, будет нельзя.")
                .font(.caption).foregroundStyle(.secondary)
            Text(RawRetention.caption(days: model.rawKeepDays))
                .font(.caption).foregroundStyle(.secondary)
        }
    }

    // MARK: «Система»: разрешения macOS, правила окон, пути

    @ViewBuilder private var systemPage: some View {
        Section("Разрешения macOS") {
            LabeledContent("Запись экрана (заголовки окон и звук встречи)") {
                HStack {
                    Text(model.screenOK ? "разрешена" : "нет").foregroundStyle(model.screenOK ? Color.secondary : Color.red)
                    Button("Открыть…") { SystemPermissions.openSettings("Privacy_ScreenCapture") }
                }
            }
            LabeledContent("Микрофон") {
                HStack {
                    Text(model.micText).foregroundStyle(.secondary)
                    Button("Открыть…") { SystemPermissions.openSettings("Privacy_Microphone") }
                }
            }
            LabeledContent("Уведомления") {
                HStack {
                    Text(model.notify.text).foregroundStyle(model.notify.warning == nil ? Color.secondary : Color.red)
                    if model.notify.canAsk {
                        Button("Разрешить…") { model.askNotifications() }
                    } else if model.notify != .unavailable {
                        Button("Открыть…") { SystemPermissions.openNotificationSettings() }
                    }
                }
            }
            if let w = model.notify.warning {
                Text(w).font(.caption).foregroundStyle(.red)
            }
            LabeledContent("Календарь (тема встречи в имени папки)") {
                HStack {
                    Text(model.calendar.text).foregroundStyle(.secondary)
                    if model.calendar.canAsk {
                        Button("Разрешить…") { model.askCalendar() }
                    } else if model.calendar != .unknown {
                        Button("Открыть…") { SystemPermissions.openSettings("Privacy_Calendars") }
                    }
                }
            }
            Text(model.calendar.note).font(.caption).foregroundStyle(.secondary)
            Button("Проверить ещё раз") { model.refreshSystem() }
        }
        Section("Окна встреч (только просмотр, меняются в config.local.toml)") {
            ForEach(model.apps) { app in
                LabeledContent(app.name) {
                    VStack(alignment: .trailing, spacing: 2) {
                        Text(app.bundleID.isEmpty ? "bundle ID не задан" : app.bundleID).textSelection(.enabled)
                        Text(app.rule).font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                    }
                }
            }
        }
        Section("Где что лежит") {
            LabeledContent("Настройки") { Text(model.configPath).font(.caption).textSelection(.enabled) }
            if let local = model.snapshot?.localConfig, !local.isEmpty {
                LabeledContent("Личные настройки") { Text(local).font(.caption).textSelection(.enabled) }
            }
            LabeledContent("Python движка") { Text(model.pythonPath).font(.caption).textSelection(.enabled) }
            LabeledContent("Журнал") { Text(model.logPath).font(.caption).textSelection(.enabled) }
        }
    }
}

struct SummarySection: View {
    @ObservedObject var model: SettingsModel
    @ObservedObject var downloads: ModelDownloads

    var body: some View {
        Section {
            Toggle("Писать итоги после каждой встречи",
                   isOn: Binding(get: { model.summary?.enabled ?? false }, set: { model.setSummaryEnabled($0) }))
                .disabled(model.summary == nil)
                .confirmationDialog("Удалить модель для итогов с диска?", isPresented: $model.confirmRemoveSummaryModel) {
                    Button("Удалить", role: .destructive) { model.removeSummaryModel() }
                    Button("Не удалять", role: .cancel) {}
                } message: {
                    Text("Освободится " + ByteFormat.text(model.summaryModelOnDisk?.sizeBytes ?? model.summaryModelOnDisk?.expectedBytes ?? 0)
                         + ". Записи и стенограммы не затрагиваются. Пока модель не скачана снова, локально итоги писаться не будут.")
                }
            if let s = model.summary {
                if let w = s.warning { Text(w).font(.caption).foregroundStyle(.red) }
                Text("Кто пишет итоги:")
                ForEach(s.backends) { b in row(b) }
            } else if model.modelsError == nil {
                Text("Читаю настройки итогов…").foregroundStyle(.secondary)
            }
            if model.knowsQuality { SummaryQuality(model: model) }
            let mine = downloads.lastID != nil && model.summary?.backends.contains { $0.model?.id == downloads.lastID } == true
            if let e = model.summaryError ?? (mine ? downloads.error : nil) {
                Text(e).font(.callout).foregroundStyle(.red).textSelection(.enabled)
            }
            if let n = model.summaryNote ?? (mine ? downloads.note : nil) {
                Label(n, systemImage: "checkmark.circle").font(.callout).foregroundStyle(.secondary)
            }
        } header: {
            Text("Итоги встречи")
        } footer: {
            Text("Итоги — отдельный файл «<встреча>_итоги.md» рядом со стенограммой: кратко, темы, решения, открытые вопросы, задачи. Их пишет языковая модель по тексту стенограммы, и она может ошибаться — важное сверяйте с записью. Наружу уходит только текст стенограммы и только при способах Claude, ChatGPT и DeepSeek; модель на этом Mac работает без сети. Написать итоги готовой встречи или переписать их заново: меню → Последние встречи. Имя, данное спикеру позже, подставится и в готовые итоги.")
                .font(.caption)
        }
    }

    @ViewBuilder private func row(_ b: SummaryBackend) -> some View {
        let active = b.model != nil && downloads.activeID == b.model?.id
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .top, spacing: 10) {
                Image(systemName: b.selected ? "largecircle.fill.circle" : "circle")
                    .foregroundStyle(b.selected ? Color.accentColor : Color.secondary)
                    .font(.title3)
                    .accessibilityLabel(b.selected ? "выбран" : "не выбран")
                VStack(alignment: .leading, spacing: 3) {
                    Text(b.title).fontWeight(b.selected ? .semibold : .regular)
                    Text(b.note).font(.caption).foregroundStyle(.secondary)
                    Text(b.statusText).font(.caption).foregroundStyle(b.ready || b.model != nil ? Color.secondary : Color.orange)
                        .textSelection(.enabled)
                    if let blocker = b.model?.blocker {
                        Text(blocker).font(.caption).foregroundStyle(.orange).textSelection(.enabled)
                    }
                    if active {
                        if let f = downloads.progress?.fraction {
                            ProgressView(value: f)
                        } else {
                            ProgressView().controlSize(.small)
                        }
                        Text("Скачивается: " + (downloads.progress?.text ?? "подключаюсь…")).font(.caption).monospacedDigit()
                    }
                }
                Spacer(minLength: 8)
                VStack(alignment: .trailing, spacing: 6) {
                    if active {
                        Button("Отмена") { downloads.cancel() }
                    } else if let title = b.buttonTitle {
                        Button(title) { model.chooseSummary(b) }
                            .disabled(downloads.activeID != nil || model.summaryBusy
                                      || (b.model == nil && !b.ready && !b.isService) || b.model?.blocker != nil)
                    } else {
                        Text("выбран").foregroundStyle(.secondary)
                    }
                    // у службы без ключа раскрывает подключение главная кнопка «Подключить…» — вторая не нужна
                    if b.connection != nil, model.summaryOpen == b.id || !(b.isService && !b.ready) {
                        Button(model.summaryOpen == b.id ? "Свернуть" : "Подключение") { model.toggleConnection(b) }
                            .controlSize(.small)
                    }
                    if let m = b.model, m.downloaded, !active {
                        Button("Удалить…") { model.confirmRemoveSummaryModel = true }
                            .controlSize(.small)
                            .disabled(model.summaryBusy || downloads.activeID != nil)
                            .help("Удалить файлы модели с диска (\(ByteFormat.text(m.sizeBytes ?? m.expectedBytes))). Скачать снова можно в любой момент.")
                    }
                }
            }
            if model.summaryOpen == b.id, let c = b.connection {
                connection(b, c).padding(.leading, 34)
            }
        }
        .padding(.vertical, 2)
    }

    /// «Подключение» способа: ключ и адрес (у службы), модель, проверка коротким запросом.
    @ViewBuilder private func connection(_ b: SummaryBackend, _ c: SummaryConnection) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            if b.isService {
                HStack {
                    Text("Ключ API").frame(width: 70, alignment: .leading)
                    SecureField("Ключ API", text: $model.summaryKey,
                                prompt: Text(c.hasKey == true ? "ключ есть — вставьте новый, чтобы заменить" : "вставьте ключ службы"))
                        .labelsHidden().textFieldStyle(.roundedBorder)
                        .onSubmit { model.saveSummaryKey(b) }
                    Button("Сохранить") { model.saveSummaryKey(b) }
                        .disabled(model.summaryBusy || model.summaryKey.trimmingCharacters(in: .whitespaces).isEmpty)
                    if b.canForgetKey {
                        Button("Убрать") { model.forgetSummaryKey(b) }.disabled(model.summaryBusy)
                    }
                }
                Text("Ключ хранится в связке ключей macOS, в файлы настроек не пишется.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            HStack {
                Text("Модель").frame(width: 70, alignment: .leading)
                TextField("Модель", text: $model.summaryModelText, prompt: Text(c.modelDefault ?? ""))
                    .labelsHidden().textFieldStyle(.roundedBorder)
                    .onSubmit { model.saveConnection(b, "model") }
                Button("Сохранить") { model.saveConnection(b, "model") }
                    .disabled(model.summaryModelText.trimmingCharacters(in: .whitespaces) == c.model)
            }
            if let hint = c.modelHint {
                Text(hint + (c.modelDefault.map { $0.isEmpty ? "" : "; по умолчанию — \($0)" } ?? ""))
                    .font(.caption).foregroundStyle(.secondary)
            }
            if b.isService {
                HStack {
                    Text("Адрес").frame(width: 70, alignment: .leading)
                    TextField("Адрес", text: $model.summaryURLText, prompt: Text(c.baseURLDefault ?? ""))
                        .labelsHidden().textFieldStyle(.roundedBorder)
                        .onSubmit { model.saveConnection(b, "base_url") }
                    Button("Сохранить") { model.saveConnection(b, "base_url") }
                        .disabled(model.summaryURLText.trimmingCharacters(in: .whitespaces) == (c.baseURL ?? ""))
                }
                Text("Адрес службы; менять нужно, только если вы ходите к ней через другой адрес с тем же протоколом. По умолчанию — \(c.baseURLDefault ?? "").")
                    .font(.caption).foregroundStyle(.secondary)
            }
            HStack {
                Button("Проверить подключение") { model.checkSummary(b) }
                    .disabled(model.summaryChecking != nil || (b.isService && !b.ready))
                if model.summaryChecking == b.id {
                    ProgressView().controlSize(.small)
                    Text("отправляю короткий запрос…").font(.caption).foregroundStyle(.secondary)
                }
            }
            if let r = model.summaryChecks[b.id] {
                Label(r.text(title: b.title), systemImage: r.ok ? "checkmark.circle" : "exclamationmark.triangle")
                    .font(.callout).foregroundStyle(r.ok ? Color.secondary : Color.red).textSelection(.enabled)
            }
            Text("Проверка отправляет способу одно короткое сообщение; текста встреч в нём нет.")
                .font(.caption).foregroundStyle(.secondary)
        }
        .padding(8)
        .background(RoundedRectangle(cornerRadius: 6).fill(Color.secondary.opacity(0.08)))
    }
}

/// Выбор модели распознавания: скачана ли, сколько весит, проходила ли проверочный прогон.
struct ModelsSection: View {
    @ObservedObject var model: SettingsModel
    @ObservedObject var downloads: ModelDownloads

    var body: some View {
        Section {
            ForEach(model.models) { m in row(m) }
            if model.models.isEmpty && model.modelsError == nil {
                Text("Читаю список моделей…").foregroundStyle(.secondary)
            }
            let mine = downloads.lastID == nil || model.models.contains { $0.id == downloads.lastID }
            if let e = model.modelsError ?? (mine ? downloads.error : nil) {
                Text(e).font(.callout).foregroundStyle(.red).textSelection(.enabled)
            }
            if let n = model.modelNote ?? (mine ? downloads.note : nil) {
                Label(n, systemImage: "checkmark.circle").font(.callout).foregroundStyle(.secondary)
            }
        } header: {
            Text("Модель распознавания")
        } footer: {
            Text("Смена модели действует на следующие встречи; готовые стенограммы не переписываются. «Проверена» значит одно: модель на этом Mac прошла проверочную запись целиком и выдала текст (команда meetscribe compare). О точности отметка не говорит — тексты всех моделей лежат рядом с записью в папке compare, сравните их сами.")
                .font(.caption)
        }
    }

    @ViewBuilder private func row(_ m: AsrModel) -> some View {
        let active = downloads.activeID == m.id
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: m.selected ? "largecircle.fill.circle" : "circle")
                .foregroundStyle(m.selected ? Color.accentColor : Color.secondary)
                .font(.title3)
                .accessibilityLabel(m.selected ? "выбрана" : "не выбрана")
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 8) {
                    Text(m.title).fontWeight(m.selected ? .semibold : .regular)
                    Text(m.isVerified ? "проверена" : "не проверена")
                        .font(.caption)
                        .padding(.horizontal, 7).padding(.vertical, 2)
                        .background(Capsule().fill(m.isVerified ? Color.green.opacity(0.22) : Color.secondary.opacity(0.15)))
                }
                Text(m.note).font(.caption).foregroundStyle(.secondary)
                Text(m.sizeText).font(.caption).foregroundStyle(.secondary)
                Text(m.checkText()).font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                if let b = m.blocker {
                    Text(b).font(.caption).foregroundStyle(.orange).textSelection(.enabled)
                }
                if active {
                    if let f = downloads.progress?.fraction {
                        ProgressView(value: f)
                    } else {
                        ProgressView().controlSize(.small)
                    }
                    Text("Скачивается: " + (downloads.progress?.text ?? "подключаюсь…")).font(.caption).monospacedDigit()
                }
            }
            Spacer(minLength: 8)
            if active {
                Button("Отмена") { downloads.cancel() }
            } else if m.selected && m.downloaded {
                Text("выбрана").foregroundStyle(.secondary)
            } else {
                Button(m.downloaded ? "Выбрать" : (m.selected ? "Скачать" : "Скачать и выбрать")) { model.choose(m) }
                    .disabled(m.blocker != nil || downloads.activeID != nil)
            }
        }
        .padding(.vertical, 2)
    }
}

/// Звук перед распознаванием.
struct SoundSection: View {
    @ObservedObject var model: SettingsModel

    var body: some View {
        Section {
            Toggle("Выравнивать громкость перед распознаванием",
                   isOn: Binding(get: { model.normalizeSound }, set: { model.setNormalize($0) }))
                .disabled(model.termsBusy)
            Text("Тихие участки поднимаются к громким, гул срезается — только в копии звука для распознавания. Записи и mp3 не меняются, голоса сверяются по обычному звуку. Помогает ли это на ваших встречах, покажет бенчмарк; пока он не подтвердил пользу, лучше оставить выключенным.")
                .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            if model.knowsBias {
                Toggle("Подсвечивать термины глоссария при распознавании",
                       isOn: Binding(get: { model.biasTerms }, set: { model.setBias($0) }))
                    .disabled(model.termsBusy)
                Text("Только для GigaAM. Модель охотнее пишет термин из глоссария, если он похож на услышанное; термин берётся, только если дописан целиком и почти так же вероятен, как обычное слово. Если подсветка не включится, встреча распознаётся как обычно. На ваших встречах бенчмарк пользы не показал — лучше оставить выключенным.")
                    .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }
        } header: {
            Text("Звук")
        }
    }
}

/// Как пишутся итоги: прежним способом или с проверкой цитат, и что к этому относится.
struct SummaryQuality: View {
    @ObservedObject var model: SettingsModel

    var body: some View {
        Picker("Как писать", selection: Binding(get: { model.summaryChecked }, set: { model.setSummaryChecked($0) })) {
            Text("Прежний способ").tag(false)
            Text("С проверкой цитат").tag(true)
        }
        Text("С проверкой цитат модель только выписывает решения и задачи с дословной цитатой, а программа сверяет каждую со стенограммой: пункт без цитаты отбрасывается, исполнитель и срок без опоры в тексте убираются, сомнительное собирается в раздел «Что проверить по аудиозаписи». Если способ не сработал, пишутся прежние итоги.")
            .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        Stepper("Голос опознан неуверенно, если сходство ниже \(model.weakVoicePercent)%",
                value: Binding(get: { model.weakVoicePercent }, set: { model.setWeakVoice($0) }), in: 40...95, step: 5)
        if model.summaryChecked {
            Toggle("Помнить открытые вопросы прошлой встречи с той же темой",
                   isOn: Binding(get: { model.summaryContinuity }, set: { model.setContinuity($0) }))
        }
        HStack {
            Text("Запасная модель").frame(width: 120, alignment: .leading)
            TextField("Запасная модель", text: $model.fallbackModelText, prompt: Text("нет — ждать памяти"))
                .labelsHidden().textFieldStyle(.roundedBorder)
                .onSubmit { model.saveFallbackModel() }
            if model.fallbackPending { Button("Сохранить") { model.saveFallbackModel() } }
        }
        Text("Для способа «модель на этом Mac»: модель поменьше, которая пишет итоги, когда основной не хватает памяти. Вписывается имя скачанной модели из кэша; сама она не скачивается.")
            .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
    }
}

/// Термины: глоссарий (файл), правка по нему после распознавания и проход локальной языковой модели.
struct TermsSection: View {
    @ObservedObject var model: SettingsModel

    var body: some View {
        Section {
            Toggle("Исправлять термины по глоссарию", isOn: Binding(get: { model.glossaryEnabled }, set: { model.setGlossaryEnabled($0) }))
            Text("После распознавания слова, записанные на слух («пеликен»), заменяются написанием из глоссария («Pelican»): точно — по вариантам «как слышится», и по созвучию. О слове, в котором программа не уверена, она спросит: меню встречи → «Что это за слово?». Текст до правки остаётся рядом со стенограммой (.raw.txt).")
                .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            if model.knowsQuality {
                Toggle("Строгие правила глоссария", isOn: Binding(get: { model.glossaryStrict }, set: { model.setStrict($0) }))
                    .disabled(!model.glossaryEnabled)
                Text("Короткие варианты (до 5 букв) — только точное совпадение; вариант, который сам обычное русское слово, не заменяется, пока не помечен context_only; имена участников встречи по созвучию не правятся.")
                    .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                TextField("Файл глоссария", text: $model.glossaryPath)
                    .labelsHidden().textFieldStyle(.roundedBorder)
                    .onSubmit { model.saveGlossaryPath() }
                if model.glossaryPending {
                    Button("Сохранить") { model.saveGlossaryPath() }.disabled(model.termsBusy)
                }
                Button("Выбрать…") { model.chooseGlossary() }.disabled(model.termsBusy)
            }
            if let g = model.glossaryInfo {
                Label(g.status, systemImage: g.ok ? "text.book.closed" : "exclamationmark.triangle")
                    .font(.callout).foregroundStyle(g.ok ? Color.secondary : Color.red)
                    .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
            }
            HStack {
                Button("Открыть глоссарий") { model.openGlossary() }.disabled(model.termsBusy || model.glossaryInfo == nil)
                Button("Показать в Finder") { model.revealGlossary() }.disabled(model.glossaryInfo?.exists != true)
                Button("Перечитать") { model.reloadGlossary() }.disabled(model.termsBusy)
                if model.termsBusy { ProgressView().controlSize(.small) }
            }
            Text("Глоссарий — текстовый файл: как писать термин (canonical), как он слышится (aliases), имена (people) и обычные слова, которые заменять нельзя (exceptions). Он же подсказывает слова модели Whisper. Файл личный и лежит рядом с базой голосов.")
                .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)

            Toggle("Проход языковой модели", isOn: Binding(get: { model.llmEnabled }, set: { model.setLlmEnabled($0) }))
            Text("Модель на этом Mac читает готовую стенограмму и предлагает правки терминов; принимаются только те, что ведут к написанию из глоссария. Обработка встречи становится дольше — по замеру около 10 секунд на минуту встречи. Наружу ничего не уходит.")
                .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            if model.llmEnabled {
                Picker("Модель", selection: Binding(get: { model.llmChoice }, set: { model.chooseLlm($0) })) {
                    ForEach(LlmFixChoice.allCases) { choice in
                        Text(choice == .summaryModel && !model.llmInfo.defaultModel.isEmpty
                             ? "\(choice.title) (\(model.llmInfo.defaultModel))" : choice.title).tag(choice)
                    }
                }
                .disabled(model.termsBusy)
                if model.llmChoice == .server {
                    HStack {
                        Text("Адрес").frame(width: 70, alignment: .leading)
                        TextField("Адрес", text: $model.llmURLText, prompt: Text("http://localhost:1234/v1"))
                            .labelsHidden().textFieldStyle(.roundedBorder)
                            .onSubmit { model.saveLlmURL() }
                        Button("Сохранить") { model.saveLlmURL() }.disabled(!model.llmURLPending || model.termsBusy)
                    }
                }
                if model.llmChoice != .summaryModel {
                    HStack {
                        Text("Модель").frame(width: 70, alignment: .leading)
                        TextField("Модель", text: $model.llmModelText,
                                  prompt: Text(model.llmChoice == .server ? "имя модели на сервере" : "имя в кэше моделей или папка"))
                            .labelsHidden().textFieldStyle(.roundedBorder)
                            .onSubmit { model.saveLlmModel() }
                        Button("Сохранить") { model.saveLlmModel() }.disabled(!model.llmModelPending || model.termsBusy)
                    }
                }
                if model.llmChoice == .server {
                    Text("Адрес — только этого Mac (localhost): на другой компьютер текст встречи не отправляется.")
                        .font(.caption).foregroundStyle(.secondary)
                }
                if let w = model.llmInfo.warning(model.llmChoice) {
                    Label(w, systemImage: "exclamationmark.triangle").font(.callout).foregroundStyle(.orange)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            if let e = model.termsError {
                Text(e).font(.callout).foregroundStyle(.red).textSelection(.enabled)
            }
            if let n = model.termsNote {
                Label(n, systemImage: "checkmark.circle").font(.callout).foregroundStyle(.secondary)
            }
        } header: {
            Text("Термины и глоссарий")
        }
    }
}

/// Люди из базы голосов: сколько образцов, переименовать, удалить.
struct PeopleSection: View {
    @ObservedObject var model: SettingsModel

    var body: some View {
        Section {
            if model.people.isEmpty {
                Text("В базе голосов пока никого нет. Люди появляются, когда вы называете спикеров в окне «Кто это?».")
                    .foregroundStyle(.secondary)
            }
            ForEach(model.people) { p in
                if model.renaming == p.name {
                    HStack {
                        TextField("Имя", text: $model.renameText)
                            .onSubmit { model.commitRename(from: p.name, to: model.renameText) }
                        Button("Сохранить") { model.commitRename(from: p.name, to: model.renameText) }
                            .disabled(model.peopleBusy || model.renameText.trimmingCharacters(in: .whitespaces).isEmpty)
                        Button("Отмена") { model.renaming = nil }
                    }
                } else {
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(p.name)
                            Text(p.detail).font(.caption).foregroundStyle(.secondary)
                        }
                        Spacer()
                        Button("Переименовать") { model.startRename(p) }.disabled(model.peopleBusy)
                        Button("Удалить…") { model.askRemove(p) }.disabled(model.peopleBusy)
                    }
                }
            }
            if let e = model.peopleError {
                Text(e).font(.callout).foregroundStyle(.red).textSelection(.enabled)
            }
            if let n = model.peopleNote {
                Label(n, systemImage: "checkmark.circle").font(.callout).foregroundStyle(.secondary)
            }
            Button("Обновить список") { model.loadPeople() }
        } header: {
            Text("Люди")
        } footer: {
            Text("База голосов: \(model.voicesPath). По образцам голоса программа узнаёт человека на новых встречах. Новое имя появится в следующих стенограммах; готовые не переписываются.")
                .font(.caption).textSelection(.enabled)
        }
        .confirmationDialog("Удалить «\(model.removeTarget?.name ?? "")» из базы голосов?", isPresented: $model.confirmRemove) {
            Button("Удалить", role: .destructive) { model.removeConfirmed() }
            Button("Не удалять", role: .cancel) { model.removeTarget = nil }
        } message: {
            Text("Будут удалены образцы голоса (\(model.removeTarget?.samples ?? 0)). На новых встречах программа перестанет узнавать этого человека; в готовых стенограммах имя останется. Прежняя база сохранится рядом в voices.json.bak.")
        }
        .confirmationDialog("«\(model.mergeTo)» уже есть в базе. Объединить?", isPresented: $model.confirmMerge) {
            Button("Объединить", role: .destructive) { model.commitRename(from: model.mergeFrom, to: model.mergeTo, merge: true) }
            Button("Не объединять", role: .cancel) {}
        } message: {
            Text("Образцы голоса «\(model.mergeFrom)» перейдут к «\(model.mergeTo)», и программа будет считать их одним человеком. Разделить обратно нельзя; прежняя база сохранится рядом в voices.json.bak.")
        }
    }
}

/// Окна приложения. Создаём их через AppKit, чтобы открывать и из меню, и по нажатию на уведомление.
@MainActor
final class WindowManager: NSObject, NSWindowDelegate {
    private var whoWindows: [String: NSWindow] = [:]
    private var wordsWindows: [String: NSWindow] = [:]
    private var settingsWindow: NSWindow?
    private let config: EngineConfig
    private let logPath: String
    var onDataChanged: () -> Void = {}
    var onSettingsChanged: () -> String = { "" }
    var notifications: (@escaping @MainActor (NotificationPermission) -> Void) -> Void = { $0(.unknown) }
    var askNotifications: (@escaping @MainActor (NotificationPermission) -> Void) -> Void = { $0(.unknown) }
    var calendar: () -> CalendarPermission = { .unknown }
    var askCalendar: (@escaping @MainActor (CalendarPermission) -> Void) -> Void = { $0(.unknown) }
    private var settingsModel: SettingsModel?
    /// Скачивание моделей живёт дольше окна настроек (см. ModelDownloads).
    let downloads: ModelDownloads

    init(config: EngineConfig, logPath: String, log: @escaping (String) -> Void = { _ in }) {
        self.config = config
        self.logPath = logPath
        self.downloads = ModelDownloads(config: config, log: log)
    }

    func showWho(session: String) {
        if let w = whoWindows[session] {
            bring(w)
            return
        }
        let model = WhoModel(config: config, session: session) { [weak self] in self?.onDataChanged() }
        let w = makeWindow("Кто это? — \(SessionInfo.prettyName(session))", NSSize(width: 640, height: 600), WhoView(model: model))
        w.identifier = NSUserInterfaceItemIdentifier("who:" + session)
        whoWindows[session] = w
        bring(w)
    }

    func showWords(session: String) {
        if let w = wordsWindows[session] {
            bring(w)
            return
        }
        let model = WordsModel(config: config, session: session) { [weak self] in self?.onDataChanged() }
        let w = makeWindow("Что это за слово? — \(SessionInfo.prettyName(session))", NSSize(width: 680, height: 620), WordsView(model: model))
        w.identifier = NSUserInterfaceItemIdentifier("words:" + session)
        wordsWindows[session] = w
        bring(w)
        snapshotIfAsked(w)
    }

    /// MEETSCRIBE_SNAPSHOT — только для проверки: через 4 с окно рисуется в PNG самим приложением
    /// (снимку экрана нужна «Запись экрана» у того, кто снимает, а этому способу — нет).
    private func snapshotIfAsked(_ window: NSWindow) {
        guard let shot = ProcessInfo.processInfo.environment["MEETSCRIBE_SNAPSHOT"] else { return }
        Task { @MainActor [weak window] in
            try? await Task.sleep(for: .seconds(4))
            guard let v = window?.contentView, let rep = v.bitmapImageRepForCachingDisplay(in: v.bounds) else { return }
            v.cacheDisplay(in: v.bounds, to: rep)
            try? rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: shot))
        }
    }

    func showSettings() {
        if let w = settingsWindow {
            bring(w)
            return
        }
        let model = SettingsModel(config: config, logPath: logPath, downloads: downloads, notifications: notifications) { [weak self] in
            self?.onSettingsChanged() ?? ""
        }
        model.askNotificationsHandler = askNotifications
        model.calendarHandler = calendar
        model.askCalendarHandler = askCalendar
        settingsModel = model
        // MEETSCRIBE_SETTINGS_HEIGHT — только для проверки: высокое окно целиком попадает на один снимок.
        let height = ProcessInfo.processInfo.environment["MEETSCRIBE_SETTINGS_HEIGHT"].flatMap(Double.init) ?? 680
        let w = makeWindow("Настройки Meetscribe", NSSize(width: 660, height: height), SettingsView(model: model))
        w.identifier = NSUserInterfaceItemIdentifier("settings")
        settingsWindow = w
        bring(w)
        snapshotIfAsked(w)
    }

    private func makeWindow<V: View>(_ title: String, _ size: NSSize, _ view: V) -> NSWindow {
        let w = NSWindow(contentRect: NSRect(origin: .zero, size: size),
                         styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        w.title = title
        w.isReleasedWhenClosed = false
        w.contentViewController = NSHostingController(rootView: view)
        w.setContentSize(size)
        w.center()
        w.delegate = self
        return w
    }

    private func bring(_ w: NSWindow) {
        updatePresence(opening: true)
        NSApp.activate(ignoringOtherApps: true)        // у приложения без значка в Dock окна сами вперёд не выходят
        w.makeKeyAndOrderFront(nil)
    }

    private var openCount: Int { whoWindows.count + wordsWindows.count + (settingsWindow == nil ? 0 : 1) }

    /// Пока открыто окно, приложение обычное — его видно в Cmd+Tab и в Dock; закрыто последнее —
    /// снова только значок в строке меню (AppPresence).
    private func updatePresence(opening: Bool = false) {
        let want = AppPresence.forOpenWindows(opening ? max(openCount, 1) : openCount)
        let policy: NSApplication.ActivationPolicy = want == .regular ? .regular : .accessory
        guard NSApp.activationPolicy() != policy else { return }
        if want == .regular {
            if NSApp.mainMenu == nil { NSApp.mainMenu = Self.mainMenu() }
            if !iconSet { NSApp.applicationIconImage = Self.appIcon(); iconSet = true }
        }
        NSApp.setActivationPolicy(policy)
    }

    private var iconSet = false

    /// Меню в верхней строке, пока приложение обычное: без «Правки» в полях ввода не работают ⌘C, ⌘V, ⌘Z.
    /// «Выйти» здесь нет: ⌘Q в окне настроек остановил бы запись встречи; выход — в меню значка.
    private static func mainMenu() -> NSMenu {
        let main = NSMenu()
        let app = NSMenu(title: "Meetscribe")
        app.addItem(withTitle: "Скрыть Meetscribe", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        app.addItem(withTitle: "Закрыть окно", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        let edit = NSMenu(title: "Правка")
        edit.addItem(withTitle: "Отменить", action: Selector(("undo:")), keyEquivalent: "z")
        let redo = edit.addItem(withTitle: "Повторить", action: Selector(("redo:")), keyEquivalent: "z")
        redo.keyEquivalentModifierMask = [.command, .shift]
        edit.addItem(.separator())
        edit.addItem(withTitle: "Вырезать", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Скопировать", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Вставить", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Выбрать все", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        for sub in [app, edit] {
            let item = NSMenuItem(title: sub.title, action: nil, keyEquivalent: "")
            item.submenu = sub
            main.addItem(item)
        }
        return main
    }

    /// Значок для Cmd+Tab и Dock: у сборки нет файла значка, рисуем тот же символ, что в строке меню.
    private static func appIcon() -> NSImage {
        let side: CGFloat = 512
        return NSImage(size: NSSize(width: side, height: side), flipped: false) { rect in
            let bg = NSBezierPath(roundedRect: rect.insetBy(dx: side * 0.1, dy: side * 0.1), xRadius: side * 0.18, yRadius: side * 0.18)
            NSColor.systemIndigo.setFill()
            bg.fill()
            let config = NSImage.SymbolConfiguration(pointSize: side * 0.42, weight: .medium)
                .applying(NSImage.SymbolConfiguration(paletteColors: [.white]))
            if let sym = NSImage(systemSymbolName: "waveform", accessibilityDescription: "Meetscribe")?.withSymbolConfiguration(config) {
                let s = sym.size
                sym.draw(in: NSRect(x: (side - s.width) / 2, y: (side - s.height) / 2, width: s.width, height: s.height))
            }
            return true
        }
    }

    func windowWillClose(_ notification: Notification) {
        guard let w = notification.object as? NSWindow else { return }
        if w === settingsWindow {
            settingsModel?.commitPending()              // имя или папка, вписанные без Enter, не пропадают
            settingsModel = nil
            settingsWindow = nil
        }
        whoWindows = whoWindows.filter { $0.value !== w }
        wordsWindows = wordsWindows.filter { $0.value !== w }
        w.contentViewController = nil                  // освобождает модель и останавливает проигрывание
        updatePresence()
    }
}
