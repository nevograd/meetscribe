"""Глоссарий, вторая очередь: варианты «только по смыслу», дополнения отдельными файлами, короткие варианты и
обычные слова, имена участников встречи, варианты по исправленным текстам нескольких встреч, словарь русского языка."""
import json
from dataclasses import replace

import pytest

from meetscribe import cli, glossary as gloss
from meetscribe import glossary_mine, lexicon, postprocess
from meetscribe.postprocess import glossary_fix, llm_fix

GLOSSARY = """\
terms:
  - canonical: Pelican
    aliases: [пеликен]
"""


def meeting_dir(rec, name):
    d = rec / name
    d.mkdir(parents=True)
    return d


def test_fixed_texts_are_paired_with_meetings_by_date_and_time(tmp_path):
    rec, fixed = tmp_path / "rec", tmp_path / "fixed"
    fixed.mkdir()
    a = meeting_dir(rec, "2026-12-08 11.02 — Планёрка")
    b = meeting_dir(rec, "2026-12-08 15.30")
    c = meeting_dir(rec, "2026-12-09_1000")                       # имя старого вида
    meeting_dir(rec, ".control")
    for name in ("2026-12-08 11.02 исправлено.txt", "2026-12-08_1530.md", "2026-12-09 итог.txt",
                 "2026-12-08 заметки.txt", "2026-12-10 09.00.txt", "без даты.txt", "2026-12-08 11.02.docx", ".скрытый.txt"):
        (fixed / name).write_text("текст", encoding="utf-8")
    pairs, notes = glossary_mine.pair_fixed(fixed, rec)
    assert {(f.name, d.name) for f, d in pairs} == {
        ("2026-12-08 11.02 исправлено.txt", a.name), ("2026-12-08_1530.md", b.name), ("2026-12-09 итог.txt", c.name)}
    assert len(notes) == 3
    assert any("2026-12-08 заметки.txt: в этот день 2 встречи" in n for n in notes)     # одной даты мало
    assert any("2026-12-10 09.00.txt: встречи с такой датой и временем нет" in n for n in notes)
    assert any("без даты.txt: в имени нет даты" in n for n in notes)
    one, _ = glossary_mine.pair_fixed(fixed / "2026-12-08_1530.md", rec)                # можно дать и один файл
    assert [(f.name, d.name) for f, d in one] == [("2026-12-08_1530.md", b.name)]
    assert glossary_mine.pair_fixed(fixed, tmp_path / "нет такой папки")[0] == []


def test_candidates_over_several_meetings_count_meetings():
    g = gloss.loads(GLOSSARY)
    first = ([{"text": "Сегодня смотрим пеликен и волнат."}, {"text": "Потом ещё раз волнат и бонус трек."}],
             "Сегодня смотрим Pelican и walnut. Потом ещё раз walnut и bonus_track.")
    second = ([{"text": "Про волнат договорились, пиликэн подождёт."}],
              "Про walnut договорились, Pelican подождёт.")
    third = ([{"text": "Волнат готов."}], "walnut готов.")
    found = glossary_mine.mine_fixed([first, second, third], g)
    by = {(c["term"], c["heard"]): c for c in found}
    w = by[("walnut", "волнат")]
    assert (w["meetings"], w["count"]) == (3, 4) and found[0] is w                       # повторяется чаще всех — первым
    assert not w["known"] and not w["covered"]                                           # такого термина в глоссарии ещё нет
    assert by[("Pelican", "пеликен")]["covered"] and by[("Pelican", "пеликен")]["meetings"] == 1
    assert by[("Pelican", "пиликэн")]["meetings"] == 1 and by[("bonus_track", "бонус трек")]["meetings"] == 1
    assert [c["meetings"] for c in found] == sorted((c["meetings"] for c in found), reverse=True)
    assert glossary_mine.mine_fixed([], g) == []
    snip = glossary_mine.snippet(found)
    assert "  - canonical: walnut\n    aliases: [волнат]\n" in snip                      # заготовка — как раньше, вставлять руками


def test_lexicon_without_dictionary_does_not_guess(monkeypatch):
    monkeypatch.setattr(lexicon, "_state", {"morph": None, "error": "ModuleNotFoundError: нет пакета"})
    lexicon.known.cache_clear()
    assert lexicon.known("апельсин") is None and not lexicon.common("апельсин")           # проверить нечем — не мешаем
    assert not lexicon.available() and "нет пакета" in lexicon.problem()
    lexicon.known.cache_clear()


def test_lexicon_with_dictionary(monkeypatch):
    class Morph:
        words = {"апельсин", "апельсина", "пеликан", "бизнес", "план", "кое-что"}

        def word_is_known(self, w):
            return w in self.words

        def parse(self, w):                        # слово с обычной приставкой словарь узнаёт по остатку
            rest = w.removeprefix("мега")
            kind = type("KnownPrefixAnalyzer" if rest != w and rest in self.words else "UnknownPrefixAnalyzer", (), {})
            return [type("Parse", (), {"methods_stack": ((kind(), w),)})()]

    monkeypatch.setattr(lexicon, "_state", {"morph": Morph(), "error": None})
    lexicon.known.cache_clear()
    assert lexicon.known("Апельсина") is True and lexicon.common("пеликан")
    assert lexicon.known("пеликен") is False and not lexicon.common("пеликен")            # так пишет только распознавание
    assert lexicon.known("бизнес-план") is True and lexicon.known("кое-что") is True and lexicon.known("бизнес-пеликен") is False
    assert lexicon.known("мегаплан") is True and lexicon.known("мегапеликен") is False
    assert lexicon.known("Pelican") is None and lexicon.known("8Wave") is None and lexicon.known("") is None
    lexicon.known.cache_clear()


# ---- файл глоссария: что в нём можно писать ----------------------------------------------------------------

V2 = """\
terms:
  - canonical: Pelican
    aliases:
      - пеликен
      - {alias: птица, context_only: true}
  - canonical: Mango
    aliases: [мэнго, манго]
    context_only: [манго]
  - canonical: walnut
    aliases: [орех, орешек]
    context_only: true
  - canonical: UFO
    alias: уфо
    owner: Мария
team: [один, два]
people: [Матвей]
"""


def test_context_only_is_written_three_ways_and_unknown_keys_only_warn():
    g = gloss.loads(V2)
    by = {t.canonical: t for t in g.terms}
    assert by["Pelican"].aliases == ("пеликен",) and by["Pelican"].context == ("птица",)
    assert by["Mango"].aliases == ("мэнго",) and by["Mango"].context == ("манго",)         # список на весь термин
    assert by["walnut"].aliases == () and by["walnut"].context == ("орех", "орешек")       # true — все варианты
    assert by["UFO"].aliases == ("уфо",)                                                    # «alias» читается как aliases
    assert g.context_map() == {"птица": "Pelican", "манго": "Mango", "орех": "walnut", "орешек": "walnut"}
    assert g.context_count() == 4 and g.stats()["aliases"] == 3
    assert [r["to"] for r in g.rules()] == ["Pelican", "Mango", "UFO"]                      # «по смыслу» в замены не идут
    assert len(g.warnings) == 2 and "owner" in g.warnings[1] and "team" in g.warnings[0]    # незнакомое — не ошибка
    back = gloss.loads(gloss.dumps(g))
    assert [(t.canonical, t.aliases, t.context) for t in back.terms] == [(t.canonical, t.aliases, t.context) for t in g.terms]
    with pytest.raises(gloss.GlossaryError, match="буквы, цифры"):
        gloss.loads("terms: [{canonical: A1, context_only: ['a+b']}]")


def test_extra_files_next_to_the_glossary_are_added(cfg):
    path = cfg.glossary_path
    path.parent.mkdir(parents=True)
    path.write_text("terms:\n  - canonical: Pelican\n    aliases: [пеликен]\npeople: [Матвей]\n", encoding="utf-8")
    (path.parent / "glossary.команда.yaml").write_text(
        "terms:\n  - canonical: Pelican\n    aliases: [пиликан, пеликен]\n    context_only: [птица]\n"
        "  - canonical: walnut\n    aliases: [волнат]\npeople: [Мария, Матвей]\nexceptions: [манго]\n", encoding="utf-8")
    (path.parent / "glossary.d").mkdir()
    (path.parent / "glossary.d" / "ещё.yml").write_text("terms: [{canonical: UFO, aliases: [уфо]}]\n", encoding="utf-8")
    (path.parent / "glossary.сломан.yaml").write_text("terms: [{aliases: [x]}]\n", encoding="utf-8")
    (path.parent / "glossary.спор.yaml").write_text("terms: [{canonical: Mango, aliases: [волнат]}]\n", encoding="utf-8")
    (path.parent / "glossary.example.yaml").write_text("terms: [{canonical: Sample}]\n", encoding="utf-8")
    (path.parent / "glossary.yaml.bak").write_text("terms: [{canonical: Old}]\n", encoding="utf-8")
    g = gloss.load(cfg)
    assert g.canonicals() == ["Pelican", "walnut", "UFO"]                    # образец и копия не читаются
    assert g.terms[0].aliases == ("пеликен", "пиликан") and g.terms[0].context == ("птица",)
    assert g.people == ["Матвей", "Мария"] and g.exceptions == ["манго"]
    assert [p.rsplit("/", 1)[-1] for p in g.files] == ["glossary.команда.yaml", "ещё.yml"]
    assert len(g.warnings) == 2                                              # оба негодных дополнения пропущены
    assert any("glossary.сломан.yaml" in w and "canonical" in w for w in g.warnings)
    assert any("glossary.спор.yaml" in w and "двух замен" in w for w in g.warnings)   # спорит с уже прочитанным
    info = gloss.info(cfg)
    assert info["ok"] and info["terms"] == 3 and info["context"] == 1 and len(info["files"]) == 2 and len(info["warnings"]) == 2


# ---- правка: короткие варианты, обычные слова, имена участников --------------------------------------------

class Words:
    """Подставной словарь: какие слова считать обычными."""

    def __init__(self, *common):
        self.words = set(common)

    def common(self, word):
        return word in self.words

    def available(self):
        return True

    def problem(self):
        return None


RULES = gloss.loads("""\
terms:
  - canonical: UFO
    aliases: [уфон]
  - canonical: Pelican
    aliases: [пеликен, план]
  - canonical: Mango
    aliases: [{alias: манго, context_only: true}]
people: [Мария]
""")


def test_short_alias_matches_only_exactly_with_the_new_rules():
    text = "Смотрим уфон, потом про уфона и пеликена."
    old, _ = glossary_fix.Fixer(RULES).fix(text)
    assert old == "Смотрим UFO, потом про UFO и Pelican."                    # прежние правила: окончание допускается
    new, fixes = glossary_fix.Fixer(RULES, v2=True, lexicon=Words()).fix(text)
    assert new == "Смотрим UFO, потом про уфона и Pelican."                  # короткий вариант — только точно
    assert [(f["from"], f["to"]) for f in fixes if f["status"] == "applied"] == [("уфон", "UFO"), ("пеликена", "Pelican")]


def test_common_word_is_not_an_alias_until_marked_context_only():
    fixer = glossary_fix.Fixer(RULES, v2=True, lexicon=Words("план", "манго"))
    text, fixes = fixer.fix("Наш план — пеликен и манго, про манго отдельно.")
    assert text == "Наш план — Pelican и манго, про манго отдельно."         # «план» не тронут, «манго» только отмечено
    assert fixer.common_aliases == [("план", "Pelican")]
    marks = [f for f in fixes if f["status"] == "context"]
    assert [(f["from"], f["term"], f["to"], f["reason"]) for f in marks] == [("манго", "Mango", None, "context")] * 2
    assert all(text[a:b] == "манго" for a, b in (f["_span"] for f in marks))
    assert glossary_fix.Fixer(RULES).fix("Наш план готов.")[0] == "Наш Pelican готов."     # прежние правила — как были
    found = glossary_fix.review(RULES, Words("план"))
    assert found["common"] == [("план", "Pelican")] and found["short"] == [("уфон", "UFO")] and found["dictionary"]


def test_participants_are_not_fixed_by_sound_and_are_offered_to_the_model(cfg):
    g = gloss.loads("terms:\n  - canonical: Gordon\n  - canonical: Pelican\npeople: [Мария]\n")
    meeting = {"speakers": {"SPEAKER_00": {"status": "matched", "name": "Гордей"}, "self": {"status": "self", "name": "Матвей"},
                            "SPEAKER_01": {"status": "unknown"}, "SPEAKER_02": {"status": "uncertain", "candidate": "Пётр"}},
               "utterances": [{"start": 0.0, "end": 9.0, "track": "system", "speaker": "SPEAKER_00",
                               "text": "Гордей уже смотрел пеликен вместе с Матвэем."}]}
    assert postprocess.meeting_names(meeting) == ["Гордей", "Матвей"]         # неопознанные и «возможно» — не имена
    on = replace(cfg, postprocess=replace(cfg.postprocess, glossary_v2=True, fuzzy_threshold=0.7, ask_threshold=0.5,
                                          llm=replace(cfg.postprocess.llm, enabled=True)))
    off = replace(on, postprocess=replace(on.postprocess, glossary_v2=False))

    class Llm:
        model_id = "fake"

        def __init__(self):
            self.prompts = []

        def generate(self, system, user, max_tokens=0):
            self.prompts.append(user)
            return json.dumps([{"id": 1, "from": "Матвэем", "to": "Матвеем"}], ensure_ascii=False)

    old_llm, new_llm = Llm(), Llm()
    before = postprocess.run(meeting, off, g, backend=old_llm)
    after = postprocess.run(meeting, on, g, backend=new_llm)
    assert before.texts[0].startswith("Gordon уже")                          # прежние правила: имя участника — «термин»
    assert after.texts == ["Гордей уже смотрел Pelican вместе с Матвеем."]   # имя на месте, а модели разрешено править на имя
    assert "Имена: Мария, Гордей, Матвей" in new_llm.prompts[0] and "Имена: Мария\n" in old_llm.prompts[0]
    assert "Матвэем" in before.texts[0]                                      # без участников такой правки нет в глоссарии
    assert g.people == ["Мария"]                                             # сам глоссарий не изменился


def test_context_only_word_is_fixed_only_by_the_model_and_only_where_it_says(cfg):
    on = replace(cfg, postprocess=replace(cfg.postprocess, glossary_v2=True,
                                          llm=replace(cfg.postprocess.llm, enabled=True)))
    meeting = {"utterances": [
        {"start": 0.0, "end": 9.0, "track": "mic", "text": "На обед купили манго и груши, было вкусно."},
        {"start": 10.0, "end": 19.0, "track": "mic", "text": "Выкатили манго на тестовый стенд вчера вечером."}]}

    class Llm:
        model_id = "fake"
        prompt = ""

        def generate(self, system, user, max_tokens=0):
            Llm.prompt = user
            return json.dumps([{"id": 2, "from": "манго", "to": "Mango"}, {"id": 2, "from": "стенд", "to": "Mango"}],
                              ensure_ascii=False)

    result = postprocess.run(meeting, on, RULES, backend=Llm())
    assert result.texts == ["На обед купили манго и груши, было вкусно.", "Выкатили Mango на тестовый стенд вчера вечером."]
    assert "манго -> Mango" in Llm.prompt and "только если по смыслу" in Llm.prompt
    by = [(f["utterance"], f["reason"], f["status"]) for f in result.fixes]
    assert by == [(1, "context", "context"), (2, "context", "resolved"), (2, "llm", "applied"), (2, "llm", "rejected")]
    assert "слов, которые могут значить термин только по смыслу: 1 — они не заменялись" in result.notes
    quiet = postprocess.run(meeting, replace(on, postprocess=replace(on.postprocess, llm=replace(on.postprocess.llm, enabled=False))),
                            RULES)
    assert quiet.texts == [u["text"] for u in meeting["utterances"]] and quiet.count("context") == 2


def test_failure_of_the_new_rules_falls_back_to_the_old_ones(cfg, monkeypatch):
    on = replace(cfg, postprocess=replace(cfg.postprocess, glossary_v2=True))
    real = glossary_fix.Fixer

    def fragile(*args, v2=False, **kwargs):
        if v2:
            raise RuntimeError("сломалось")
        return real(*args, **kwargs)

    monkeypatch.setattr(glossary_fix, "Fixer", fragile)
    logged = []
    result = postprocess.run({"utterances": [{"start": 0.0, "end": 5.0, "track": "mic", "text": "Смотрим пеликена."}]},
                             on, RULES, log=logged.append)
    assert result.texts == ["Смотрим Pelican."]                              # правка всё равно прошла — по прежним правилам
    assert result.notes[0] == "новые правила глоссария не сработали (RuntimeError: сломалось) — правка по прежним"
    assert logged == [result.notes[0]]


# ---- команды -----------------------------------------------------------------------------------------------

def test_mine_from_fixed_texts_and_check_report(cfg, capsys, monkeypatch):
    cfg.glossary_path.parent.mkdir(parents=True)
    cfg.glossary_path.write_text("terms:\n  - canonical: Pelican\n    aliases: [пеликен, план]\n    owner: Мария\n",
                                 encoding="utf-8")
    fixed = cfg.root / "fixed"
    fixed.mkdir()
    for name, raw, good in (("2026-12-08 11.02", "Сегодня смотрим волнат и пеликен.", "Сегодня смотрим walnut и Pelican."),
                            ("2026-12-09 10.00", "Про волнат договорились.", "Про walnut договорились.")):
        d = cfg.recordings_dir / name
        d.mkdir(parents=True)
        (d / f"{name}.json").write_text(json.dumps({"session": name, "speakers": {}, "utterances": [
            {"start": 0.0, "end": 5.0, "speaker": "self", "track": "mic", "text": raw}]}, ensure_ascii=False), encoding="utf-8")
        (fixed / f"{name} выверено.txt").write_text(good, encoding="utf-8")
    (fixed / "заметки.txt").write_text("без даты", encoding="utf-8")
    config = str(cfg.root / "config.toml")
    assert cli.main(["--config", config, "glossary", "mine", "--from-fixed", str(fixed), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["meetings"] == 2 and len(out["notes"]) == 1
    assert [(c["term"], c["heard"], c["meetings"]) for c in out["candidates"]] == [("walnut", "волнат", 2)]
    assert cli.main(["--config", config, "glossary", "mine", "--from-fixed", str(fixed), "--min-meetings", "3"]) == 0
    assert "новых вариантов не нашлось" in capsys.readouterr().out
    assert cli.main(["--config", config, "glossary", "mine", "--from-fixed", str(fixed / "нет")]) == 1
    before = cfg.glossary_path.read_text(encoding="utf-8")

    monkeypatch.setattr(lexicon, "common", lambda word: word == "план")
    monkeypatch.setattr(lexicon, "available", lambda: True)
    capsys.readouterr()
    assert cli.main(["--config", config, "glossary", "check"]) == 0
    seen = capsys.readouterr()
    assert "план -> Pelican" in seen.out and "context_only" in seen.out and "owner" in seen.err
    assert cfg.glossary_path.read_text(encoding="utf-8") == before            # команды глоссарий не меняют
