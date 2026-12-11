import AppKit
import Foundation
import MeetscribeCore

/// Выполнить на главном потоке (обработчики труб, процессов и уведомлений приходят с фоновых).
func onMain(_ body: @escaping @MainActor () -> Void) {
    DispatchQueue.main.async { MainActor.assumeIsolated(body) }
}

/// Журнал оболочки и движка: ~/Library/Logs/Meetscribe/meetscribe.log. В него идёт stderr движка
/// (ход записи и обработки) и действия оболочки. Текста стенограмм в журнале нет.
final class LogFile: @unchecked Sendable {
    let url: URL
    private let queue = DispatchQueue(label: "meetscribe.log")
    private var handle: FileHandle?
    private let stamp: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyy-MM-dd HH:mm:ss"
        return f
    }()

    init(url: URL, maxBytes: Int = 5_000_000) {
        self.url = url
        let fm = FileManager.default
        try? fm.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        if let size = (try? fm.attributesOfItem(atPath: url.path))?[.size] as? Int, size > maxBytes {
            let old = url.appendingPathExtension("1")          // один предыдущий файл, старше не храним
            try? fm.removeItem(at: old)
            try? fm.moveItem(at: url, to: old)
        }
        if !fm.fileExists(atPath: url.path) { fm.createFile(atPath: url.path, contents: nil) }
        handle = try? FileHandle(forWritingTo: url)
        _ = try? handle?.seekToEnd()
    }

    static var standard: URL {
        FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/Meetscribe/meetscribe.log")
    }

    func line(_ text: String) {
        queue.async { [self] in
            let data = Data("\(stamp.string(from: Date())) \(text)\n".utf8)
            try? handle?.write(contentsOf: data)
        }
    }

    /// Дождаться записи всего, что уже отправлено (перед выходом).
    func flush() { queue.sync { try? handle?.synchronize() } }
}

/// Читает трубу дочернего процесса построчно.
final class PipeReader: @unchecked Sendable {
    private var buffer = LineBuffer()

    init(_ handle: FileHandle, onLine: @escaping @Sendable (String) -> Void) {
        handle.readabilityHandler = { [self] h in
            let data = h.availableData
            if data.isEmpty {                       // труба закрыта: процесс завершился
                h.readabilityHandler = nil
                if let rest = buffer.flush() { onLine(rest) }
                return
            }
            for line in buffer.feed(data) { onLine(line) }
        }
    }
}

struct CLIOutput: Sendable {
    let code: Int32
    let stdout: Data
    let stderr: String

    /// Текст ошибки для показа человеку.
    var failure: String {
        let text = stderr.trimmingCharacters(in: .whitespacesAndNewlines)
        return text.isEmpty ? "команда завершилась с кодом \(code)" : String(text.suffix(600))
    }

    func decode<T: Decodable>(_ type: T.Type) -> T? {
        guard code == 0 else { return nil }
        return try? JSONDecoder().decode(type, from: stdout)
    }

    /// Ответ команды, которая и при отказе (код 1) печатает JSON с причиной, — например, проверка подключения.
    func decodeAnyCode<T: Decodable>(_ type: T.Type) -> T? {
        try? JSONDecoder().decode(type, from: stdout)
    }
}

/// Разовые команды движку: `python -m meetscribe --config … <команда>`. Все правила — в Python,
/// оболочка только спрашивает и показывает.
enum EngineCLI {
    private final class Box: @unchecked Sendable { var data = Data() }

    /// input — что отдать команде в stdin (ключ службы: в аргументах он был бы виден в списке процессов).
    static func run(_ config: EngineConfig, _ args: [String], input: Data? = nil) -> CLIOutput {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: config.python)
        p.arguments = config.arguments(args)
        p.environment = config.environment(base: ProcessInfo.processInfo.environment)
        p.currentDirectoryURL = FileManager.default.homeDirectoryForCurrentUser
        let stdin = input == nil ? nil : Pipe()
        p.standardInput = stdin ?? FileHandle.nullDevice
        let out = Pipe(), err = Pipe()
        p.standardOutput = out
        p.standardError = err
        do {
            try p.run()
        } catch {
            return CLIOutput(code: -1, stdout: Data(),
                             stderr: "не удалось запустить \(config.python): \(error.localizedDescription)")
        }
        if let stdin, let input {                      // несколько десятков байт: в трубу помещаются целиком
            try? stdin.fileHandleForWriting.write(contentsOf: input)
            try? stdin.fileHandleForWriting.close()
        }
        let errBox = Box()
        let group = DispatchGroup()
        group.enter()
        DispatchQueue.global().async {                 // обе трубы читаем одновременно, иначе можно зависнуть
            errBox.data = err.fileHandleForReading.readDataToEndOfFile()
            group.leave()
        }
        let outData = out.fileHandleForReading.readDataToEndOfFile()
        group.wait()
        p.waitUntilExit()
        return CLIOutput(code: p.terminationStatus, stdout: outData, stderr: String(decoding: errBox.data, as: UTF8.self))
    }

    static func async(_ config: EngineConfig, _ args: [String], input: Data? = nil,
                      _ done: @escaping @MainActor (CLIOutput) -> Void) {
        DispatchQueue.global(qos: .userInitiated).async {
            let result = run(config, args, input: input)
            onMain { done(result) }
        }
    }
}

/// Разрешения macOS, которые нужны приложению (и движку, работающему от его имени).
enum SystemPermissions {
    static var screenRecording: Bool { CGPreflightScreenCaptureAccess() }

    static func openSettings(_ pane: String) {
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?\(pane)") {
            NSWorkspace.shared.open(url)
        }
    }

    /// Системные настройки → Уведомления, сразу на Meetscribe (если macOS поймёт `id`; иначе — общий список).
    static func openNotificationSettings() {
        let id = Bundle.main.bundleIdentifier.map { "?id=\($0)" } ?? ""
        if let url = URL(string: "x-apple.systempreferences:com.apple.Notifications-Settings.extension\(id)") {
            NSWorkspace.shared.open(url)
        }
    }
}
