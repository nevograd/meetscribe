"""Проход локальной языковой модели по готовой стенограмме в режиме «список правок».

Модель текст не переписывает. Ей показывают глоссарий и пронумерованные реплики блоками примерно по пять
минут, а она возвращает JSON-массив правок: [{"id": номер реплики, "from": "как написано", "to": "как надо"}].
Программа применяет правку, только если:
  - "to" — термин или имя из глоссария (для русского слова допускается падежное окончание);
  - "from" стоит в этой реплике слово в слово и не длиннее четырёх слов;
  - слово хоть сколько-то похоже на термин по звучанию (min_score) и не входит в исключения.
Остальное отклоняется и записывается в fixes.json со статусом rejected. Ответ не разобрался как JSON —
один повтор, затем блок пропускается.

Модель работает на этом Mac: через mlx-lm (backend = "mlx") или через локальный сервер на этом же Mac
(backend = "server": адрес обязан быть 127.0.0.1 / localhost). Наружу текст встречи отсюда не уходит.
По умолчанию проход выключен ([postprocess.llm] enabled = false).
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from .. import replacements as repl
from ..glossary import Glossary
from ..util import nfc
from .glossary_fix import find_word as _find, heard_ending as _ending, similarity, sound_key

MAX_FROM_WORDS = 4
MAX_FROM_CHARS = 40
MAX_ANSWER_TOKENS = 900
LOOPBACK = ("localhost", "127.0.0.1", "::1")

SYSTEM = """Ты проверяешь стенограмму рабочей встречи. Её написала программа распознавания речи: названия \
и английские термины она записала на слух русскими буквами и исказила, имена иногда тоже.
Тебе дают глоссарий — список правильных написаний — и пронумерованные реплики.
Найди в репликах слова, которые по звучанию и по смыслу являются терминами или именами из глоссария, но \
записаны неверно. Верни только JSON-массив правок:
[{"id": номер реплики, "from": "слово или слова из реплики, буква в букву", "to": "написание из глоссария"}]
Правила:
- "to" — только написание из глоссария; русское слово или имя ставь в том падеже, который нужен в реплике;
- "from" — не больше четырёх слов подряд, ровно так, как они стоят в реплике;
- не исправляй грамматику, пунктуацию, обычные слова и то, что уже написано правильно;
- сомневаешься — не правь;
- править нечего — верни [].
Пример. Глоссарий: Pelican, walnut. Реплика: [7] Выкатили в пеликен, а волнат подождёт, наверное.
Ответ: [{"id": 7, "from": "пеликен", "to": "Pelican"}, {"id": 7, "from": "волнат", "to": "walnut"}]
Ничего, кроме JSON, не пиши."""
RETRY = "\n\nПрошлый ответ не был JSON-массивом. Ответь только JSON-массивом правок, без пояснений."


class LlmFixError(Exception):
    pass


# ---- блоки и запрос -------------------------------------------------------------------------------------

def blocks(utterances: list[dict], block_s: float = 300.0, overlap: int = 3, min_words: int = 4) -> list[dict]:
    """Режет встречу на блоки по времени. В блоке — номера реплик (с 1), которые модель может править, и
    номера нескольких предыдущих — только для контекста. Короткие реплики («угу», «да, давай») не отправляются."""
    long = [i + 1 for i, u in enumerate(utterances) if len(u["text"].split()) >= max(min_words, 1)]
    out: list[dict] = []
    cur: list[int] = []
    start = None
    for n in long:
        t = utterances[n - 1]["start"]
        if cur and t - start >= block_s:
            out.append({"ids": cur})
            cur = []
        if not cur:
            start = t
        cur.append(n)
    if cur:
        out.append({"ids": cur})
    for k, block in enumerate(out):
        block["context"] = out[k - 1]["ids"][-overlap:] if k and overlap > 0 else []
    return out


def prompt(block: dict, texts: list[str], glossary: Glossary) -> str:
    lines = ["Глоссарий.", "Термины: " + ", ".join(glossary.canonicals())]
    if glossary.people:
        lines.append("Имена: " + ", ".join(glossary.people))
    hints = glossary.context_map()
    if hints:
        # обычные слова, которыми иногда называют термин: программа их сама не заменяет — решает смысл реплики
        lines.append("Обычные слова, которыми иногда называют термин (правь, только если по смыслу речь о термине): "
                     + ", ".join(f"{alias} -> {term}" for alias, term in hints.items()))
    if block["context"]:
        lines += ["", "Предыдущие реплики — только для понимания, их не правь:"]
        lines += [f"[{n}] {texts[n - 1]}" for n in block["context"]]
    lines += ["", "Реплики:"]
    lines += [f"[{n}] {texts[n - 1]}" for n in block["ids"]]
    return "\n".join(lines)


def parse_answer(text: str) -> list[dict] | None:
    """JSON-массив правок из ответа модели; None — ответ не разобрался."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).split("</think>")[-1]
    a, b = text.find("["), text.rfind("]")
    if a < 0:
        return None
    try:
        data = json.loads(text[a:b + 1]) if b > a else None
    except ValueError:
        data = None
    if data is None:                                         # ответ оборвался на пределе длины: берём целые правки
        cut = text.rfind("}")
        if a < 0 or cut <= a:
            return None
        try:
            data = json.loads(text[a:cut + 1] + "]")
        except ValueError:
            return None
    if not isinstance(data, list) or not all(isinstance(x, dict) for x in data):
        return None
    return data


# ---- проверка и применение одной правки -----------------------------------------------------------------

_CYR = re.compile(r"[а-яё]")
_TAIL = re.compile(r"[аеиоуыэюяйь]+$")


_CASE_ENDINGS = ("ами", "ями", "ом", "ем", "ой", "ей", "ов", "ев", "ам", "ям", "ах", "ях")


def _stem(word: str) -> str:
    """Основа русского слова для сравнения падежных форм: «матвею», «матвеем» и «матвей» -> «андр»."""
    for e in _CASE_ENDINGS:
        if word.endswith(e) and len(word) - len(e) >= 3:
            word = word[:-len(e)]
            break
    return _TAIL.sub("", word)


def _target(to: str, glossary: Glossary) -> tuple[str, str] | None:
    """(правильное написание из глоссария, как записать в текст) или None, если такого в глоссарии нет.

    Русское слово или имя модель может вернуть в падеже («Матвею», «апельсина») — такая форма принимается,
    если основа та же, что у написания из глоссария."""
    allowed = glossary.allowed()
    key = repl.norm(to)
    if key in allowed:
        return allowed[key], allowed[key]
    if not _CYR.search(key) or " " in key:
        return None
    stem = _stem(key)
    for canon_key, canon in allowed.items():
        if (_CYR.search(canon_key) and len(stem) >= 3 and stem == _stem(canon_key)
                and abs(len(key) - len(canon_key)) <= 3):
            return canon, (to[:1].upper() + to[1:] if canon[:1].isupper() else to)
    return None


def _score(heard: str, term: str) -> float:
    """Сходство услышанного с термином по звучанию; у услышанного пробуется и форма без падежного окончания."""
    key = sound_key(term)
    low = repl.norm(heard)
    best = similarity(sound_key(low), key)
    for e in repl.ENDINGS:
        if low.endswith(e) and len(low) - len(e) >= 3:
            best = max(best, similarity(sound_key(low[:-len(e)]), key))
    if _CYR.search(repl.norm(term)):
        best = max(best, similarity(sound_key(_stem(low)), sound_key(_stem(repl.norm(term)))))
    return best


_NOUN_ENDINGS = frozenset(("", "а", "я", "у", "ю", "е", "и", "ы", "о", "й", "ь", "ой", "ей", "ою", "ею", "ом", "ем",
                           "ам", "ям", "ами", "ями", "ах", "ях", "ов", "ев"))


def _context_alias(heard: str, term: str, glossary: Glossary) -> bool:
    """Услышанное — вариант «только по смыслу» этого термина (сам или с падежным окончанием)."""
    hints = glossary.context_map()
    low = repl.norm(heard)
    if hints.get(low) == term:
        return True
    return any(low.endswith(e) and len(low) - len(e) >= 3 and hints.get(low[:-len(e)]) == term for e in repl.ENDINGS)


def _case_form(heard: str, term: str) -> bool:
    """Услышанное — это термин в какой-то падежной форме: «матвея» при «матвей», «марию» при «мария»."""
    base = term[:-1] if term[-1] in "аяйьоеиыу" else term
    return len(base) >= 3 and heard.startswith(base) and heard[len(base):] in _NOUN_ENDINGS


def check(item: dict, own: set[int], texts: list[str], glossary: Glossary, min_score: float) -> dict:
    """Решение по одной правке модели: {"status": applied|rejected|skip, ...}."""
    n, heard, to = item.get("id"), item.get("from"), item.get("to")
    if isinstance(n, str) and n.strip().isdigit():
        n = int(n)
    rec = {"utterance": n if isinstance(n, int) else None, "from": heard if isinstance(heard, str) else "",
           "to": to if isinstance(to, str) else "", "term": None, "reason": "llm", "score": None,
           "status": "rejected"}
    if not isinstance(n, int) or isinstance(n, bool) or n not in own:
        return {**rec, "note": "нет такой реплики в блоке"}
    if not isinstance(heard, str) or not isinstance(to, str) or not heard.strip() or not to.strip():
        return {**rec, "note": "правка записана не по форме"}
    heard, to = nfc(" ".join(heard.split())), nfc(" ".join(to.split()))
    rec.update({"from": heard, "to": to})
    if heard == to:
        return {**rec, "status": "skip"}                     # модель повторила слово как есть — это не правка
    if len(heard.split()) > MAX_FROM_WORDS or len(heard) > MAX_FROM_CHARS:
        return {**rec, "note": "слишком длинный фрагмент"}
    target = _target(to, glossary)
    if target is None:
        return {**rec, "note": "нет в глоссарии"}
    term, new = target
    rec["term"] = term
    if repl.norm(heard) in {repl.norm(x) for x in glossary.exceptions}:
        return {**rec, "note": "слово в исключениях"}
    russian = bool(_CYR.search(repl.norm(term))) and not re.search(r"[A-Za-z]", term)
    if russian and new == term and term[-1].lower() in repl._CONSONANTS and term[-1].lower() != "й":
        new = term + _ending(heard, term)                    # «апильсина» -> «апельсина»: падеж остаётся как в реплике
    if repl.norm(heard) == repl.norm(new):
        return {**rec, "status": "skip"}                     # уже написано правильно
    if russian and repl.norm(new) == repl.norm(term) and _case_form(repl.norm(heard), repl.norm(term)):
        return {**rec, "status": "skip"}                     # то же слово в падеже: начальной формой его не заменяем
    if not _find(texts[n - 1], heard):
        return {**rec, "note": "нет такого слова в реплике"}
    if _context_alias(heard, term, glossary):
        # владелец сам записал, что это слово иногда значит термин: созвучия тут нет и не должно быть
        return {**rec, "to": new, "score": 1.0, "reason": "llm", "note": "вариант «только по смыслу»",
                "status": "applied"}
    score = _score(heard, term)
    rec["score"] = round(score, 3)
    if score < min_score:
        return {**rec, "note": "не похоже по звучанию"}
    return {**rec, "to": new, "status": "applied"}


def _cased(found: str, new: str) -> str:
    """Слово стояло с заглавной (начало фразы), а термин пишется строчными — заглавная остаётся."""
    if found[:1].isupper() and new == new.lower() and re.fullmatch(r"[\w -]+", new) and "_" not in new:
        return new[:1].upper() + new[1:]
    return new


def _replace(texts: list[str], n: int, heard: str, new: str, fixes: list[dict]) -> list[tuple[int, int, str]]:
    """Заменяет heard на new в реплике n и сдвигает места прежних правок этой реплики. Возвращает места замен
    в новом тексте и что туда записано. То, что уже исправлено по глоссарию, не трогается."""
    text = texts[n - 1]
    mine = [f for f in fixes if f.get("utterance") == n and f.get("_span")]
    blocked = [f["_span"] for f in mine if f["status"] == "applied"]
    places = [(a, b) for a, b in _find(text, heard) if not any(fa < b and a < fb for fa, fb in blocked)]
    if not places:
        return []
    out, done, deltas, last, shift = [], [], [], 0, 0
    for a, b in places:
        written = _cased(text[a:b], new)
        out.append(text[last:a] + written)
        last = b
        done.append((a + shift, a + shift + len(written), written))
        deltas.append(len(written) - (b - a))
        shift += deltas[-1]
    out.append(text[last:])
    texts[n - 1] = "".join(out)
    for f in mine:
        fa, fb = f["_span"]
        if f["status"] in ("ask", "context") and any(fa < b and a < fb for a, b in places):
            f.update(status="resolved", note="исправлено языковой моделью")      # вопрос владельцу уже не нужен
        delta = sum(d for (a, b), d in zip(places, deltas) if b <= fa)
        f["_span"] = (fa + delta, fb + delta)
    return done


# ---- проход ---------------------------------------------------------------------------------------------

def apply(utterances: list[dict], result, glossary: Glossary, llm_cfg, cfg=None,
          step: Callable[[str, float], None] | None = None, log: Callable[[str], None] | None = None,
          backend=None) -> dict:
    """Проходит моделью по репликам и правит result.texts на месте; записи дописывает в result.fixes."""
    backend = backend or get_backend(llm_cfg)
    plan = blocks(utterances, llm_cfg.block_s, llm_cfg.overlap, llm_cfg.min_words)
    stats = {"blocks": len(plan), "skipped": 0, "applied": 0, "rejected": 0, "model": getattr(backend, "model_id", "")}
    for k, block in enumerate(plan, 1):
        if step is not None:
            step(f"языковая модель проверяет термины: часть {k} из {len(plan)}", 0.9 + 0.05 * (k - 1) / len(plan))
        user = prompt(block, result.texts, glossary)
        items = None
        for attempt in range(2):
            try:
                answer = backend.generate(SYSTEM, user + (RETRY if attempt else ""), MAX_ANSWER_TOKENS)
            except LlmFixError:
                raise
            except Exception as e:  # noqa: BLE001
                raise LlmFixError(f"{type(e).__name__}: {e}") from e
            items = parse_answer(answer)
            if items is not None:
                break
        if items is None:
            stats["skipped"] += 1
            if log is not None:
                log(f"языковая модель: часть {k} пропущена — ответ не JSON")
            continue
        own = set(block["ids"])
        for item in items:
            rec = check(item, own, result.texts, glossary, llm_cfg.min_score)
            if rec["status"] == "skip":
                continue
            n = rec["utterance"]
            u = utterances[n - 1] if isinstance(n, int) and 1 <= n <= len(utterances) else None
            base = {"time": round(u["start"], 2), "end": round(u["end"], 2), "track": u.get("track"),
                    "exact_time": False} if u else {}
            if rec["status"] == "applied":
                length = max(len(result.texts[n - 1]), 1)
                places = _replace(result.texts, n, rec["from"], rec["to"], result.fixes)
                if not places:
                    rec.update(status="rejected", note="это место уже исправлено по глоссарию")
                for a, b, written in places:
                    t = u["start"] + (u["end"] - u["start"]) * a / length      # время слова — по месту в реплике
                    result.fixes.append({**rec, **base, "to": written, "time": round(t, 2), "_span": (a, b)})
                    stats["applied"] += 1
            if rec["status"] == "rejected":
                result.fixes.append({**rec, **base})
                stats["rejected"] += 1
    return stats


def describe(stats: dict) -> str:
    text = f"правки языковой модели: применено {stats['applied']}, отклонено {stats['rejected']}"
    if stats["skipped"]:
        text += f", частей пропущено {stats['skipped']} из {stats['blocks']} (ответ не разобрался)"
    return text


# ---- модели ---------------------------------------------------------------------------------------------

def find_mlx_model(model: str) -> str | None:
    """Папка модели MLX на диске по имени из каталога моделей («организация/модель») или по пути."""
    from .. import modelstore

    p = Path(model).expanduser()
    if p.is_dir():
        return str(p)
    known = modelstore.local_snapshot(model)
    if known is not None:
        return str(known)
    snaps = modelstore.hub_cache_dir() / ("models--" + model.replace("/", "--")) / "snapshots"
    try:
        for snap in sorted(snaps.iterdir()):
            if (snap / "config.json").is_file():
                return str(snap)
    except OSError:
        pass
    return None


def base_url(value: str) -> str:
    """Адрес локального сервера: только этот же Mac. Иначе текст встречи ушёл бы по сети."""
    value = (value or "").strip().rstrip("/")
    try:
        u = urlsplit(value)
        host, _ = u.hostname, u.port
    except ValueError as e:
        raise LlmFixError("адрес локального сервера записан с ошибкой") from e
    if u.scheme not in ("http", "https") or host not in LOOPBACK:
        raise LlmFixError("адрес локального сервера должен быть на этом же Mac: http://127.0.0.1:<порт>/v1")
    if u.username or u.password or u.query or u.fragment:
        raise LlmFixError("в адресе локального сервера не должно быть имени, пароля и параметров")
    return value


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None                 # переадресация увела бы текст встречи на другой адрес


class ServerBackend:
    """Локальный сервер с языковой моделью на этом же Mac (запрос вида /chat/completions)."""

    def __init__(self, llm_cfg, opener=None):
        self.url = base_url(llm_cfg.base_url) + "/chat/completions"
        if not llm_cfg.model:
            raise LlmFixError("для локального сервера нужно имя модели: [postprocess.llm] model")
        self.model_id = llm_cfg.model
        self.timeout = llm_cfg.timeout_s
        self._opener = opener or urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))

    def generate(self, system: str, user: str, max_tokens: int = MAX_ANSWER_TOKENS) -> str:
        body = json.dumps({"model": self.model_id, "temperature": 0, "max_tokens": max_tokens, "stream": False,
                           "messages": [{"role": "system", "content": system},
                                        {"role": "user", "content": user}]}).encode("utf-8")
        req = urllib.request.Request(self.url, data=body, headers={"Content-Type": "application/json"})
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return data["choices"][0]["message"]["content"] or ""
        except urllib.error.HTTPError as e:
            raise LlmFixError(f"локальный сервер ответил ошибкой {e.code}") from e
        except (urllib.error.URLError, OSError) as e:
            raise LlmFixError(f"локальный сервер не отвечает ({getattr(e, 'reason', e)})") from e
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise LlmFixError("локальный сервер ответил не так, как ожидалось") from e


def get_backend(llm_cfg):
    if llm_cfg.backend == "server":
        return ServerBackend(llm_cfg)
    if llm_cfg.backend != "mlx":
        raise LlmFixError(f"неизвестный способ {llm_cfg.backend!r}: есть mlx и server")
    from ..minutes import MinutesError
    from ..minutes_local import LocalBackend

    path = None
    if llm_cfg.model:
        path = find_mlx_model(llm_cfg.model)
        if path is None:
            raise LlmFixError(f"модель {llm_cfg.model} не найдена на диске — скачайте её или уберите имя из настроек")
    backend = LocalBackend(path=path)
    if llm_cfg.model:
        backend.model_id = llm_cfg.model
    backend.temp, backend.top_p, backend.repetition_penalty = 0.0, 1.0, 0.0      # один вход — один ответ
    inner = backend.generate

    def generate(system: str, user: str, max_tokens: int = MAX_ANSWER_TOKENS) -> str:
        try:
            return inner(system, user, max_tokens)
        except MinutesError as e:
            raise LlmFixError(str(e)) from e

    backend.generate = generate
    return backend
