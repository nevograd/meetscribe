"""Модули, которые Claude запускает в Linux-песочнице чата, обязаны оставаться на стандартной библиотеке."""
import ast
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "meetscribe"
STDLIB_ONLY = ["voices.py", "naming.py", "render.py", "status.py", "util.py", "models.py", "merge.py",
               # добавлены вместе с приложением: управление демоном и уровни дорожек тоже без моделей
               "control.py", "levels.py",
               # словарь замен: чистая работа со словами, пригодится и без моделей
               "replacements.py", "retention.py",
               # итоги встречи: от него зависит naming.py (имя спикера подставляется и в готовые итоги),
               # а ему нужны ключи служб (связка ключей macOS через её программу)
               "minutes.py", "keys.py",
               # имя папки встречи «дата время — тема»: от него зависят status, minutes и команда retitle из чата
               "titles.py",
               # память, шаги обработки и очередь: от них зависит minutes.py, а очередь смотрят и из чата
               "resources.py", "stages.py", "jobqueue.py"]


def test_stdlib_only():
    for name in STDLIB_ONLY:
        tree = ast.parse((SRC / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                mods = [node.module.split(".")[0]]
            for m in mods:
                assert m in sys.stdlib_module_names or m == "__future__", f"{name}: сторонний импорт {m}"
