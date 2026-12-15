"""Проход языковой модели «список правок»: блоки, разбор ответа, что применяется и что отклоняется.
Модель подставная; слова выдуманы."""
import json
from dataclasses import replace

import pytest

from meetscribe import glossary as gloss
from meetscribe import postprocess
from meetscribe.models import Word
from meetscribe.pipeline import Pipeline
from meetscribe.postprocess import llm_fix
from meetscribe.util import read_json

from fake_service import Service
from test_glossary import with_glossary
from test_pipeline_e2e import FakeAsr, FakeDiar, setup

YAML = """\
terms:
  - canonical: 8Wave
    aliases: [эйт-вейв]
  - canonical: Pelican
  - canonical: walnut
  - canonical: Mango
  - canonical: апельсин
people: [Матвей, Мария]
exceptions: [манго]
"""
G = gloss.loads(YAML)


class FakeLlm:
    model_id = "fake-model"

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def generate(self, system, user, max_tokens=0):
        self.calls.append((system, user, max_tokens))
        answer = self.answers.pop(0) if self.answers else "[]"
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)


def utts(*texts, step=20.0):
    return [{"start": i * step, "end": i * step + step - 2, "text": t, "track": "system"} for i, t in enumerate(texts)]


def run(texts, *answers, cfg_llm=None, glossary=G):
    us = utts(*texts)
    result = postprocess.Result([u["text"] for u in us])
    llm = FakeLlm(*answers)
    from meetscribe.config import LlmFixCfg
    stats = llm_fix.apply(us, result, glossary, cfg_llm or LlmFixCfg(enabled=True), backend=llm)
    return result, stats, llm


# ---- блоки и запрос --------------------------------------------------------------------------------------

def test_meeting_is_cut_into_blocks_with_context():
    us = utts("раз два три четыре", "угу", "пять шесть семь восемь", "да, давай", "девять десять одиннадцать двенадцать",
              "один два три четыре пять", "ладно", "шесть семь восемь девять", step=100.0)
    plan = llm_fix.blocks(us, block_s=300, overlap=2, min_words=4)
    assert plan == [{"ids": [1, 3], "context": []}, {"ids": [5, 6], "context": [1, 3]},       # короткие не отправляются
                    {"ids": [8], "context": [5, 6]}]
    assert llm_fix.blocks(us, 300, 0, 4)[1]["context"] == []
    assert llm_fix.blocks(utts("угу", "да"), 300, 3, 4) == []
    text = llm_fix.prompt(plan[1], [u["text"] for u in us], G)
    assert "Термины: 8Wave, Pelican, walnut, Mango, апельсин" in text and "Имена: Матвей, Мария" in text
    assert text.index("[3] пять шесть") < text.index("Реплики:") < text.index("[5] девять")
    assert "[2]" not in text and "[7]" not in text and "только для понимания" in text


@pytest.mark.parametrize("answer, items", [
    ('[{"id": 1, "from": "а", "to": "б"}]', [{"id": 1, "from": "а", "to": "б"}]),
    ('```json\n[{"id": 2, "from": "а", "to": "б"}]\n```', [{"id": 2, "from": "а", "to": "б"}]),
    ('<think>подумаю [1]</think>Вот правки: []', []),
    ("[]", []),
    ('[{"id": 1, "from": "а", "to": "б"}, {"id": 2, "from": "в", "to', [{"id": 1, "from": "а", "to": "б"}]),   # оборван
    ("Правок нет.", None),
    ('{"id": 1, "from": "а", "to": "б"}', None),
    ('[1, 2]', None),
    ('[{"id": 1, "from": "а", "to"', None),
])
def test_answer_is_parsed_or_refused(answer, items):
    assert llm_fix.parse_answer(answer) == items


# ---- что применяется, а что нет --------------------------------------------------------------------------

def test_only_edits_to_glossary_words_are_applied():
    texts = ["В эйт вейв зашёл Матвэй и пыликон, честно.", "Да, конечно, манго очень вкусное.",
             "Потом таблицу сортов надо обновить.", "Угу."]
    result, stats, llm = run(texts, [
        {"id": 1, "from": "пыликон", "to": "Pelican"},
        {"id": 1, "from": "эйт вейв", "to": "8wave"},                  # регистр — как в глоссарии
        {"id": "1", "from": "Матвэй", "to": "Матвей"},                 # имя; номер строкой
        {"id": 2, "from": "манго", "to": "Mango"},                     # слово в исключениях
        {"id": 3, "from": "таблицу", "to": "Pelican"},                 # не похоже по звучанию
        {"id": 3, "from": "сортов надо", "to": "Сорта"},             # такого в глоссарии нет
        {"id": 3, "from": "нет такого", "to": "walnut"},               # в реплике этого нет
        {"id": 4, "from": "Угу", "to": "walnut"},                      # реплика не из блока
        {"id": 1, "from": "В эйт вейв зашёл Матвэй и пыликон", "to": "Pelican"},
        {"id": 1, "to": "Pelican"},                                    # не по форме
        {"id": 1, "from": "Pelican", "to": "Pelican"},                 # править нечего — не запись
    ])
    assert result.texts == ["В 8Wave зашёл Матвей и Pelican, честно.", texts[1], texts[2], texts[3]]
    assert stats == {"blocks": 1, "skipped": 0, "applied": 3, "rejected": 7, "model": "fake-model"}
    assert llm_fix.describe(stats) == "правки языковой модели: применено 3, отклонено 7"
    applied = [f for f in result.fixes if f["status"] == "applied"]
    assert [(f["from"], f["to"], f["term"]) for f in applied] == [("пыликон", "Pelican", "Pelican"),
                                                                 ("эйт вейв", "8Wave", "8Wave"), ("Матвэй", "Матвей", "Матвей")]
    for f in applied:                                         # места правок сдвигаются вместе с текстом
        a, b = f["_span"]
        assert result.texts[0][a:b] == f["to"] and f["reason"] == "llm" and f["utterance"] == 1
        assert 0 <= f["time"] <= 18 and f["exact_time"] is False and f["track"] == "system" and f["score"] >= 0.5
    notes = [f["note"] for f in result.fixes if f["status"] == "rejected"]
    assert notes == ["слово в исключениях", "не похоже по звучанию", "нет в глоссарии", "нет такого слова в реплике",
                     "нет такой реплики в блоке", "слишком длинный фрагмент", "правка записана не по форме"]
    assert "[4]" not in llm.calls[0][1] and llm.calls[0][0] == llm_fix.SYSTEM and len(llm.calls) == 1


def test_russian_words_may_come_declined():
    result, stats, _ = run(["Передай это Матвэю и Марие, пожалуйста.", "Купили два апельсына и ещё волнат взяли."], [
        {"id": 1, "from": "Матвэю", "to": "Матвею"},
        {"id": 1, "from": "Марие", "to": "Марии"},
        {"id": 2, "from": "апельсына", "to": "апельсина"},
        {"id": 2, "from": "волнат", "to": "walnuts"},                  # английский термин — только как в глоссарии
        {"id": 1, "from": "пожалуйста", "to": "Матвеевич"},            # другое слово с тем же началом
    ])
    assert result.texts == ["Передай это Матвею и Марии, пожалуйста.", "Купили два апельсина и ещё волнат взяли."]
    assert (stats["applied"], stats["rejected"]) == (3, 2)
    assert [f["term"] for f in result.fixes if f["status"] == "applied"] == ["Матвей", "Мария", "апельсин"]


def test_right_word_in_a_case_form_is_not_flattened():
    result, stats, _ = run(["Спросили у апельсина про цену и про апильсины тоже.", "Позвали Матвея и Марию на встречу."], [
        {"id": 1, "from": "апельсина", "to": "апельсин"},              # слово написано верно, просто в падеже
        {"id": 1, "from": "апильсины", "to": "апельсин"},              # ослышка: окончание остаётся
        {"id": 2, "from": "Матвея", "to": "Матвей"},                   # имя в падеже — тоже верно
        {"id": 2, "from": "Марию", "to": "Мария"},
    ])
    assert result.texts == ["Спросили у апельсина про цену и про апельсины тоже.", "Позвали Матвея и Марию на встречу."]
    assert (stats["applied"], stats["rejected"]) == (1, 0)


def test_echoed_word_is_not_counted_as_a_rejected_edit():
    result, stats, _ = run(["Сегодня обсуждаем план работ.", "В пеликене логи лежат давно."], [
        {"id": 1, "from": "план", "to": "план"},                        # модель повторила слово — правки нет
        {"id": 2, "from": "пеликене", "to": "Pelican"},
    ])
    assert result.texts[1] == "В Pelican логи лежат давно."
    assert (stats["applied"], stats["rejected"]) == (1, 0) and [f["from"] for f in result.fixes] == ["пеликене"]


def test_sentence_start_keeps_its_capital_letter():
    result, _, _ = run(["Волнат привезли вчера, а волнат вкусный."], [{"id": 1, "from": "Волнат", "to": "walnut"}])
    assert result.texts == ["Walnut привезли вчера, а walnut вкусный."]       # оба места; в начале — с заглавной
    assert [f["to"] for f in result.fixes if f["status"] == "applied"] == ["Walnut", "walnut"]


def test_bad_answer_is_asked_again_once_then_the_block_is_skipped():
    result, stats, llm = run(["Спросим про пыликон у коллег завтра."], "Вот что я думаю…",
                             [{"id": 1, "from": "пыликон", "to": "Pelican"}])
    assert result.texts == ["Спросим про Pelican у коллег завтра."] and stats["skipped"] == 0
    assert len(llm.calls) == 2 and llm.calls[1][1] == llm.calls[0][1] + llm_fix.RETRY
    logs = []
    us = utts("Спросим про пыликон у коллег завтра.")
    result = postprocess.Result([u["text"] for u in us])
    from meetscribe.config import LlmFixCfg
    stats = llm_fix.apply(us, result, G, LlmFixCfg(enabled=True), backend=FakeLlm("не JSON", "{опять"), log=logs.append)
    assert result.texts == ["Спросим про пыликон у коллег завтра."] and result.fixes == []
    assert stats["skipped"] == 1 and logs == ["языковая модель: часть 1 пропущена — ответ не JSON"]
    assert llm_fix.describe(stats).endswith("частей пропущено 1 из 1 (ответ не разобрался)")


def test_place_fixed_by_the_glossary_is_not_touched_again():
    texts = ["В Pelican логи, да."]
    fixes = [{"utterance": 1, "status": "applied", "reason": "fuzzy", "_span": (2, 9)},
             {"utterance": 1, "status": "ask", "reason": "fuzzy", "_span": (10, 14)}]
    assert llm_fix._replace(texts, 1, "Pelican", "Пеликан", fixes) == [] and texts == ["В Pelican логи, да."]
    assert llm_fix._replace(texts, 1, "В", "Во", fixes) == [(0, 2, "Во")] and texts == ["Во Pelican логи, да."]
    assert fixes[0]["_span"] == (3, 10) and fixes[1]["_span"] == (11, 15)     # сдвинулись вместе с текстом
    assert llm_fix._replace(texts, 1, "логи", "Mango", fixes) == [(11, 16, "Mango")]
    assert fixes[1]["status"] == "resolved"                   # вопрос владельцу про это слово больше не нужен


# ---- вместе с глоссарием ---------------------------------------------------------------------------------

def test_llm_runs_after_the_glossary_and_failure_keeps_glossary_fixes(cfg):
    on = replace(cfg, postprocess=replace(cfg.postprocess, fuzzy_threshold=0.95, ask_threshold=0.5,
                                          llm=replace(cfg.postprocess.llm, enabled=True)))
    meeting = {"utterances": utts("Смотрим эйт вейв и зовём пеликанщика с Матвэем.")}
    seen = []
    result = postprocess.run(meeting, on, G, before_llm=lambda: seen.append("память освобождена"), backend=FakeLlm([
        {"id": 1, "from": "эйт вейв", "to": "8Wave"},                  # уже исправлено по глоссарию
        {"id": 1, "from": "пеликанщика", "to": "Pelican"},             # было вопросом — модель решила
        {"id": 1, "from": "Матвэем", "to": "Матвеем"},
    ]))
    assert result.texts == ["Смотрим 8Wave и зовём Pelican с Матвеем."] and seen == ["память освобождена"]
    assert [(f["reason"], f["status"]) for f in result.fixes] == [("alias", "applied"), ("fuzzy", "resolved"),
                                                                  ("llm", "rejected"), ("llm", "applied"), ("llm", "applied")]
    assert result.notes == ["замены по словарю: 8Wave — 1 (эйт вейв)", "правки языковой модели: применено 2, отклонено 1"]

    broken = postprocess.run({"utterances": utts("Смотрим эйт вейв и зовём пеликанщика с Матвэем.")}, on, G,
                             backend=FakeLlm(RuntimeError("модель упала")))
    assert broken.texts == ["Смотрим 8Wave и зовём пеликанщика с Матвэем."]
    assert broken.notes == ["замены по словарю: 8Wave — 1 (эйт вейв)",
                            "проход языковой модели не выполнен: RuntimeError: модель упала",
                            "слов, в которых программа не уверена: 1 (окно «Что это за слово?»)"]
    off = postprocess.run({"utterances": utts("Смотрим эйт вейв и зовём пеликанщика с Матвэем.")},
                          replace(on, postprocess=replace(on.postprocess, llm=replace(on.postprocess.llm, enabled=False))),
                          G, backend=FakeLlm(RuntimeError("не должна вызываться")))
    assert len(off.notes) == 2                                # выключенная модель не вызывается


class NameAsr(FakeAsr):
    def transcribe(self, wav, glossary, language):
        if "mic" in wav.name:
            return [Word(0.5, 1.0, "Спросим"), Word(1.1, 1.3, "у"), Word(1.4, 1.9, "Матвэя"), Word(2.0, 2.2, "про"),
                    Word(2.3, 2.8, "логи.")]
        return [Word(2.0, 2.4, "Да,"), Word(2.5, 3.0, "спросим"), Word(5.0, 5.3, "Ждём"), Word(5.4, 5.8, "ответ"),
                Word(5.9, 6.3, "до"), Word(6.4, 6.6, "пятницы.")]


def test_pipeline_with_the_llm_pass(cfg, tmp_path, monkeypatch):
    conf = tmp_path / "config.toml"
    conf.write_text(conf.read_text(encoding="utf-8") + "[postprocess.llm]\nenabled = true\n", encoding="utf-8")
    from meetscribe.config import load_config
    cfg = with_glossary(load_config(conf), "terms:\n  - canonical: Pelican\npeople: [Матвей, Мария]\n")
    assert cfg.postprocess.llm.enabled is True and cfg.postprocess.llm.backend == "mlx"
    llm = FakeLlm([{"id": 1, "from": "Матвэя", "to": "Матвея"}, {"id": 3, "from": "пятницы", "to": "Pelican"}])
    monkeypatch.setattr(llm_fix, "get_backend", lambda llm_cfg: llm)
    sd = setup(cfg)
    pipe = Pipeline(cfg, asr=NameAsr(), diarizer=FakeDiar(), log=lambda s: None)
    meeting = pipe.process(sd)
    assert [u["text"] for u in meeting["utterances"]] == ["Спросим у Матвея про логи.", "Да, спросим", "Ждём ответ до пятницы."]
    assert meeting["notes"] == ["правки языковой модели: применено 1, отклонено 1"]
    data = read_json(sd / f"{sd.name}.fixes.json")
    assert data["counts"] == {"applied": 1, "ask": 0, "rejected": 1, "questions": 0}
    assert [(f["reason"], f["status"], f["utterance"]) for f in data["fixes"]] == [("llm", "applied", 1), ("llm", "rejected", 3)]
    assert data["fixes"][1]["note"] == "не похоже по звучанию" and "_span" not in data["fixes"][0]
    assert "Спросим у Матвэя про логи." in (sd / f"{sd.name}.raw.txt").read_text(encoding="utf-8")
    assert "[2] Да, спросим" not in llm.calls[0][1] and "[3] Ждём ответ до пятницы." in llm.calls[0][1]
    assert "Спросим у Матвея" in (sd / f"{sd.name}.txt").read_text(encoding="utf-8")


# ---- модели ----------------------------------------------------------------------------------------------

def test_local_server_must_be_on_this_mac(cfg):
    llm = replace(cfg.postprocess.llm, backend="server", model="pelican-mini")
    for url in ("http://example.com/v1", "https://api.example.com/v1", "http://192.168.1.5:1234/v1",
                "http://user:pw@127.0.0.1:1234/v1", "ftp://127.0.0.1/v1", "http://127.0.0.1:port/v1"):
        with pytest.raises(llm_fix.LlmFixError):
            llm_fix.get_backend(replace(llm, base_url=url))
    with pytest.raises(llm_fix.LlmFixError, match="имя модели"):
        llm_fix.get_backend(replace(llm, model=""))
    with pytest.raises(llm_fix.LlmFixError, match="неизвестный способ"):
        llm_fix.get_backend(replace(llm, backend="cloud"))


def test_local_server_backend_talks_to_a_service_on_this_mac(cfg):
    svc = Service()
    try:
        llm = replace(cfg.postprocess.llm, backend="server", model="pelican-mini", base_url=svc.url)
        backend = llm_fix.get_backend(llm)
        svc.reply = (200, {"choices": [{"message": {"content": '[{"id": 1, "from": "пыликон", "to": "Pelican"}]'}}]})
        us = utts("Спросим про пыликон у коллег завтра.")
        result = postprocess.Result([u["text"] for u in us])
        stats = llm_fix.apply(us, result, G, llm, backend=backend)
        assert result.texts == ["Спросим про Pelican у коллег завтра."] and stats["model"] == "pelican-mini"
        req = svc.requests[0]
        assert req["path"] == "/v1/chat/completions" and req["auth"] is None
        assert req["body"]["temperature"] == 0 and req["body"]["model"] == "pelican-mini"
        assert [m["role"] for m in req["body"]["messages"]] == ["system", "user"]
        svc.reply = (500, {"error": "сломалось"})
        with pytest.raises(llm_fix.LlmFixError, match="ошибкой 500"):
            backend.generate("s", "u")
        svc.reply = (200, {"unexpected": True})
        with pytest.raises(llm_fix.LlmFixError, match="не так, как ожидалось"):
            backend.generate("s", "u")
        svc.reply = (302, {})
        svc.headers = {"Location": "http://example.com/"}
        with pytest.raises(llm_fix.LlmFixError):              # переадресация — ошибка, а не поход на другой адрес
            backend.generate("s", "u")
    finally:
        svc.close()


def test_mlx_backend_is_deterministic_and_model_must_be_on_disk(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hub"))
    llm = replace(cfg.postprocess.llm, backend="mlx")
    backend = llm_fix.get_backend(llm)                        # модель по умолчанию — та же, что пишет итоги
    assert (backend.temp, backend.top_p, backend.repetition_penalty) == (0.0, 1.0, 0.0)
    with pytest.raises(llm_fix.LlmFixError, match="не скачана|не найдена|нет"):
        backend.generate("s", "u")                            # в пустом кэше модели нет — понятная ошибка, не падение
    with pytest.raises(llm_fix.LlmFixError, match="не найдена на диске"):
        llm_fix.get_backend(replace(llm, model="example/pelican-mini-4bit"))
    snap = tmp_path / "hub" / "models--example--pelican-mini-4bit" / "snapshots" / "abc"
    snap.mkdir(parents=True)
    (snap / "config.json").write_text("{}", encoding="utf-8")
    assert llm_fix.find_mlx_model("example/pelican-mini-4bit") == str(snap)
    other = llm_fix.get_backend(replace(llm, model="example/pelican-mini-4bit"))
    assert other.path == str(snap) and other.model_id == "example/pelican-mini-4bit" and other.temp == 0.0
