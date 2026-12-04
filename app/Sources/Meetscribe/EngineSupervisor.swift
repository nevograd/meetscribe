import Foundation
import MeetscribeCore

/// Держит движок (`meetscribe watch --status-json`) запущенным: читает его статус, пишет журнал,
/// перезапускает после падения и сдаётся после трёх падений подряд.
@MainActor
final class EngineSupervisor {
    let config: EngineConfig
    let log: LogFile
    var onStatus: (EngineStatus) -> Void = { _ in }
    var onGaveUp: (String) -> Void = { _ in }
    var onExit: () -> Void = {}

    /// Почему движок стоит и сам не перезапустится (nil — работает или перезапускается).
    private(set) var stoppedReason: String?
    private var process: Process?
    private var readers: [PipeReader] = []
    private var policy = CrashPolicy()
    private var startedAt = Date()
    private var wantRunning = false
    private var generation = 0          // обработчики и отложенные перезапуски старого процесса не трогают новый

    init(config: EngineConfig, log: LogFile) {
        self.config = config
        self.log = log
    }

    var isRunning: Bool { process?.isRunning == true }

    func start() {
        guard !isRunning else { return }
        wantRunning = true
        stoppedReason = nil
        generation += 1
        let gen = generation
        let fm = FileManager.default
        guard fm.isExecutableFile(atPath: config.python) else {
            giveUp("не найден Python окружения: \(config.python) (нужен uv sync, см. README)")
            return
        }
        guard fm.isReadableFile(atPath: config.configPath) else {
            giveUp("нет файла настроек \(config.configPath) или нет доступа к его папке")
            return
        }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: config.python)
        p.arguments = config.arguments(["watch", "--status-json"])
        p.environment = config.environment(base: ProcessInfo.processInfo.environment)
        p.currentDirectoryURL = fm.homeDirectoryForCurrentUser
        p.standardInput = FileHandle.nullDevice
        let out = Pipe(), err = Pipe()
        p.standardOutput = out
        p.standardError = err
        let log = self.log
        readers = [
            PipeReader(out.fileHandleForReading) { [weak self] line in
                if let status = EngineStatus.parse(line: line) {
                    onMain { [weak self] in
                        guard let self, gen == self.generation else { return }
                        self.onStatus(status)
                    }
                } else if !line.isEmpty {
                    log.line("[движок, stdout] \(line)")
                }
            },
            PipeReader(err.fileHandleForReading) { line in
                if !line.isEmpty { log.line("[движок] \(line)") }
            },
        ]
        p.terminationHandler = { [weak self] proc in
            let code = proc.terminationReason == .uncaughtSignal ? -proc.terminationStatus : proc.terminationStatus
            onMain { [weak self] in self?.exited(gen: gen, code: code) }
        }
        do {
            try p.run()
        } catch {
            giveUp("не удалось запустить движок: \(error.localizedDescription)")
            return
        }
        process = p
        startedAt = Date()
        log.line("движок запущен, pid \(p.processIdentifier): \(config.python) \(p.arguments?.joined(separator: " ") ?? "")")
    }

    /// Останавливает движок и ждёт его завершения (движок по SIGTERM сам останавливает запись и дописывает файлы).
    func stop(timeout: TimeInterval = 15) {
        wantRunning = false
        generation += 1
        guard let p = process else { return }
        process = nil
        guard p.isRunning else { return }
        log.line("останавливаю движок (pid \(p.processIdentifier))")
        p.terminate()
        let deadline = Date().addingTimeInterval(timeout)
        while p.isRunning && Date() < deadline { Thread.sleep(forTimeInterval: 0.05) }
        if p.isRunning {
            log.line("движок не остановился за \(Int(timeout)) с — завершаю принудительно")
            kill(p.processIdentifier, SIGKILL)
        }
    }

    /// Перезапуск по просьбе человека или после смены настроек: счёт падений начинается заново.
    func restart() {
        stop()
        policy.reset()
        start()
    }

    private func exited(gen: Int, code: Int32) {
        guard gen == generation else { return }          // это прежний процесс: его остановили или заменили
        process = nil
        let ran = Date().timeIntervalSince(startedAt)
        log.line("движок завершился сам: код \(code), проработал \(Int(ran)) с")
        onExit()
        guard wantRunning else { return }
        switch policy.engineExited(code: code, ranFor: ran) {
        case .restart(let after):
            log.line("перезапущу движок через \(Int(after)) с (падений подряд: \(policy.crashes))")
            DispatchQueue.main.asyncAfter(deadline: .now() + after) {
                MainActor.assumeIsolated { [weak self] in
                    guard let self, self.wantRunning, gen == self.generation, !self.isRunning else { return }
                    self.start()
                }
            }
        case .giveUp(let reason):
            giveUp(reason)
        }
    }

    private func giveUp(_ reason: String) {
        wantRunning = false
        stoppedReason = reason
        log.line("движок остановлен и не будет перезапущен: \(reason)")
        onGaveUp(reason)
    }
}
