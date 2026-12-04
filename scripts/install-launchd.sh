#!/bin/bash
# Автозапуск демона при входе в систему.  Использование: scripts/install-launchd.sh [install|uninstall]
# ВАЖНО: сначала убедитесь, что `uv run meetscribe watch` работает из Терминала. Разрешения macOS
# («Запись экрана», «Микрофон») у фонового процесса могут не совпасть с терминальными — см. CLAUDE.md.
set -euo pipefail
ACTION="${1:-install}"
LABEL="ru.meetscribe.watch"
DEST="$HOME/Library/LaunchAgents/$LABEL.plist"
PROJECT="$(cd "$(dirname "$0")/.." && pwd)"
UV="$(command -v uv || true)"
VENV="${UV_PROJECT_ENVIRONMENT:-$HOME/.local/share/meetscribe-venv}"
LOG="$HOME/Library/Logs/meetscribe.log"

case "$ACTION" in
  install)
    [ -n "$UV" ] || { echo "uv не найден: brew install uv"; exit 1; }
    mkdir -p "$HOME/Library/LaunchAgents" "$(dirname "$LOG")"
    sed -e "s|__UV__|$UV|g" -e "s|__PROJECT__|$PROJECT|g" -e "s|__VENV__|$VENV|g" -e "s|__LOG__|$LOG|g" \
        "$PROJECT/launchd/$LABEL.plist.template" > "$DEST"
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$DEST"
    echo "Установлено. Лог: $LOG"
    ;;
  uninstall)
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    rm -f "$DEST"
    echo "Удалено."
    ;;
  *) echo "Использование: $0 [install|uninstall]"; exit 2 ;;
esac
