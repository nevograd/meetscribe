#!/bin/zsh
# Собирает Meetscribe.app, подписывает и ставит в ~/Applications. Нужны только Command Line Tools.
#   app/build.sh               собрать, подписать, установить
#   app/build.sh --no-install  только собрать (приложение останется в папке сборки)
# Пути к Python движка и к config.toml вписываются в Info.plist приложения.
# Bundle ID: переменная MEETSCRIBE_BUNDLE_ID или файл app/build.local.env (в git не попадает) со строкой
#   MEETSCRIBE_BUNDLE_ID=com.example.meetscribe
# Разрешения macOS привязаны к bundle ID и подписи: сменится ID — приложение станет для системы новым.
set -euo pipefail
cd "$(dirname "$0")"
APP_SRC="$PWD"
PROJECT="${APP_SRC:h}"
BUILD_DIR="${MEETSCRIBE_APP_BUILD:-$HOME/.cache/meetscribe-app-build}"      # вне ~/Documents (iCloud)
PYTHON="${MEETSCRIBE_PYTHON:-${UV_PROJECT_ENVIRONMENT:-$HOME/.local/share/meetscribe-venv}/bin/python}"
CONFIG="${MEETSCRIBE_CONFIG:-$PROJECT/config.toml}"
IDENTITY="Meetscribe Local"
if [[ -z "${MEETSCRIBE_BUNDLE_ID:-}" && -f "$APP_SRC/build.local.env" ]]; then
    source "$APP_SRC/build.local.env"
fi
BUNDLE_ID="${MEETSCRIBE_BUNDLE_ID:-local.meetscribe.app}"
VERSION="0.1.0"
STAGE="$BUILD_DIR/Meetscribe.app"
DEST="$HOME/Applications/Meetscribe.app"

# Уже установленное приложение с другим bundle ID не заменяем: macOS сочла бы сборку новым приложением,
# и выданные разрешения («Запись экрана», «Микрофон») пришлось бы выдавать заново.
if [[ "${1:-}" != "--no-install" && -f "$DEST/Contents/Info.plist" ]]; then
    OLD_ID="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$DEST/Contents/Info.plist" 2>/dev/null || true)"
    if [[ -n "$OLD_ID" && "$OLD_ID" != "$BUNDLE_ID" ]]; then
        echo "У установленного приложения bundle ID $OLD_ID, а собирается $BUNDLE_ID." >&2
        echo "Чтобы сохранить разрешения, впишите в app/build.local.env строку: MEETSCRIBE_BUNDLE_ID=$OLD_ID" >&2
        echo "Если ID меняете намеренно — сначала удалите $DEST." >&2
        exit 1
    fi
fi

[[ -x "$PYTHON" ]] || { echo "нет Python окружения: $PYTHON (сначала uv sync, см. README)" >&2; exit 1; }
[[ -f "$CONFIG" ]] || { echo "нет файла настроек: $CONFIG" >&2; exit 1; }
"$PYTHON" -c "import meetscribe" 2>/dev/null || { echo "в окружении $PYTHON не установлен meetscribe (uv sync)" >&2; exit 1; }

echo "== сборка (первая — около минуты)"
BUILD_LOG="$BUILD_DIR/last-build.log"
mkdir -p "$BUILD_DIR"
if ! swift build -c release --scratch-path "$BUILD_DIR" --product Meetscribe > "$BUILD_LOG" 2>&1; then
    # Ошибка сборки — стоп: иначе в приложение попал бы исполняемый файл от прошлой удачной сборки.
    grep -vE "^\[[0-9]+ ?/ ?[0-9]+\]|search path '.*' not found" "$BUILD_LOG" | sed -E $'s/\x1b\\[[0-9;]*m//g' | grep -E "error" | sort -u | head -30 >&2
    echo "СБОРКА НЕ УДАЛАСЬ. Полный вывод: $BUILD_LOG" >&2
    exit 1
fi
grep -E "warning: |Build complete" "$BUILD_LOG" | grep -v "search path" | sort -u | head -20 || true
BIN="$(swift build -c release --scratch-path "$BUILD_DIR" --show-bin-path)/Meetscribe"
[[ -x "$BIN" ]] || { echo "сборка не удалась: нет $BIN" >&2; exit 1; }

echo "== упаковка"
rm -rf "$STAGE"
mkdir -p "$STAGE/Contents/MacOS" "$STAGE/Contents/Resources"
cp "$BIN" "$STAGE/Contents/MacOS/Meetscribe"
PLIST="$STAGE/Contents/Info.plist"
cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleIdentifier</key><string>$BUNDLE_ID</string>
    <key>CFBundleName</key><string>Meetscribe</string>
    <key>CFBundleDisplayName</key><string>Meetscribe</string>
    <key>CFBundleExecutable</key><string>Meetscribe</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
    <key>CFBundleDevelopmentRegion</key><string>ru</string>
    <key>CFBundleShortVersionString</key><string>$VERSION</string>
    <key>CFBundleVersion</key><string>$(date +%Y%m%d.%H%M%S)</string>
    <key>LSMinimumSystemVersion</key><string>14.0</string>
    <key>LSUIElement</key><true/>
    <key>NSHighResolutionCapable</key><true/>
    <key>NSPrincipalClass</key><string>NSApplication</string>
    <key>NSMicrophoneUsageDescription</key>
    <string>Meetscribe записывает ваш голос на встречах. Запись остаётся на этом Mac.</string>
    <key>NSDocumentsFolderUsageDescription</key>
    <string>В папке «Документы» лежат записи встреч, стенограммы и настройки Meetscribe.</string>
    <key>NSCalendarsFullAccessUsageDescription</key>
    <string>Meetscribe берёт тему встречи из события календаря, чтобы назвать папку записи. Календарь остаётся на этом Mac.</string>
    <key>NSCalendarsUsageDescription</key>
    <string>Meetscribe берёт тему встречи из события календаря, чтобы назвать папку записи. Календарь остаётся на этом Mac.</string>
</dict>
</plist>
PLIST
plutil -insert MeetscribePython -string "$PYTHON" "$PLIST"       # plutil сам экранирует пути
plutil -insert MeetscribeConfig -string "$CONFIG" "$PLIST"
plutil -lint "$PLIST" >/dev/null

echo "== подпись"
if security find-certificate -c "$IDENTITY" >/dev/null 2>&1; then
    codesign --force --sign "$IDENTITY" --identifier "$BUNDLE_ID" "$STAGE"
    SIGNED="сертификатом «$IDENTITY» (разрешения macOS переживут пересборку)"
else
    codesign --force --sign - --identifier "$BUNDLE_ID" "$STAGE"
    SIGNED="БЕЗ сертификата (ad-hoc)"
    echo
    echo "!!! Сертификата «$IDENTITY» нет — подпись временная."
    echo "!!! После каждой пересборки macOS будет считать приложение новым и заново спрашивать разрешения."
    echo "!!! Один раз выполните app/make-cert.sh и повторите app/build.sh — ДО выдачи разрешений."
    echo
fi
codesign --verify --strict "$STAGE"
echo "подписано: $SIGNED"
codesign -d -r- "$STAGE" 2>&1 | grep designated | sed -E 's/H"[0-9a-f]+"/H"…"/' || true

if [[ "${1:-}" == "--no-install" ]]; then
    echo "собрано: $STAGE (не установлено)"
    exit 0
fi

echo "== установка"
if pgrep -f "$DEST/Contents/MacOS/Meetscribe" >/dev/null 2>&1; then
    echo "Meetscribe сейчас запущен. Выйдите из него (значок в строке меню -> Выход) и повторите." >&2
    echo "Собранная версия лежит в $STAGE" >&2
    exit 1
fi
mkdir -p "$HOME/Applications"
rm -rf "$DEST"
ditto "$STAGE" "$DEST"
codesign --verify --strict "$DEST"
echo "установлено: $DEST"
echo "Python движка: $PYTHON"
echo "настройки:     $CONFIG"
echo "Запуск: open \"$DEST\"   (журнал: ~/Library/Logs/Meetscribe/meetscribe.log)"
