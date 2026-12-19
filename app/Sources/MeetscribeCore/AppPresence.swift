import Foundation

/// Как приложение видно в системе. Без открытых окон — только значок в строке меню (в Dock и в Cmd+Tab
/// его нет). Пока открыто хоть одно окно («Настройки», «Кто это?», «Что это за слово?») — обычное
/// приложение: окно находится по Cmd+Tab, когда ушёл в другое приложение.
public enum AppPresence: Equatable, Sendable {
    case menuBarOnly
    case regular

    public static func forOpenWindows(_ count: Int) -> AppPresence {
        count > 0 ? .regular : .menuBarOnly
    }
}
