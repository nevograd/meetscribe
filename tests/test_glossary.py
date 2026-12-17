"""Глоссарий (glossary.yaml) и правка терминов в репликах: точные варианты, созвучие, вопросы, файлы рядом
со стенограммой. Все слова выдуманы: рабочих терминов в тестах нет."""
import json
from dataclasses import replace

import pytest

from meetscribe import glossary as gloss
from meetscribe import postprocess
from meetscribe.cli import main
from meetscribe.config import load_config
from meetscribe.models import Word
from meetscribe.pipeline import Pipeline
from meetscribe.postprocess import glossary_fix as gf
from meetscribe.util import read_json

from test_pipeline_e2e import FakeAsr, FakeDiar, setup

YAML = """\
# свой комментарий
terms:
  - canonical: 8Wave
    aliases: [эйт-вейв, эйтвэйв]
  - canonical: Pelican            # без вариантов
  - canonical: walnut
  - canonical: lemon drop
  - canonical: bonus_track
  - canonical: UFO
    aliases: [уфо]
    fuzzy: false
  - canonical: пост-релиз
    aliases: [пасрелиз]
people: [Матвей, Мария]
exceptions: [манго]
"""


def fixer(**kw) -> gf.Fixer:
    return gf.Fixer(gloss.loads(YAML), **kw)


def fix(text: str, **kw):
    new, fixes = fixer(**kw).fix(text)
    return new, [(f["from"], f["to"], f["reason"], f["status"]) for f in fixes]


# ---- файл глоссария --------------------------------------------------------------------------------------

def test_glossary_file_is_read_with_all_parts():
    g = gloss.loads(YAML)
    assert g.canonicals() == ["8Wave", "Pelican", "walnut", "lemon drop", "bonus_track", "UFO", "пост-релиз"]
    assert g.terms[0].aliases == ("эйт-вейв", "эйтвэйв") and g.terms[5].fuzzy is False and g.terms[1].fuzzy is True
    assert g.people == ["Матвей", "Мария"] and g.exceptions == ["манго"]
    assert g.stats() == {"terms": 7, "aliases": 4, "people": 2, "exceptions": 1}
    assert g.rules()[0] == {"to": "8Wave", "from": ["эйт-вейв", "эйтвэйв"]}
    assert g.allowed()["pelican"] == "Pelican" and g.allowed()["матвей"] == "Матвей"


def test_glossary_values_stay_text():
    g = gloss.loads("terms:\n  - canonical: NO\n    aliases: [88, 'да нет']\n  - 2024\npeople: [yes]\n")
    assert g.canonicals() == ["NO", "2024"] and g.terms[0].aliases == ("88", "да нет") and g.people == ["yes"]


@pytest.mark.parametrize("text, message", [
    ("terms: [{canonical: A1, aliases: [бэ]}, {canonical: B1, aliases: [бэ]}]", "двух замен"),
    ("terms: [{canonical: A1}, {canonical: a1}]", "дважды"),
    ("terms: [{aliases: [x]}]", "canonical"),
    ("terms: [{canonical: A1, fuzzy: maybe}]", "true или false"),
    ("terms:\n  - canonical: [A1\n", "строка"),
    ("terms: [{canonical: A1, aliases: [б1]}, {canonical: б1, aliases: [в1]}]", "цепочкой"),
])
def test_glossary_errors_say_what_is_wrong(text, message):
    with pytest.raises(gloss.GlossaryError, match=message):
        gloss.loads(text)


def test_glossary_roundtrip_and_tricky_values(tmp_path):
    g = gloss.loads('terms:\n  - canonical: "direction: north"\n    aliases: [дирекшн норс]\n'
                    '  - canonical: "a #b"\npeople: ["Анна-Мария"]\n')
    p = tmp_path / "glossary.yaml"
    gloss.write(p, g)
    back = gloss.read(p)
    assert (back.terms, back.people, back.exceptions) == (g.terms, g.people, g.exceptions)
    assert '"direction: north"' in p.read_text(encoding="utf-8")


def test_add_alias_keeps_the_owners_lines_and_comments(tmp_path):
    p = tmp_path / "glossary.yaml"
    p.write_text(YAML, encoding="utf-8")
    gloss.add_alias(p, "Pelican", "пеликен")                  # у термина вариантов не было
    gloss.add_alias(p, "8wave", "эйтвейф")                    # регистр термина не важен; список в одну строку
    gloss.add_alias(p, "Mango", "мэнго")                      # нового термина ещё нет
    gloss.add_alias(p, "Mango", "мэнго")                      # повтор ничего не меняет
    text = p.read_text(encoding="utf-8")
    assert "# свой комментарий" in text and "# без вариантов" in text
    assert "aliases: [эйт-вейв, эйтвэйв, эйтвейф]" in text and text.count("мэнго") == 1
    g = gloss.read(p)
    assert g.terms[1] == gloss.Term("Pelican", ("пеликен",)) and g.terms[-1] == gloss.Term("Mango", ("мэнго",))
    assert g.people == ["Матвей", "Мария"]
    gloss.add_exception(p, "пеликан")
    assert gloss.read(p).exceptions == ["манго", "пеликан"] and "# свой комментарий" in p.read_text(encoding="utf-8")
    with pytest.raises(gloss.GlossaryError, match="двух замен"):
        gloss.add_alias(p, "walnut", "пеликен")               # вариант уже занят другим термином
    assert gloss.read(p).terms[2] == gloss.Term("walnut")     # после отказа файл не изменился


def test_add_alias_to_a_file_written_in_another_style(tmp_path):
    p = tmp_path / "glossary.yaml"
    p.write_text("terms:\n- canonical: Pelican\n  aliases:\n  - пеликен\n- canonical: walnut\n", encoding="utf-8")
    gloss.add_alias(p, "Pelican", "пиликэн")                  # варианты столбиком
    assert gloss.read(p).terms[0].aliases == ("пеликен", "пиликэн")
    gloss.add_alias(p, "Mango", "мэнго")
    g = gloss.read(p)
    assert g.canonicals() == ["Pelican", "walnut", "Mango"] and g.terms[2].aliases == ("мэнго",)


def test_glossary_comes_from_old_settings_until_the_file_exists(cfg, tmp_path):
    old = replace(cfg, asr=replace(cfg.asr, glossary=["Mango", "pelican"],
                                   replacements=[{"to": "Pelican", "from": ["пеликен"]}]))
    g = gloss.load(old)
    assert g.source == "настройки" and g.canonicals() == ["Pelican", "Mango"] and g.terms[0].aliases == ("пеликен",)
    old.glossary_path.parent.mkdir(parents=True, exist_ok=True)
    old.glossary_path.write_text("terms:\n  - canonical: walnut\n", encoding="utf-8")
    assert gloss.load(old).canonicals() == ["walnut"]         # файл есть — старые настройки не читаются


def test_glossary_commands(cfg, tmp_path, capsys):
    conf = tmp_path / "config.toml"
    conf.write_text(conf.read_text(encoding="utf-8") + '[asr]\nglossary = ["Mango"]\n'
                    'replacements = [{ to = "Pelican", from = ["пеликен"] }]\n', encoding="utf-8")
    c = ["--config", str(conf)]
    assert main(c + ["glossary", "show", "--json"]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["exists"] is False and info["terms"] == 2 and info["ok"] is True
    assert main(c + ["glossary", "init"]) == 0
    path = load_config(conf).glossary_path
    assert path.exists() and gloss.read(path).canonicals() == ["Pelican", "Mango"]
    assert main(c + ["glossary", "init"]) == 1                # второй раз — отказ, файл цел
    capsys.readouterr()
    assert main(c + ["glossary", "add", "--term", "Mango", "--alias", "мэнго", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["aliases"] == 2
    assert main(c + ["glossary", "add", "--exception", "пеликан"]) == 0
    assert gloss.read(path).exceptions == ["пеликан"]
    path.write_text("terms: [{canonical: A1}, {canonical: a1}]", encoding="utf-8")
    capsys.readouterr()
    assert main(c + ["glossary", "check"]) == 1 and "дважды" in capsys.readouterr().err


WORK = """\
# мой глоссарий
terms:
  - canonical: Pelican   # птица
    aliases: [пеликен]
  - canonical: Mango
    fuzzy: true
  - canonical: UFO
people: [Матвей]
exceptions: []
"""

NEW = """\
# новый список
terms:

  # --- Фрукты ---
  - canonical: Mango
    aliases: [мэнго]
    fuzzy: false
  - canonical: апельсин   # русский термин
    aliases: [апильсин]
  # --- Разное ---
  - canonical: Pelican
    aliases: [пеликен, пиликан]
  - canonical: UFO
    fuzzy: false
  - canonical: 8Wave   # новое
    aliases: [эйт-вейв]
    fuzzy: false
people: [Матвей, Мария]
exceptions: [пеликан]
"""


def test_merge_adds_a_new_glossary_and_keeps_the_owners_file(cfg, tmp_path, capsys):
    """Слияние не переписывает рабочий файл: его строки и комментарии на месте, новые термины приходят со своими
    комментариями, к общим добавляются варианты; разные явные признаки fuzzy не решаются за владельца."""
    conf = tmp_path / "config.toml"
    path = cfg.glossary_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(WORK, encoding="utf-8")
    other = tmp_path / "new.yaml"
    other.write_text(NEW, encoding="utf-8")
    c = ["--config", str(conf)]

    assert main(c + ["glossary", "merge", str(other), "--dry-run", "--json"]) == 0
    probe = json.loads(capsys.readouterr().out)
    assert probe["written"] is False and path.read_text(encoding="utf-8") == WORK
    assert probe["terms_added"] == ["апельсин", "8Wave"]

    assert main(c + ["glossary", "merge", str(other)]) == 0
    out = capsys.readouterr().out
    assert "терминов добавлено: 2" in out and "Mango" in out          # противоречие по fuzzy — в списке
    text = path.read_text(encoding="utf-8")
    assert path.with_name("glossary.yaml.bak").read_text(encoding="utf-8") == WORK
    assert text.startswith("# мой глоссарий\nterms:\n  - canonical: Pelican   # птица\n")   # чужие строки на месте
    for comment in ("# мой глоссарий", "# птица", "# --- Фрукты ---", "# русский термин", "# --- Разное ---", "# новое"):
        assert comment in text
    assert text.index("# --- Фрукты ---") < text.index("апельсин") < text.index("# --- Разное ---") < text.index("8Wave")
    g = gloss.read(path)
    terms = {t.canonical: t for t in g.terms}
    assert list(terms) == ["Pelican", "Mango", "UFO", "апельсин", "8Wave"]
    assert terms["Pelican"].aliases == ("пеликен", "пиликан")
    assert terms["Mango"].aliases == ("мэнго",) and terms["Mango"].fuzzy is True     # явный признак владельца
    assert terms["UFO"].fuzzy is False                  # в рабочем признака не было — взят из нового
    assert terms["8Wave"].fuzzy is False and terms["апельсин"].aliases == ("апильсин",)
    assert g.people == ["Матвей", "Мария"] and g.exceptions == ["пеликан"]

    assert main(c + ["glossary", "merge", str(other), "--json"]) == 0      # второй раз добавлять нечего
    again = json.loads(capsys.readouterr().out)
    assert again["terms_added"] == [] and again["aliases_added"] == 0 and gloss.read(path).stats() == g.stats()


def test_merge_does_not_choose_between_two_owners_of_a_variant(cfg, tmp_path, capsys):
    path = cfg.glossary_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(WORK, encoding="utf-8")
    other = tmp_path / "new.yaml"
    other.write_text("terms:\n  - canonical: Penguin\n    aliases: [пеликен]\n", encoding="utf-8")
    assert main(["--config", str(tmp_path / "config.toml"), "glossary", "merge", str(other)]) == 1
    captured = capsys.readouterr()
    assert "не изменён" in captured.err and "Penguin" in captured.out and "Pelican" in captured.out
    assert path.read_text(encoding="utf-8") == WORK and not path.with_name("glossary.yaml.bak").exists()


def test_merge_into_a_missing_or_list_style_file(tmp_path):
    path = tmp_path / "glossary.yaml"
    other = tmp_path / "new.yaml"
    other.write_text(NEW, encoding="utf-8")
    res = gloss.merge_file(path, other)
    assert res["written"] and res["backup"] is None and gloss.read(path).stats()["terms"] == 5
    path.write_text("terms:\n  - canonical: UFO\npeople:\n  - Матвей\nexceptions:\n  - манго\n", encoding="utf-8")
    gloss.merge_file(path, other)
    g = gloss.read(path)
    assert g.people == ["Матвей", "Мария"] and g.exceptions == ["манго", "пеликан"] and len(g.terms) == 5


def test_empty_glossary_file_explains_itself_and_takes_new_terms(tmp_path):
    p = tmp_path / "glossary.yaml"
    gloss.write(p, gloss.Glossary())
    text = p.read_text(encoding="utf-8")
    assert "# Пример:" in text and "#     - canonical: Pelican" in text and gloss.read(p).terms == []
    gloss.add_alias(p, "Pelican", "пеликен")                  # пример в комментарии — не запись, его не трогаем
    assert gloss.read(p).terms == [gloss.Term("Pelican", ("пеликен",))]
    assert "#     - canonical: Pelican\n#       aliases: [пеликен, пиликан]" in p.read_text(encoding="utf-8")


# ---- настройки -------------------------------------------------------------------------------------------

def test_settings_for_glossary_and_llm_go_to_the_personal_file(cfg, tmp_path):
    from meetscribe.config_edit import ConfigEditError, parse_value, set_value, snapshot, target_file
    conf = tmp_path / "config.toml"
    local = tmp_path / "config.local.toml"
    for key, text in [("postprocess.glossary_enabled", "false"), ("postprocess.llm.enabled", "true"),
                      ("postprocess.llm.backend", "server"), ("postprocess.llm.model", "pelican-mini"),
                      ("postprocess.llm.base_url", "http://localhost:1234/v1"), ("paths.glossary", "my/terms.yaml")]:
        assert target_file(conf, key) == local
        set_value(conf, key, parse_value(key, text))
    new = load_config(conf)
    pp = new.postprocess
    assert (pp.glossary_enabled, pp.llm.enabled, pp.llm.backend, pp.llm.model, pp.llm.base_url) == \
        (False, True, "server", "pelican-mini", "http://localhost:1234/v1")
    assert new.glossary_path == (tmp_path / "my" / "terms.yaml").resolve()
    assert "[postprocess.llm]" in local.read_text(encoding="utf-8") and "postprocess" not in conf.read_text(encoding="utf-8")
    set_value(conf, "postprocess.llm.model", "")              # пусто — модель, которой пишутся итоги
    assert load_config(conf).postprocess.llm.model == ""
    for key, text in [("postprocess.llm.backend", "cloud"), ("postprocess.llm.base_url", "https://api.example.com/v1"),
                      ("postprocess.llm.model", "две модели"), ("postprocess.llm.enabled", "может быть")]:
        with pytest.raises(ConfigEditError):
            set_value(conf, key, parse_value(key, text))
    snap = snapshot(conf)
    assert snap["values"]["postprocess.llm.backend"] == "server" and snap["values"]["postprocess.glossary_enabled"] is False
    assert snap["values"]["glossary"]["path"] == str(new.glossary_path) and snap["values"]["glossary"]["exists"] is False
    assert set(snap["values"]["llm_fix"]) == {"default_model", "default_model_id", "default_ready", "model_ready"}
    assert {"paths.glossary", "postprocess.llm.enabled"} <= set(snap["editable"])


def test_glossary_path_must_point_to_a_readable_glossary(cfg, tmp_path):
    from meetscribe.config_edit import ConfigEditError, set_value, snapshot
    conf = tmp_path / "config.toml"
    bad = tmp_path / "bad.yaml"
    bad.write_text("terms: [{canonical: A1}, {canonical: a1}]", encoding="utf-8")
    with pytest.raises(ConfigEditError, match="дважды"):
        set_value(conf, "paths.glossary", str(bad))
    with pytest.raises(ConfigEditError, match="это папка"):
        set_value(conf, "paths.glossary", str(tmp_path))
    good = tmp_path / "good.yaml"
    good.write_text(YAML, encoding="utf-8")
    set_value(conf, "paths.glossary", str(good))
    info = snapshot(conf)["values"]["glossary"]
    assert (info["exists"], info["ok"], info["terms"], info["aliases"], info["people"]) == (True, True, 7, 4, 2)
    with pytest.raises(ConfigEditError, match="теперь лежат в глоссарии"):      # прежние ключи уже ничего бы не дали
        set_value(conf, "asr.glossary", ["Mango"])
    good.write_text("terms: {", encoding="utf-8")
    info = snapshot(conf)["values"]["glossary"]
    assert info["ok"] is False and "good.yaml" in info["error"]


# ---- правка реплик ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("heard, written", [
    ("Смотрим в пеликене логи.", "Смотрим в Pelican логи."),              # созвучие, окончание отброшено
    ("Пиликэн упал, а волнат жив.", "Pelican упал, а walnut жив."),
    ("Нужен лемон дроп по таблице.", "Нужен lemon drop по таблице."),    # термин из двух слов
    ("В поле бонус трек пусто.", "В поле bonus_track пусто."),
    ("Про эйт вейва и про пасрелиз.", "Про 8Wave и про пост-релиз."),     # точные варианты
    ("Перенесём на пострелиз.", "Перенесём на пост-релиз."),              # слитно вместо дефиса
    ("Сходил в pelican и в ufo.", "Сходил в Pelican и в UFO."),           # то же слово другим регистром
    ("(Пеликена), говорю.", "(Pelican), говорю."),                        # знаки вокруг слова остаются
])
def test_terms_are_fixed(heard, written):
    assert fix(heard)[0] == written


@pytest.mark.parametrize("text", [
    "Обычная фраза без терминов, просто слова.",
    "Это манго, не трогаем.",                                 # слово в исключениях
    "Pelican и 8Wave уже написаны верно.",
    "Матвей и Мария придут в пост-релиз.",
    "Уфолог рассказал про уфологию.",                         # короткий термин по созвучию не ищется
])
def test_ordinary_words_are_left_alone(text):
    assert fix(text) == (text, [])


RUSSIAN = """\
terms:
  - canonical: апельсин
  - canonical: груша
  - canonical: Juno
  - canonical: Pelican
"""


@pytest.mark.parametrize("text", [
    "Купили апельсина, апельсинов и апельсинами закусили.",     # термин в падежах написан верно — не трогаем
    "Апельсин лежит на столе.",
    "Взяли грушу, груши и грыша лежит.",                       # русское слово на гласную — только точные варианты
    "Спросили у джуны про джуно.",                              # короткий термин по созвучию не ищется
])
def test_russian_terms_in_case_forms_are_already_right(text):
    assert gf.Fixer(gloss.loads(RUSSIAN)).fix(text) == (text, [])


@pytest.mark.parametrize("heard, written", [
    ("Купили два апильсина.", "Купили два апельсина."),         # ослышка: окончание остаётся
    ("Апильсинов нет.", "Апельсинов нет."),
    ("Взяли апильсин и ушли.", "Взяли апельсин и ушли."),       # союз к термину не прилипает
    ("Смотрим пеликен и логи.", "Смотрим Pelican и логи."),
])
def test_misheard_russian_term_keeps_its_ending(heard, written):
    new, fixes = gf.Fixer(gloss.loads(RUSSIAN)).fix(heard)
    assert new == written and [f["status"] for f in fixes] == ["applied"]


def test_similar_ordinary_word_is_not_replaced():
    text = "Полковник пришёл в великом волнении."             # «волнении» и walnut похожи на слух, но не настолько
    new, fixes = fix(text)
    assert new == text and all(status != "applied" for _, _, _, status in fixes)


def test_fix_records_say_what_and_why():
    new, fixes = fixer().fix("В пеликене и в эйт вейве, pelican.")
    assert new == "В Pelican и в 8Wave, Pelican."
    by = {f["from"]: f for f in fixes}
    assert by["пеликене"]["reason"] == "fuzzy" and 0.84 <= by["пеликене"]["score"] < 1
    assert by["эйт вейве"] == {**by["эйт вейве"], "to": "8Wave", "term": "8Wave", "reason": "alias", "score": 1.0}
    assert by["pelican"]["reason"] == "case"
    for f in fixes:                                           # место правки в новом тексте
        a, b = f["_span"]
        assert new[a:b] == f["to"]


def test_uncertain_word_becomes_a_question_not_a_fix():
    text = "Позвали пеликанщика на встречу."
    new, fixes = fixer(threshold=0.95, ask=0.5).fix(text)
    assert new == text and len(fixes) == 1
    q = fixes[0]
    assert q["status"] == "ask" and q["from"] == "пеликанщика" and q["to"] is None
    assert q["suggestions"][0]["term"] == "Pelican" and 0.5 <= q["score"] < 0.95
    assert text[q["_span"][0]:q["_span"][1]] == "пеликанщика"
    assert fixer(threshold=1.0).fix("В пеликене логи.")[0] == "В пеликене логи."      # 1 — только точные варианты


def test_word_times_come_from_recognition():
    words = [Word(10.0, 10.3, "В"), Word(10.4, 11.0, "пеликене", 0.42), Word(11.1, 11.5, "логи.")]
    utt = {"start": 10.0, "end": 11.5, "text": "В пеликене логи.", "track": "system"}
    texts, fixes = gf.apply([utt], gloss.loads(YAML), words=[words])
    assert texts == ["В Pelican логи."]
    f = fixes[0]
    assert (f["utterance"], f["time"], f["end"], f["exact_time"], f["track"], f["prob"]) == (1, 10.4, 11.0, True, "system", 0.42)
    _, rough = gf.apply([utt], gloss.loads(YAML))             # слов нет (старая стенограмма) — время реплики
    assert (rough[0]["time"], rough[0]["end"], rough[0]["exact_time"]) == (10.0, 11.5, False) and "prob" not in rough[0]


# ---- конвейер: файлы рядом со стенограммой ---------------------------------------------------------------

class TermAsr(FakeAsr):
    def transcribe(self, wav, glossary, language):
        self.hints = glossary
        if "mic" in wav.name:
            return [Word(0.5, 1.0, "Спросим"), Word(1.1, 1.6, "у"), Word(1.7, 2.1, "пеликена.")]
        return [Word(2.0, 2.4, "Волнат"), Word(2.5, 3.0, "ждёт"), Word(5.0, 5.3, "от"), Word(5.4, 5.8, "эйт"),
                Word(5.9, 6.3, "вейва"), Word(6.4, 6.6, "ответ.")]


def with_glossary(cfg, text=YAML):
    cfg.glossary_path.parent.mkdir(parents=True, exist_ok=True)
    cfg.glossary_path.write_text(text, encoding="utf-8")
    return cfg


def test_pipeline_fixes_terms_and_keeps_the_raw_text(cfg):
    sd = setup(with_glossary(cfg))
    asr = TermAsr()
    meeting = Pipeline(cfg, asr=asr, diarizer=FakeDiar(), log=lambda s: None).process(sd)
    assert [u["text"] for u in meeting["utterances"]] == ["Спросим у Pelican.", "Walnut ждёт", "от 8Wave ответ."]
    assert asr.hints == ["8Wave", "Pelican", "walnut", "lemon drop", "bonus_track", "UFO", "пост-релиз"]
    assert meeting["notes"] == ["замены по словарю: 8Wave — 1 (эйт вейва)",
                                "заменено по созвучию с глоссарием: Pelican — 1 (пеликена); walnut — 1 (волнат)"]
    name = sd.name
    txt, raw = (sd / f"{name}.txt").read_text(encoding="utf-8"), (sd / f"{name}.raw.txt").read_text(encoding="utf-8")
    assert "Спросим у Pelican." in txt and "Спросим у пеликена." in raw and "от эйт вейва ответ." in raw
    assert txt.splitlines()[:5] == raw.splitlines()[:5]       # шапка и формат строк те же
    assert [line.split("] ")[0] for line in txt.splitlines()[6:]] == [line.split("] ")[0] for line in raw.splitlines()[6:]]
    data = read_json(sd / f"{name}.fixes.json")
    assert data["version"] == 1 and data["counts"] == {"applied": 3, "ask": 0, "rejected": 0, "questions": 0}
    assert data["glossary"] == {"source": "glossary.yaml", "terms": 7, "aliases": 4, "people": 2, "exceptions": 1}
    first = data["fixes"][0]
    assert first == {"from": "пеликена", "to": "Pelican", "term": "Pelican", "reason": "fuzzy", "score": first["score"],
                     "status": "applied", "utterance": 1, "track": "mic", "time": 1.7, "end": 2.1, "exact_time": True}
    assert set(meeting) == {"version", "session", "app", "started_at", "processed_at", "duration_s", "language",
                            "asr", "notes", "speakers", "utterances"}          # формат meeting.json не менялся
    assert not any(k.startswith("_") for f in data["fixes"] for k in f)

    off = replace(cfg, postprocess=replace(cfg.postprocess, glossary_enabled=False))
    plain = Pipeline(off, asr=TermAsr(), diarizer=FakeDiar(), log=lambda s: None).process(sd, force=True)
    assert plain["utterances"][0]["text"] == "Спросим у пеликена." and plain["notes"] == []
    assert not (sd / f"{name}.raw.txt").exists() and not (sd / f"{name}.fixes.json").exists()   # от прошлого прогона не осталось


def test_failed_postprocessing_leaves_the_transcript_as_recognised(cfg, monkeypatch):
    sd = setup(with_glossary(cfg))

    def boom(*a, **kw):
        raise RuntimeError("сломалось")

    monkeypatch.setattr(postprocess, "run", boom)
    meeting = Pipeline(cfg, asr=TermAsr(), diarizer=FakeDiar(), log=lambda s: None).process(sd)
    assert meeting["utterances"][0]["text"] == "Спросим у пеликена."
    assert meeting["notes"] == ["правка терминов не выполнена, текст оставлен как распознан: RuntimeError: сломалось"]
    assert (sd / f"{sd.name}.txt").exists() and not (sd / f"{sd.name}.fixes.json").exists()
    assert read_json(sd / "status.json")["state"] == "done"


def test_broken_glossary_file_does_not_cost_the_transcript(cfg):
    sd = setup(with_glossary(cfg, "terms: [{canonical: A1}, {canonical: a1}]"))
    meeting = Pipeline(cfg, asr=TermAsr(), diarizer=FakeDiar(), log=lambda s: None).process(sd)
    assert meeting["utterances"][0]["text"] == "Спросим у пеликена."
    assert len(meeting["notes"]) == 1 and meeting["notes"][0].startswith("глоссарий не применён, в нём ошибка: glossary.yaml:")


def test_glossary_apply_on_a_ready_transcript(cfg, tmp_path, capsys):
    sd = setup(cfg)
    Pipeline(cfg, asr=TermAsr(), diarizer=FakeDiar(), log=lambda s: None).process(sd)       # глоссария ещё нет
    name = sd.name
    assert "пеликена" in (sd / f"{name}.txt").read_text(encoding="utf-8") and not (sd / f"{name}.raw.txt").exists()
    with_glossary(cfg)
    c = ["--config", str(tmp_path / "config.toml")]
    assert main(c + ["glossary", "apply", name, "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out) == {"session": name, "dry_run": True, "applied": 3, "ask": 0, "rejected": 0}
    assert "пеликена" in (sd / f"{name}.txt").read_text(encoding="utf-8")
    assert main(c + ["glossary", "apply", name]) == 0
    capsys.readouterr()
    assert "Спросим у Pelican." in (sd / f"{name}.txt").read_text(encoding="utf-8")
    assert "Спросим у пеликена." in (sd / f"{name}.raw.txt").read_text(encoding="utf-8")
    assert read_json(sd / f"{name}.json")["utterances"][0]["text"] == "Спросим у Pelican."
    assert len(read_json(sd / f"{name}.fixes.json")["fixes"]) == 3
    assert main(c + ["glossary", "apply", name]) == 0         # второй раз править нечего, записи не множатся
    assert len(read_json(sd / f"{name}.fixes.json")["fixes"]) == 3
