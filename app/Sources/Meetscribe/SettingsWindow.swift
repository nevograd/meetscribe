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
    // Термины
    @Published var glossary: [String] = []
    @Published var newTerm = ""
    @Published var glossaryError: String?
    @Published var glossaryNote: String?
    @Published var glossaryBusy = false
    @Published var rawKeepDays = 0
    @Published var replacements: [Replacement] = []
    @Published var newVariants = ""
    @Published var newTarget = ""
    @Published var replacementsError: String?
    @Published var replacementsNote: String?
    @Published var replacementsBusy = false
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
                self.snapshot = snap
                self.fill(snap)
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

    // MARK: термины

    var glossaryLimit: Int { snapshot?.limit("glossary_max_terms", default: 60) ?? 60 }

    func addTerm() {
        let maxLen = snapshot?.limit("glossary_max_term_len", default: 40) ?? 40
        switch Glossary.adding(newTerm, to: glossary, maxTerms: glossaryLimit, maxLength: maxLen) {
        case .failure(let e):
            glossaryError = e.text
            glossaryNote = nil
        case .success(let list):
            saveGlossary(list, clearField: true)
        }
    }

    func removeTerm(_ term: String) {
        saveGlossary(Glossary.removing(term, from: glossary), clearField: false)
    }

    private func saveGlossary(_ list: [String], clearField: Bool) {
        guard !glossaryBusy else { return }
        glossaryBusy = true
        EngineCLI.async(config, ["config", "set", "asr.glossary", Glossary.json(list)]) { [weak self] out in
            guard let self else { return }
            self.glossaryBusy = false
            guard let snap = out.decode(ConfigSnapshot.self) else {
                self.glossaryError = out.failure          // движок отказал — список на экране остаётся как в файле
                self.glossaryNote = nil
                return
            }
            self.glossaryError = nil
            self.snapshot = snap
            self.fill(snap)
            if clearField { self.newTerm = "" }
            self.glossaryNote = "Сохранено. " + Self.nextRunNote
        }
    }

    // MARK: замены после распознавания

    func addReplacement() {
        let s = snapshot
        switch Replacements.adding(variants: newVariants, to: newTarget, list: replacements,
                                   maxRules: s?.limit("replacements_max_rules", default: 100) ?? 100,
                                   maxVariants: s?.limit("replacements_max_variants", default: 20) ?? 20,
                                   maxLength: s?.limit("replacements_max_len", default: 40) ?? 40) {
        case .failure(let e):
            replacementsError = e.text
            replacementsNote = nil
        case .success(let list):
            saveReplacements(list, clearFields: true)
        }
    }

    func removeReplacement(_ target: String) {
        saveReplacements(Replacements.removing(target, from: replacements), clearFields: false)
    }

    private func saveReplacements(_ list: [Replacement], clearFields: Bool) {
        guard !replacementsBusy else { return }
        replacementsBusy = true
        EngineCLI.async(config, ["config", "set", "asr.replacements", Replacements.json(list)]) { [weak self] out in
            guard let self else { return }
            self.replacementsBusy = false
            guard let snap = out.decode(ConfigSnapshot.self) else {
                self.replacementsError = out.failure      // движок отказал — словарь на экране остаётся как в файле
                self.replacementsNote = nil
                return
            }
            self.replacementsError = nil
            self.snapshot = snap
            self.fill(snap)
            if clearFields {
                self.newVariants = ""
                self.newTarget = ""
            }
            self.replacementsNote = "Сохранено. " + Self.nextRunNote
        }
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

    private func apply(_ out: CLIOutput, changed: Bool, key: String? = nil) {
        // Несохранённый текст в полях ввода не затираем, когда сохраняется что-то другое (переключатель рядом).
        let keepName = selfNamePending && key != Self.selfNameKey ? selfName : nil
        let keepDir = recordingsPending && key != Self.recordingsKey ? recordings : nil
        guard let snap = out.decode(ConfigSnapshot.self) else {
            error = out.failure
            if let old = snapshot { fill(old) }           // вернуть переключатели к тому, что реально в файле
            if let keepName { selfName = keepName }
            if let keepDir { recordings = keepDir }
            return
        }
        error = nil
        snapshot = snap
        fill(snap)
        if let keepName { selfName = keepName }
        if let keepDir { recordings = keepDir }
        if changed { note = SettingsText.saved(to: snap.savedTo) + " " + onChanged() }
    }

    private func fill(_ snap: ConfigSnapshot) {
        recordings = snap.string("paths.recordings")
        selfName = snap.string("speakers.self_name")
        autoRecord = snap.bool("watch.auto_record")
        apps = snap.apps
        autoProcess = snap.bool("watch.auto_process")
        deleteRaw = snap.bool("output.delete_raw")
        glossary = snap.strings("asr.glossary")
        rawKeepDays = snap.int("output.raw_keep_days")
        replacements = Replacements.parse(snap.values["asr.replacements"])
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
                GlossarySection(model: model)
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

/// Термины: подсказка для Whisper и словарь замен после распознавания (для любой модели).
struct GlossarySection: View {
    @ObservedObject var model: SettingsModel

    var body: some View {
        Section {
            Text("Подсказка для Whisper").font(.headline)
            if model.glossary.isEmpty {
                Text("Список пуст.").foregroundStyle(.secondary)
            } else {
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 120), spacing: 6, alignment: .leading)], alignment: .leading, spacing: 6) {
                    ForEach(model.glossary, id: \.self) { term in
                        HStack(spacing: 4) {
                            Text(term).lineLimit(1).truncationMode(.middle)
                            Button { model.removeTerm(term) } label: { Image(systemName: "xmark.circle.fill") }
                                .buttonStyle(.plain)
                                .foregroundStyle(.secondary)
                                .disabled(model.glossaryBusy)
                                .help("Убрать «\(term)»")
                                .accessibilityLabel("Убрать \(term)")
                        }
                        .padding(.leading, 9).padding(.trailing, 5).padding(.vertical, 3)
                        .background(Capsule().fill(Color.secondary.opacity(0.15)))
                    }
                }
            }
            HStack {
                TextField("Новый термин", text: $model.newTerm, prompt: Text("например, Pelican"))
                    .onSubmit { model.addTerm() }
                Button("Добавить") { model.addTerm() }.disabled(model.glossaryBusy)
            }
            if let e = model.glossaryError {
                Text(e).font(.callout).foregroundStyle(.red).textSelection(.enabled)
            }
            if let n = model.glossaryNote {
                Label(n, systemImage: "checkmark.circle").font(.callout).foregroundStyle(.secondary)
            }
            Text("Названия и слова, которые модель должна писать правильно: \(model.glossary.count) из \(model.glossaryLimit). Список учитывает только Whisper; Parakeet и GigaAM подсказок не принимают.")
                .font(.caption).foregroundStyle(.secondary)

            Text("Замены после распознавания").font(.headline)
            if model.replacements.isEmpty {
                Text("Замен нет.").foregroundStyle(.secondary)
            } else {
                ForEach(model.replacements) { r in
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text(r.fromText).foregroundStyle(.secondary)
                        Image(systemName: "arrow.right").font(.caption).foregroundStyle(.secondary)
                        Text(r.to).fontWeight(.medium)
                        Spacer()
                        Button { model.removeReplacement(r.to) } label: { Image(systemName: "xmark.circle.fill") }
                            .buttonStyle(.plain)
                            .foregroundStyle(.secondary)
                            .disabled(model.replacementsBusy)
                            .help("Убрать замену на «\(r.to)»")
                            .accessibilityLabel("Убрать замену на \(r.to)")
                    }
                }
            }
            HStack {
                TextField("Как распознаётся", text: $model.newVariants, prompt: Text("как распознаётся: эйт-вейв, эйтвэйв"))
                    .labelsHidden()
                    .onSubmit { model.addReplacement() }
                Image(systemName: "arrow.right").foregroundStyle(.secondary)
                TextField("Как писать", text: $model.newTarget, prompt: Text("как писать: 8Wave"))
                    .labelsHidden()
                    .frame(width: 150)
                    .onSubmit { model.addReplacement() }
                Button("Добавить") { model.addReplacement() }.disabled(model.replacementsBusy)
            }
            if let e = model.replacementsError {
                Text(e).font(.callout).foregroundStyle(.red).textSelection(.enabled)
            }
            if let n = model.replacementsNote {
                Label(n, systemImage: "checkmark.circle").font(.callout).foregroundStyle(.secondary)
            }
            Text("Работает с любой моделью: после распознавания вариант заменяется правильным написанием. Совпадает слово целиком, регистр не важен, пробел и дефис равны. Падежные окончания учитываются сами: «пеликана» станет Pelican, «апельсыну» — «апельсину». Готовые стенограммы не меняются.")
                .font(.caption).foregroundStyle(.secondary)
        } header: {
            Text("Термины для распознавания")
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
        // MEETSCRIBE_SNAPSHOT — только для проверки: через 4 с окно рисуется в PNG самим приложением
        // (снимку экрана нужна «Запись экрана» у того, кто снимает, а этому способу — нет).
        if let shot = ProcessInfo.processInfo.environment["MEETSCRIBE_SNAPSHOT"] {
            Task { @MainActor [weak w] in
                try? await Task.sleep(for: .seconds(4))
                guard let v = w?.contentView, let rep = v.bitmapImageRepForCachingDisplay(in: v.bounds) else { return }
                v.cacheDisplay(in: v.bounds, to: rep)
                try? rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: shot))
            }
        }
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
        NSApp.activate(ignoringOtherApps: true)        // у приложения без значка в Dock окна сами вперёд не выходят
        w.makeKeyAndOrderFront(nil)
    }

    func windowWillClose(_ notification: Notification) {
        guard let w = notification.object as? NSWindow else { return }
        if w === settingsWindow {
            settingsModel?.commitPending()              // имя или папка, вписанные без Enter, не пропадают
            settingsModel = nil
            settingsWindow = nil
        }
        whoWindows = whoWindows.filter { $0.value !== w }
        w.contentViewController = nil                  // освобождает модель и останавливает проигрывание
    }
}
