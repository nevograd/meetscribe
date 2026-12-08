import Foundation
import MeetscribeCore

/// Скачивание моделей — распознавания и той, что пишет итоги (`meetscribe models download <модель> --progress-json`).
///
/// Живёт дольше окна настроек: окно можно закрыть, скачивание продолжится, а когда модель скачается,
/// она сама станет выбранной — человек нажал «Скачать и выбрать» именно за этим. Одновременно качается
/// одна модель. Веса идут из каталога моделей в его обычный кэш (~/.cache/huggingface); наружу ничего не уходит.
@MainActor
final class ModelDownloads: ObservableObject {
    @Published private(set) var activeID: String?
    @Published private(set) var activeTitle = ""
    /// Модель последнего скачивания (идущего или законченного): по ней раздел настроек узнаёт «своё» сообщение.
    @Published private(set) var lastID: String?
    @Published private(set) var progress: DownloadProgress?
    @Published private(set) var error: String?
    @Published private(set) var note: String?
    /// Скачивание закончилось (удачно или нет): окно настроек перечитывает список моделей.
    var onFinished: () -> Void = {}

    private let config: EngineConfig
    private let log: (String) -> Void
    private var process: Process?
    private var readers: [PipeReader] = []
    private var errTail: [String] = []
    private var failure: String?
    private var cancelled = false
    private var generation = 0

    init(config: EngineConfig, log: @escaping (String) -> Void) {
        self.config = config
        self.log = log
    }

    /// select — после скачивания записать в настройки `key = value` (по умолчанию — выбрать модель распознавания;
    /// у модели для итогов встречи это `summary.backend = local`).
    func start(_ model: AsrModel, select: Bool, key: String = "asr.backend", value: String? = nil) {
        guard activeID == nil else { return }
        generation += 1
        let gen = generation
        let id = model.id
        error = nil
        note = nil
        failure = nil
        errTail = []
        cancelled = false
        let p = Process()
        p.executableURL = URL(fileURLWithPath: config.python)
        p.arguments = config.arguments(["models", "download", id, "--progress-json"])
        p.environment = config.environment(base: ProcessInfo.processInfo.environment)
        p.currentDirectoryURL = FileManager.default.homeDirectoryForCurrentUser
        p.standardInput = FileHandle.nullDevice
        let out = Pipe(), err = Pipe()
        p.standardOutput = out
        p.standardError = err
        readers = [
            PipeReader(out.fileHandleForReading) { [weak self] line in
                guard let step = DownloadProgress.parse(line: line) else { return }
                onMain { [weak self] in self?.step(step, gen: gen) }
            },
            PipeReader(err.fileHandleForReading) { [weak self] line in
                // Полосы прогресса библиотеки приходят одной «строкой» с \r — берём последний кусок.
                let text = (line.split(separator: "\r").last.map(String.init) ?? "").trimmingCharacters(in: .whitespaces)
                guard !text.isEmpty else { return }
                onMain { [weak self] in self?.stderrLine(text, gen: gen) }
            },
        ]
        p.terminationHandler = { [weak self] proc in
            let code = proc.terminationReason == .uncaughtSignal ? -proc.terminationStatus : proc.terminationStatus
            // Небольшая задержка: последние строки из труб приходят отдельными событиями и могут отстать от выхода.
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) {
                MainActor.assumeIsolated { [weak self] in
                    self?.exited(model, select: select, key: key, value: value ?? id, code: code, gen: gen)
                }
            }
        }
        do {
            try p.run()
        } catch {
            self.error = "Не удалось запустить скачивание: \(error.localizedDescription)"
            readers = []
            return
        }
        process = p
        activeID = id
        lastID = id
        activeTitle = model.title
        progress = DownloadProgress(model: id, phase: "download")
        log("скачивание модели \(id): начато, pid \(p.processIdentifier)")
    }

    /// Отмена: движок по SIGTERM убирает недокачанные файлы и выходит.
    func cancel() {
        guard let p = process, p.isRunning else { return }
        cancelled = true
        log("скачивание модели \(activeID ?? "?"): отмена")
        p.terminate()
    }

    private func step(_ step: DownloadProgress, gen: Int) {
        guard gen == generation, activeID != nil else { return }
        switch step.phase {
        case "error": failure = step.message
        case "download", "done": progress = step
        default: break
        }
    }

    private func stderrLine(_ text: String, gen: Int) {
        guard gen == generation else { return }
        errTail.append(text)
        if errTail.count > 5 { errTail.removeFirst(errTail.count - 5) }
    }

    private func exited(_ model: AsrModel, select: Bool, key: String, value: String, code: Int32, gen: Int) {
        guard gen == generation else { return }
        process = nil
        readers = []
        activeID = nil
        progress = nil
        log("скачивание модели \(model.id): код \(code)")
        if cancelled {
            note = "Скачивание «\(model.title)» отменено, недокачанные файлы убраны."
            onFinished()
            return
        }
        guard code == 0 else {
            error = "«\(model.title)» не скачалась: " + (failure ?? errTail.last ?? "код \(code)")
            onFinished()
            return
        }
        guard select else {
            note = "«\(model.title)» скачана."
            onFinished()
            return
        }
        EngineCLI.async(config, ["config", "set", key, value]) { [weak self] out in
            guard let self else { return }
            if out.code == 0 {
                self.note = "«\(model.title)» скачана и выбрана. "
                    + (key == "asr.backend" ? "Действует со следующей обработки." : "Действует со следующих итогов.")
                self.log("настройка после скачивания: \(key) = \(value)")
            } else {
                self.error = "«\(model.title)» скачана, но выбрать её не удалось: \(out.failure)"
            }
            self.onFinished()
        }
    }
}
