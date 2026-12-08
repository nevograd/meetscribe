"""Подставная программа связки ключей для тестов: хранит записи в файле FAKE_KEYCHAIN_FILE.

Понимает те же вызовы, что делает meetscribe.keys: чтение (find-generic-password … -w), запись командой в stdin
(режим -i) и удаление. Каждый вызов пишет свои аргументы в FAKE_KEYCHAIN_FILE + ".argv" — тест проверяет, что
ключа в аргументах процесса нет.
"""
import json
import os
import shlex
import sys

STORE = os.environ["FAKE_KEYCHAIN_FILE"]


def load() -> dict:
    try:
        with open(STORE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save(data: dict) -> None:
    with open(STORE, "w", encoding="utf-8") as f:
        json.dump(data, f)


def opt(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


def main(argv: list[str]) -> int:
    with open(STORE + ".argv", "a", encoding="utf-8") as f:
        f.write(json.dumps(argv) + "\n")
    data = load()
    if argv[:1] == ["-i"]:
        for line in sys.stdin.read().splitlines():
            args = shlex.split(line)
            if args[:1] == ["add-generic-password"] and os.environ.get("FAKE_KEYCHAIN_LOCKED") != "1":
                data[f"{opt(args, '-s')}/{opt(args, '-a')}"] = opt(args, "-w")
        save(data)
        return 0                                    # как у настоящей программы: 0, даже если команда не удалась
    key = f"{opt(argv, '-s')}/{opt(argv, '-a')}"
    if argv[0] == "find-generic-password":
        if key not in data:
            print("The specified item could not be found in the keychain.", file=sys.stderr)
            return 44
        print(data[key])
        return 0
    if argv[0] == "delete-generic-password":
        if key not in data:
            return 44
        del data[key]
        save(data)
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
