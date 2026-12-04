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
    private let notifications: (@escaping @MainActor (String) -> Void) -> Void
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
    @Published var notifyText = ""
    /// Показан ли вопрос «точно удалять сырые дорожки?». Держим в модели, а не в @State: с одними
    /// Command Line Tools макрос @State не собирается (нет плагина SwiftUIMacros).
    @Published var confirmDeleteRaw = false

    // Модель распознавания
    let downloads: ModelDownloads
    @Published var models: [AsrModel] = []
    @Published var modelsError: String?
    @Published var modelNote: String?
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
         notifications: @escaping (@escaping @MainActor (String) -> Void) -> Void, onChanged: @escaping () -> String) {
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
        EngineCLI.async(config, ["config", "set", key, value]) { [weak self] out in self?.apply(out, changed: true) }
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
        }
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

    private func apply(_ out: CLIOutput, changed: Bool) {
        guard let snap = out.decode(ConfigSnapshot.self) else {
            error = out.failure
            if let old = snapshot { fill(old) }           // вернуть переключатели к тому, что реально в файле
            return
        }
        error = nil
        snapshot = snap
        fill(snap)
        if changed { note = "Сохранено в config.toml. " + onChanged() }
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
        notifications { [weak self] text in self?.notifyText = text }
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
        Form {
            if let error = model.error {
                Section { Text(error).foregroundStyle(.red).textSelection(.enabled) }
            }
            if let note = model.note {
                Section { Label(note, systemImage: "checkmark.circle").foregroundStyle(.secondary) }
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
                        .onSubmit { model.set("paths.recordings", model.recordings) }
                    Button("Выбрать…") { model.chooseFolder() }
                }
                if let dir = model.snapshot?.string("recordings_dir") {
                    Text(dir).font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                }
            }
            Section("Стенограмма") {
                Toggle("Делать стенограмму сразу после встречи", isOn: toggle(\.autoProcess, "watch.auto_process"))
                TextField("Моё имя в стенограмме", text: $model.selfName)
                    .onSubmit { model.set("speakers.self_name", model.selfName) }
                Toggle("Удалять сырые дорожки после обработки",
                       isOn: Binding(get: { model.deleteRaw }, set: { on in
                           if on { model.confirmDeleteRaw = true } else { model.deleteRaw = false; model.set("output.delete_raw", "false") }
                       }))
                Text("Сырые дорожки — mic.wav и system.wav, около 575 МБ на час встречи. Без них остаётся общий mp3; заново разобрать, кто говорил, будет нельзя.")
                    .font(.caption).foregroundStyle(.secondary)
                Text(RawRetention.caption(days: model.rawKeepDays))
                    .font(.caption).foregroundStyle(.secondary)
            }
            ModelsSection(model: model, downloads: model.downloads)
            GlossarySection(model: model)
            PeopleSection(model: model)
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
                LabeledContent("Уведомления") { Text(model.notifyText).foregroundStyle(.secondary) }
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
                LabeledContent("Python движка") { Text(model.pythonPath).font(.caption).textSelection(.enabled) }
                LabeledContent("Журнал") { Text(model.logPath).font(.caption).textSelection(.enabled) }
            }
        }
        .formStyle(.grouped)
        .frame(minWidth: 600, minHeight: 560)
        .onAppear { model.load() }
        .confirmationDialog("Удалять сырые дорожки после каждой обработки?", isPresented: $model.confirmDeleteRaw) {
            Button("Удалять", role: .destructive) { model.deleteRaw = true; model.set("output.delete_raw", "true") }
            Button("Не удалять", role: .cancel) { model.deleteRaw = false }
        } message: {
            Text("mic.wav и system.wav будут удаляться безвозвратно сразу после успешной обработки. Останутся mp3 и стенограмма.")
        }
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
            if let e = model.modelsError ?? downloads.error {
                Text(e).font(.callout).foregroundStyle(.red).textSelection(.enabled)
            }
            if let n = model.modelNote ?? downloads.note {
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
    var notifications: (@escaping @MainActor (String) -> Void) -> Void = { $0("") }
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
        // MEETSCRIBE_SETTINGS_HEIGHT — только для проверки: высокое окно целиком попадает на один снимок.
        let height = ProcessInfo.processInfo.environment["MEETSCRIBE_SETTINGS_HEIGHT"].flatMap(Double.init) ?? 760
        let w = makeWindow("Настройки Meetscribe", NSSize(width: 660, height: height), SettingsView(model: model))
        w.identifier = NSUserInterfaceItemIdentifier("settings")
        settingsWindow = w
        bring(w)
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
        if w === settingsWindow { settingsWindow = nil }
        whoWindows = whoWindows.filter { $0.value !== w }
        w.contentViewController = nil                  // освобождает модель и останавливает проигрывание
    }
}
