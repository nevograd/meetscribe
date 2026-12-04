#!/bin/zsh
# Тесты оболочки (разбор JSON-статуса движка, тексты, правило перезапуска). Запуск: app/test.sh
# Папка сборки — вне ~/Documents (iCloud), как и окружение Python.
set -euo pipefail
cd "$(dirname "$0")"
BUILD_DIR="${MEETSCRIBE_APP_BUILD:-$HOME/.cache/meetscribe-app-build}"
args=(--scratch-path "$BUILD_DIR")
# С одними Command Line Tools (без Xcode) SwiftPM не находит плагин макросов Swift Testing
# («plugin for module 'TestingMacros' not found») — подсказываем путь явно.
plugins="$(dirname "$(xcrun -f swiftc)")/../lib/swift/host/plugins/testing"
[[ -d "$plugins" ]] && args+=(-Xswiftc -plugin-path -Xswiftc "${plugins:A}")
swift test "${args[@]}" "$@"
