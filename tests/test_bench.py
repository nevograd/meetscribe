"""Бенчмарк терминов, черновик эталона и поиск вариантов для глоссария — на выдуманном разговоре."""
import csv
import json

import pytest

from meetscribe import bench, glossary_mine
from meetscribe import glossary as gloss
from meetscribe import textalign as ta
from meetscribe.cli import main
from meetscribe.models import Word
from meetscribe.util import read_json

from conftest import make_wav

GLOSSARY = """\
terms:
  - canonical: 8Wave
    aliases: [эйт-вейв]
  - canonical: Pelican
  - canonical: walnut
  - canonical: lemon drop
  - canonical: bonus_track
people: [Матвей, Мария]
"""
REF = """\
Матвей: Сегодня смотрим Pelican и walnut. Потом lemon drop по таблице сортов.
Мария: В 8Wave всё готово, поле bonus_track заполняется. Pelican обновим завтра.
Матвей: Птица пеликан прилетела на озеро.
"""
HYP = """\
# Встреча 2026-12-03 15:30
# Приложение: Созвон

[00:01] Матвей: Сегодня смотрим пеликен и волнат.
[00:05] Матвей: Потом лемон дроп по таблице сортов.
[01:10] Спикер 2: В эйт вейве всё готово, поле бонус трек заполняется.
[01:15] Спикер 2: Пиликэна обновим завтра.
[02:20] Матвей: Птица пеликан прилетела на озеро.
"""


@pytest.fixture
def files(tmp_path):
    d = tmp_path / "fixture"
    d.mkdir()
    (d / "ref.txt").write_text(REF, encoding="utf-8")
    (d / "hyp.txt").write_text(HYP, encoding="utf-8")
    (d / "glossary.yaml").write_text(GLOSSARY, encoding="utf-8")
    return d


# ---- сопоставление текстов -------------------------------------------------------------------------------

def test_words_are_compared_without_case_punctuation_and_yo():
    assert ta.tokens("Ещё — «Pelican», всё!") == ["еще", "pelican", "все"]
    assert [(t, s[a:b]) for s in ["Ёж, уж."] for t, a, b in ta.spans(s)] == [("еж", "Ёж"), ("уж", "уж")]


def test_alignment_counts_edits_and_pairs_words():
    a, b = "один два три четыре пять".split(), "один два с половиной четыре пять шесть".split()
    dist, pairs = ta.align(a, b)
    assert dist == 3                                          # «три» -> «с», вставка «половиной», вставка «шесть»
    assert [(i, j) for i, j in pairs if i is not None and j is not None and a[i] == b[j]] == [(0, 0), (1, 1), (3, 4), (4, 5)]
    assert ta.align([], ["а"]) == (1, [(None, 0)]) and ta.align(["а"], []) == (1, [(0, None)])


def test_long_alignment_agrees_with_exact_one():
    a = [f"слово{i}" if i % 7 == 0 else f"частое{i % 5}" for i in range(900)]      # редкие слова — опоры
    b = a[:300] + ["вставка"] * 5 + a[300:600] + a[610:]
    exact, _ = ta.align(a, b)
    pairs = ta.align_long(a, b, max_cells=20_000)             # кусками, по опорным словам
    same = sum(1 for i, j in pairs if i is not None and j is not None and a[i] == b[j])
    assert exact == 15 and same == 890
    assert sorted(i for i, _ in pairs if i is not None) == list(range(900))
    assert sorted(j for _, j in pairs if j is not None) == list(range(len(b)))


def test_long_alignment_without_rare_words_still_pairs_most_of_the_text():
    a = [f"слово{i % 37}" for i in range(900)]                # каждое слово повторяется — опор нет
    b = a[:300] + ["вставка"] * 5 + a[300:]
    pairs = ta.align_long(a, b, max_cells=20_000)
    same = sum(1 for i, j in pairs if i is not None and j is not None and a[i] == b[j])
    assert same >= 850
    assert sorted(i for i, _ in pairs if i is not None) == list(range(900))
    assert sorted(j for _, j in pairs if j is not None) == list(range(len(b)))


def test_times_and_transcript_lines():
    assert (ta.parse_time("12:30"), ta.parse_time("1:02:30"), ta.parse_time("95")) == (750.0, 3750.0, 95.0)
    with pytest.raises(ValueError):
        ta.parse_time("полдень")
    utts = ta.parse_transcript(HYP)
    assert [(u["start"], u["speaker"]) for u in utts] == [(1, "Матвей"), (5, "Матвей"), (70, "Спикер 2"),
                                                           (75, "Спикер 2"), (140, "Матвей")]
    assert utts[0]["text"] == "Сегодня смотрим пеликен и волнат." and utts[0]["end"] == 5
    assert ta.strip_speakers(REF).splitlines()[1].startswith("В 8Wave")
    plain = "Просто текст. Время: десять часов.\nВторая строка без подписи."
    assert ta.strip_speakers(plain) == plain                  # подписей нет — текст не трогается


# ---- метрики ---------------------------------------------------------------------------------------------

def test_metrics_on_an_invented_talk(files):
    g = gloss.read(files / "glossary.yaml")
    res = bench.run(bench_cfg(files), None, files / "ref.txt", g, ["gigaam", "gigaam+glossary"],
                    hyp_path=files / "hyp.txt", log=lambda m: None)
    raw, fixed = res["systems"]["gigaam"], res["systems"]["gigaam+glossary"]
    assert (raw["terms_total"], raw["terms_found"], raw["terms_recall"]) == (6, 0, 0.0)
    assert (fixed["terms_total"], fixed["terms_found"], fixed["terms_recall"]) == (6, 6, 1.0)
    assert raw["ref_words"] == 26 and raw["wer"] == round(9 / 26, 4)      # 6 терминов, из них три — в два слова
    assert fixed["wer"] == round(1 / 26, 4)                   # осталась одна правка, и она ложная
    assert (fixed["fixes_applied"], fixed["fixes_false"], raw["fixes_applied"]) == (7, 1, 0)
    false = [f for f in fixed["fixes"] if not f["confirmed"]]
    assert [(f["from"], f["to"]) for f in false] == [("пеликан", "Pelican")]
    assert "птица" in false[0]["hyp_context"] and "пеликан" in false[0]["ref_context"]
    by = {t["term"]: t for t in fixed["terms"]}
    assert by["Pelican"] == {"term": "Pelican", "ref": 2, "found": 2, "hyp": 3}       # третье — лишнее
    assert by["lemon drop"]["found"] == 1 and by["bonus_track"]["found"] == 1

    out = files / "bench"
    assert read_json(out / "bench.json")["systems"].keys() == {"gigaam", "gigaam+glossary"}
    rows = list(csv.DictReader(open(out / "bench.csv", encoding="utf-8")))
    assert [r["system"] for r in rows] == ["gigaam", "gigaam+glossary"]
    assert (rows[1]["terms_found"], rows[1]["terms_total"], rows[1]["fixes_false"]) == ("6", "6", "1")
    terms = list(csv.reader(open(out / "bench_terms.csv", encoding="utf-8")))
    assert terms[0] == ["term", "in_ref", "gigaam:found", "gigaam:in_hyp", "gigaam+glossary:found", "gigaam+glossary:in_hyp"]
    assert terms[1] == ["Pelican", "2", "0", "0", "2", "3"]
    fixes = list(csv.DictReader(open(out / "fixes_gigaam_glossary.csv", encoding="utf-8")))
    assert len(fixes) == 7 and [f["confirmed"] for f in fixes].count("НЕТ") == 1
    assert "Сегодня смотрим Pelican и walnut." in (out / "hyp_gigaam_glossary.txt").read_text(encoding="utf-8")
    table = bench.table(res)
    assert "gigaam+glossary" in table and "6/6" in table and "100%" in table and "Pelican" in table


def bench_cfg(files):
    from meetscribe.config import load_config
    conf = files / "config.toml"
    if not conf.exists():
        conf.write_text('[paths]\nrecordings = "rec"\nvoices = "voices/voices.json"\nglossary = "glossary.yaml"\n',
                        encoding="utf-8")
    return load_config(conf)


def test_fragment_is_cut_by_time(files):
    g = gloss.read(files / "glossary.yaml")
    (files / "part.txt").write_text("В 8Wave всё готово, поле bonus_track заполняется. Pelican обновим завтра.\n",
                                    encoding="utf-8")
    res = bench.run(bench_cfg(files), None, files / "part.txt", g, ["gigaam+glossary"], t0=60, t1=120,
                    hyp_path=files / "hyp.txt", out_dir=files / "out", log=lambda m: None)
    r = res["systems"]["gigaam+glossary"]
    assert (r["hyp_words"], r["terms_found"], r["terms_total"], r["fixes_false"], r["wer"]) == (10, 3, 3, 0, 0.0)
    assert r["fixes_applied"] == 3
    assert (res["from"], res["to"]) == (60, 120) and (files / "out" / "bench.csv").exists()


class OtherAsr:
    """Подставная модель: слышит термины правильно, если ей дали подсказку."""
    name = "other"

    def __init__(self, seen):
        self.seen = seen

    def transcribe(self, wav, hints, language):
        self.seen.append((wav.name, list(hints)))
        term = "Pelican" if hints else "пеликан"
        return [Word(0.2, 0.6, "Сегодня"), Word(0.7, 1.0, "смотрим"), Word(1.1, 1.5, term), Word(1.6, 1.8, "и"),
                Word(1.9, 2.3, "walnut.")]


def test_other_models_recognise_the_fragment_anew(files):
    g = gloss.read(files / "glossary.yaml")
    make_wav(files / "talk.wav", 6)
    (files / "short.txt").write_text("Сегодня смотрим Pelican и walnut.\n", encoding="utf-8")
    seen, asked = [], []

    def backend_for(asr_cfg):
        asked.append(asr_cfg.backend)
        return OtherAsr(seen)

    res = bench.run(bench_cfg(files), files / "talk.wav", files / "short.txt", g, ["whisper_prompt", "parakeet"],
                    t0=1, t1=5, out_dir=files / "out", log=lambda m: None, backend_for=backend_for)
    assert asked == ["whisper_mlx", "parakeet"]
    assert seen[0][1] == ["8Wave", "Pelican", "walnut", "lemon drop", "bonus_track"] and seen[1][1] == []
    w, p = res["systems"]["whisper_prompt"], res["systems"]["parakeet"]
    assert (w["wer"], w["terms_found"], w["terms_total"]) == (0.0, 2, 2)
    assert (p["wer"], p["terms_found"]) == (0.2, 1)
    assert "[00:01] Сегодня смотрим Pelican и walnut." in (files / "out" / "hyp_whisper_prompt.txt").read_text(encoding="utf-8")


def test_one_failed_system_does_not_stop_the_rest(files):
    g = gloss.read(files / "glossary.yaml")
    res = bench.run(bench_cfg(files), None, files / "ref.txt", g, ["parakeet", "gigaam"], hyp_path=files / "hyp.txt",
                    log=lambda m: None)
    assert "нужна запись" in res["systems"]["parakeet"]["error"] and res["systems"]["gigaam"]["terms_total"] == 6
    assert "ошибка" in bench.table(res)
    with pytest.raises(bench.BenchError, match="неизвестная система"):
        bench.run(bench_cfg(files), None, files / "ref.txt", g, ["облако"], hyp_path=files / "hyp.txt")


def test_bench_command(files, capsys):
    conf = bench_cfg(files).root / "config.toml"
    code = main(["--config", str(conf), "bench", "--ref", str(files / "ref.txt"), "--hyp", str(files / "hyp.txt"),
                 "--glossary", str(files / "glossary.yaml"), "--systems", "gigaam,gigaam+glossary"])
    out = capsys.readouterr().out
    assert code == 0 and "6/6" in out and "bench.csv" in out
    assert main(["--config", str(conf), "bench", "--ref", str(files / "ref.txt"), "--hyp", str(files / "hyp.txt"),
                 "--from", "полдень"]) == 1


# ---- черновик эталона ------------------------------------------------------------------------------------

def test_reference_draft_for_a_time_range(files, capsys):
    utts = bench.load_transcript(files / "hyp.txt")
    draft, info = bench.ref_draft(REF, utts, 60, 120)
    assert draft == "В 8Wave всё готово, поле bonus_track заполняется. Pelican обновим завтра.\n"
    assert (info["hyp_words"], info["ref_words"], info["matched"]) == (12, 10, 7)
    first, _ = bench.ref_draft(REF, utts, 0, 60)
    assert first == "Сегодня смотрим Pelican и walnut. Потом lemon drop по таблице сортов.\n"
    with pytest.raises(bench.BenchError, match="нет реплик"):
        bench.ref_draft(REF, utts, 500, None)
    conf = bench_cfg(files).root / "config.toml"
    out = files / "draft.txt"
    assert main(["--config", str(conf), "bench-ref", "--ref-full", str(files / "ref.txt"), "--hyp", str(files / "hyp.txt"),
                 "--from", "1:00", "--to", "2:00", "--out", str(out)]) == 0
    assert out.read_text(encoding="utf-8") == draft and "совпало 7" in capsys.readouterr().out


# ---- поиск вариантов -------------------------------------------------------------------------------------

def test_mining_lists_how_terms_are_heard(files):
    g = gloss.loads("terms:\n  - canonical: Pelican\n  - canonical: 8Wave\n    aliases: [эйт-вейв]\n")
    utts = bench.load_transcript(files / "hyp.txt") + bench.load_transcript(files / "hyp.txt")[:1]
    found = glossary_mine.mine(utts, REF + "Матвей: Сегодня смотрим Pelican и walnut.\n", g)
    by = {(c["term"], c["heard"]): c for c in found}
    assert set(by) == {("Pelican", "пеликен"), ("Pelican", "пиликэна"), ("walnut", "волнат"),
                       ("lemon drop", "лемон дроп"), ("8Wave", "эйт вейве"), ("bonus_track", "бонус трек")}
    assert found[0]["count"] == 2 and {found[0]["term"], found[1]["term"]} == {"Pelican", "walnut"}   # частые — первыми
    assert by[("Pelican", "пеликен")]["known"] and by[("Pelican", "пеликен")]["covered"]      # глоссарий уже ловит
    assert by[("8Wave", "эйт вейве")]["covered"]
    w = by[("walnut", "волнат")]
    assert (w["known"], w["covered"], w["count"]) == (False, False, 2) and w["score"] > 0.8
    snip = glossary_mine.snippet(found)
    assert "  - canonical: walnut\n    aliases: [волнат]\n" in snip and "canonical: bonus_track" in snip
    assert "Pelican" not in snip and "8Wave" not in snip      # то, что уже исправляется, в заготовку не идёт
    assert set(gloss.loads("terms:\n" + snip).canonicals()) == {"walnut", "lemon drop", "bonus_track"}
    assert glossary_mine.stem("пеликена") == "пеликен" and glossary_mine.stem("лемон дроп") == "лемон дроп"


def test_mine_command_only_shows_and_never_writes(files, capsys):
    conf = bench_cfg(files).root / "config.toml"
    before = (files / "glossary.yaml").read_text(encoding="utf-8")
    (files / "small.yaml").write_text("terms:\n  - canonical: Pelican\n", encoding="utf-8")
    args = ["--config", str(conf), "glossary", "mine", "--hyp", str(files / "hyp.txt"), "--ref", str(files / "ref.txt"),
            "--glossary", str(files / "small.yaml")]
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "волнат -> walnut" in out and "[термина нет в глоссарии]" in out and "вставьте сами" in out
    assert "пеликен -> Pelican" not in out                    # уже исправляется — без --all не показывается
    assert main(args + ["--all", "--json"]) == 0
    assert {c["term"] for c in json.loads(capsys.readouterr().out)} >= {"Pelican", "walnut", "8Wave"}
    assert (files / "glossary.yaml").read_text(encoding="utf-8") == before
    assert (files / "small.yaml").read_text(encoding="utf-8") == "terms:\n  - canonical: Pelican\n"
    assert main(["--config", str(conf), "glossary", "mine", "--hyp", str(files / "hyp.txt")]) == 2      # эталон не дан
