"""Подставная служба с протоколом «чат» на этом же компьютере — для тестов и для самопроверки приложения.

Запуск отдельно: `python tests/fake_service.py [порт] [ключ]` — печатает свой адрес и отвечает итогами выдуманной
встречи; если задан ключ, с другим ключом отвечает 401.
"""
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ANSWER = """## Кратко
Обсудили поставку апельсинов. Спикер 2 обещал прислать расчёт.

## Что обсуждали
### Поставка
- Иван предложил возить из Нью-Йорка; у Спикера 2 были сомнения.

## Решения
- Берём две тонны.

## Открытые вопросы
- Не зафиксировано

## Задачи
| Кто | Что | Срок |
|---|---|---|
| Спикер 2 | прислать расчёт | пятница |"""


class Service:
    """Подставная служба: отвечает тем, что положено в .reply, и запоминает, что ей прислали."""

    def __init__(self, port: int = 0, need_key: str | None = None):
        self.requests: list[dict] = []
        self.reply = (200, {"model": "pelican-2-0801", "choices": [{"message": {"role": "assistant", "content": ANSWER},
                                                                    "finish_reason": "stop"}]})
        self.need_key = need_key
        self.headers: dict[str, str] = {}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.requests.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                       "body": json.loads(body) if body else None})
                code, payload = outer.reply
                if outer.need_key and self.headers.get("Authorization") != f"Bearer {outer.need_key}":
                    code, payload = 401, {"error": {"message": "wrong key", "code": "invalid_api_key"}}
                raw = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                for k, v in outer.headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


if __name__ == "__main__":
    svc = Service(int(sys.argv[1]) if len(sys.argv) > 1 else 0, sys.argv[2] if len(sys.argv) > 2 else None)
    print(svc.url, flush=True)
    while True:
        time.sleep(3600)
