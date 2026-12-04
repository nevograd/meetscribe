"""Словарь замен после распознавания: как совпадают варианты, проверка словаря, запись в config.toml, конвейер."""
import json
import shutil
import unicodedata
from dataclasses import replace
from pathlib import Path

import pytest

from meetscribe import compare
from meetscribe import replacements as repl
from meetscribe.cli import main
from meetscribe.config import load_config
from meetscribe.config_edit import ConfigEditError, parse_value, set_in_file, set_value
from meetscribe.models import Word
from meetscribe.pipeline import Pipeline
from meetscribe.util import read_json

from test_pipeline_e2e import FakeAsr, FakeDiar, setup

ROOT = Path(__file__).resolve().parents[1]

# Словарь выдуманный; формы слов — по образцу того, как модели пишут названия на слух (падежи, слитно, через дефис).
DICT = [{"to": "8Wave", "from": ["эйт-вейв", "эйтвэйв"]},
        {"to": "Pelican", "from": ["пеликан", "пиликан"]},
        {"to": "апельсин", "from": ["апельсын"]}]


def words(text: str) -> list[Word]:
    return [Word(i * 0.5, i * 0.5 + 0.4, w, 0.9) for i, w in enumerate(text.split())]


def run(text: str, rules=DICT):
    out, hits = repl.apply(words(text), repl.compile_rules(rules))
    return " ".join(w.text for w in out), {to: dict(forms) for to, forms in hits.items()}


# ---- как совпадает вариант -------------------------------------------------------------------------------

@pytest.mark.parametrize("heard, written", [
    ("отправили из эйтвэйва.", "отправили из 8Wave."),               # падежное окончание отброшено: название латиницей
    ("это эйт вейв прислал", "это 8Wave прислал"),                   # два слова -> одно
    ("по Эйт-вейв, как обычно", "по 8Wave, как обычно"),             # дефис внутри слова, запятая сохранена
    ("ушло к эйт вейву", "ушло к 8Wave"),
    ("эйтвейв молчит", "8Wave молчит"),                              # слитно — тоже вариант «эйт-вейв»
    ("у пеликана таймаут", "у Pelican таймаут"),
    ("Пиликаны упали", "Pelican упали"),
    ("(пиликан)", "(Pelican)"),
    ("апельсын отправил", "апельсин отправил"),
    ("Апельсын отправил", "Апельсин отправил"),                           # заглавная в начале фразы сохранена
    ("пишем апельсыну, а не апельсынам", "пишем апельсину, а не апельсинам"), # у русского слова окончание переносится
    ("«апельсынами»", "«апельсинами»"),
    ("пиликан-воркер упал", "Pelican-воркер упал"),                 # часть слова через дефис
])
def test_variants_are_replaced(heard, written):
    assert run(heard)[0] == written


@pytest.mark.parametrize("text", [
    "пиликаньный анализ",            # не окончание существительного — другое слово
    "эйт звёзд и вейв в блоге",      # слова варианта не подряд
    "эйт, вейв",                     # между словами знак препинания
    "постамат у дома",
    "апельсынный",
    "8Wave и Pelican, апельсин",       # уже правильно
    "",
])
def test_other_words_are_left_alone(text):
    out, hits = run(text)
    assert out == text and hits == {}


def test_replaced_words_keep_time_and_report_what_was_heard():
    src = [Word(1.0, 1.4, "к", 0.9), Word(1.5, 1.9, "эйт", 0.8), Word(2.0, 2.6, "вейву,", 0.5), Word(3.0, 3.3, "да")]
    out, hits = repl.apply(src, repl.compile_rules(DICT))
    assert [(w.start, w.end, w.text, w.prob) for w in out] == \
           [(1.0, 1.4, "к", 0.9), (1.5, 2.6, "8Wave,", 0.5), (3.0, 3.3, "да", None)]
    assert hits == {"8Wave": {"эйт вейву": 1}}
    assert src[1].text == "эйт"                                      # исходные слова не испорчены
    again, hits2 = repl.apply(out, repl.compile_rules(DICT))
    assert [w.text for w in again] == [w.text for w in out] and hits2 == {}      # повторное применение ничего не меняет
    assert repl.describe({"Pelican": {"пеликана": 1}, "8Wave": {"эйтвэйва": 1, "эйт вейв": 2}}) == \
        "замены по словарю: 8Wave — 3 (эйт вейв, эйтвэйва); Pelican — 1 (пеликана)"


def test_endings_only_after_consonant_and_case_fix_is_not_counted_twice():
    melon = [{"to": "Melon", "from": ["мелона"]}]
    assert run("в мелона и в мелону", melon)[0] == "в Melon и в мелону"          # вариант на гласную — только точно
    assert run("в мелону", [{"to": "Melon", "from": ["мелона", "мелон"]}])[0] == "в Melon"
    fix = [{"to": "8Wave", "from": ["8wave", "eight wave"]}]
    assert run("наш 8wave и Eight Wave, и 8Wave", fix) == ("наш 8Wave и 8Wave, и 8Wave", {"8Wave": {"8wave": 1, "eight wave": 1}})
    assert run("Айос обновился", [{"to": "iOS", "from": ["айос"]}])[0] == "iOS обновился"   # своё написание не «исправляем»
    assert run("партнер и Партнёр", [{"to": "контрагент", "from": ["партнёр"]}])[0] == "контрагент и Контрагент"
    both = [{"to": "Нью-Йорк", "from": ["нью йорк"]}, {"to": "нью-версия", "from": ["нью"]}]
    assert run("нью йорку и нью", both)[0] == "Нью-Йорку и нью-версия"   # длинный вариант важнее короткого


# ---- проверка словаря -----------------------------------------------------------------------------------

def test_dictionary_is_normalized():
    nfd = unicodedata.normalize("NFD", "эйтвэйв")                   # так «й» приходит из приложения
    got = repl.normalize([{"to": " 8Wave ", "from": ["  эйт   вейв", "эйт-вейв", nfd]},
                          {"to": "Pelican", "from": ["пеликан"]},
                          {"to": "8Wave", "from": ["Эйтвэйв", "эйвейв"]}])
    assert got == [{"to": "8Wave", "from": ["эйт вейв", "эйтвэйв", "эйвейв"]}, {"to": "Pelican", "from": ["пеликан"]}]
    assert repl.normalize([]) == []


@pytest.mark.parametrize("bad, why", [
    ("не список", "список"),
    ([{"to": "8Wave"}], "записывается"),
    ([{"to": "8Wave", "from": "эйтвэйв"}], "список строк"),
    ([{"to": "8Wave", "from": []}], "ни одного варианта"),
    ([{"to": "", "from": ["х"]}], "пусто"),
    ([{"to": "8Wave", "from": ["c++"]}], "буквы, цифры"),
    ([{"to": "8Wave", "from": ["я"]}], "короткий"),
    ([{"to": "8Wave", "from": ["а б в г д"]}], "не больше 4 слов"),
    ([{"to": "8Wave", "from": ["я" * 41]}], "длиннее 40"),
    ([{"to": "апельсин", "from": ["апельсин"]}], "совпадает с правильным"),
    ([{"to": "Pelican", "from": ["пиликан"]}, {"to": "pelican", "from": ["пеликан"]}], "регистром"),
    ([{"to": "8Wave", "from": ["эйтвэйв"]}, {"to": "Пятёрочка", "from": ["Эйтвэйв"]}], "двух замен"),
    ([{"to": "апельсин", "from": ["апельсын"]}, {"to": "продавец", "from": ["апельсин"]}], "цепочкой"),
    ([{"to": f"т{i}", "from": [f"вариант{i}"]} for i in range(101)], "не больше 100"),
])
def test_bad_dictionary_is_rejected(bad, why):
    with pytest.raises(repl.ReplacementError, match=why):
        repl.normalize(bad)


# ---- config.toml ----------------------------------------------------------------------------------------

CONFIG = '''# Конфиг
[asr]
backend = "whisper_mlx"
# Термины:
glossary = ["8Wave", "Pelican"]

[speakers]
self_name = "Андрей"
'''


def test_dictionary_is_written_to_config_and_read_back(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(CONFIG, encoding="utf-8")
    set_in_file(p, "asr.replacements", DICT)
    text = p.read_text(encoding="utf-8")
    assert '    { to = "8Wave", from = ["эйт-вейв", "эйтвэйв"] },\n' in text      # по строке на замену
    assert load_config(p).asr.replacements == DICT
    assert load_config(p).asr.glossary == ["8Wave", "Pelican"] and "# Термины:" in text
    tricky = DICT[:1] + [{"to": 'Кавычка "тут" [x] # не комментарий', "from": ["кавычка"]}]
    set_in_file(p, "asr.replacements", tricky)                          # прежний многострочный массив заменён целиком
    text = p.read_text(encoding="utf-8")
    assert load_config(p).asr.replacements == tricky and "пеликан" not in text and text.count("replacements") == 1
    set_in_file(p, "asr.replacements", [])
    assert "replacements = []\n" in p.read_text(encoding="utf-8") and load_config(p).asr.replacements == []
    with pytest.raises(ConfigEditError, match="цепочкой"):
        set_in_file(p, "asr.replacements", [{"to": "а1", "from": ["б1"]}, {"to": "б1", "from": ["в1"]}])
    with pytest.raises(ConfigEditError, match="JSON-массив.*8Wave"):
        parse_value("asr.replacements", "эйтвэйв=8Wave")
    assert load_config(p).asr.replacements == []                      # после отказов файл не изменился


def test_dictionary_edit_on_real_config_goes_to_the_local_file(tmp_path):
    p = tmp_path / "config.toml"
    shutil.copy(ROOT / "config.toml", p)
    before = p.read_text(encoding="utf-8")
    old = load_config(p)
    new_rules = repl.normalize(old.asr.replacements + [{"to": "Papaya", "from": ["папайя"]}])
    set_value(p, "asr.replacements", new_rules)
    new = load_config(p)
    assert new.asr.replacements == new_rules
    assert replace(new.asr, replacements=[]) == replace(old.asr, replacements=[]) and new.apps == old.apps
    assert p.read_text(encoding="utf-8") == before                    # общий config.toml (он в git) не тронут
    assert ' to = "Papaya"' in (tmp_path / "config.local.toml").read_text(encoding="utf-8")


def test_cli_config_set_replacements(tmp_path, capsys):
    p = tmp_path / "config.toml"
    p.write_text(CONFIG, encoding="utf-8")
    c = ["--config", str(p)]
    assert main(c + ["config", "set", "asr.replacements", json.dumps(DICT, ensure_ascii=False)]) == 0
    snap = json.loads(capsys.readouterr().out)
    assert snap["values"]["asr.replacements"] == DICT and "asr.replacements" in snap["editable"]
    assert snap["limits"]["replacements_max_rules"] == 100 and snap["limits"]["replacements_max_variants"] == 20
    assert main(c + ["config", "set", "asr.replacements", '[{"to": "8Wave", "from": ["c++"]}]']) == 1
    assert "буквы, цифры" in capsys.readouterr().err
    assert load_config(p).asr.replacements == DICT


# ---- конвейер: замены действуют на слова любой модели -------------------------------------------------------

class TermAsr(FakeAsr):
    def transcribe(self, wav, glossary, language):
        if "mic" in wav.name:
            return [Word(0.5, 1.0, "Спросим"), Word(1.1, 1.6, "у"), Word(1.7, 2.1, "пеликана.")]
        return [Word(2.0, 2.4, "Апельсын"), Word(2.5, 3.0, "ждёт"), Word(5.0, 5.3, "от"), Word(5.4, 5.8, "эйт"),
                Word(5.9, 6.3, "вейва"), Word(6.4, 6.6, "ответ.")]


def _with_rules(cfg, rules):
    return replace(cfg, asr=replace(cfg.asr, replacements=rules))


def test_pipeline_applies_dictionary_and_notes_it(cfg):
    sd = setup(cfg)
    meeting = Pipeline(_with_rules(cfg, DICT), asr=TermAsr(), diarizer=FakeDiar(), log=lambda s: None).process(sd)
    assert [u["text"] for u in meeting["utterances"]] == ["Спросим у Pelican.", "Апельсин ждёт", "от 8Wave ответ."]
    assert meeting["notes"] == ["замены по словарю: 8Wave — 1 (эйт вейва); Pelican — 1 (пеликана); апельсин — 1 (апельсын)"]
    txt = (sd / f"{sd.name}.txt").read_text(encoding="utf-8")
    assert "от 8Wave ответ." in txt and "пеликан" not in txt
    assert set(meeting) == {"version", "session", "app", "started_at", "processed_at", "duration_s", "language",
                            "asr", "notes", "speakers", "utterances"} and meeting["version"] == 2      # версия 2 = версия 1 + поле app
    plain = Pipeline(cfg, asr=TermAsr(), diarizer=FakeDiar(), log=lambda s: None).process(sd, force=True)
    assert plain["utterances"][0]["text"] == "Спросим у пеликана." and plain["notes"] == []     # без словаря — как было


def test_broken_dictionary_in_config_does_not_cost_the_transcript(cfg):
    sd = setup(cfg)
    broken = [{"to": "апельсин", "from": ["апельсын"]}, {"to": "продавец", "from": ["апельсин"]}]    # цепочка, правка руками
    meeting = Pipeline(_with_rules(cfg, broken), asr=TermAsr(), diarizer=FakeDiar(), log=lambda s: None).process(sd)
    assert meeting["utterances"][1]["text"] == "Апельсын ждёт"
    assert len(meeting["notes"]) == 1 and meeting["notes"][0].startswith("словарь замен не применён")


def test_compare_applies_dictionary_to_every_model(cfg):
    sd = setup(cfg)
    res = compare.run(_with_rules(cfg, DICT), sd, log=lambda s: None, backend_for=lambda acfg: TermAsr(),
                      diarizer=FakeDiar(), require_downloaded=False)
    for mid in ("whisper_mlx", "parakeet", "gigaam"):
        rec = res["models"][mid]
        assert rec["ok"] and rec["words"] == {"mic": 3, "system": 6}             # слова считаются до замен
        assert rec["replacements"] == {"8Wave": {"эйт вейва": 1}, "Pelican": {"пеликана": 1}, "апельсин": {"апельсын": 1}}
        assert "от 8Wave ответ." in (sd / "compare" / f"{mid}.txt").read_text(encoding="utf-8")
    assert read_json(sd / "compare" / "summary.json")["models"]["gigaam"]["replacements"]["8Wave"] == {"эйт вейва": 1}
