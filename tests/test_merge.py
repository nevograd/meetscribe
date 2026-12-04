from meetscribe.merge import (assign_words_to_speakers, build_utterances, dedupe_bleed,
                              drop_hallucinations, merge_tracks)
from meetscribe.models import Turn, Utterance, Word


def W(s, e, t):
    return Word(s, e, t)


def test_assign_inside_and_nearest():
    turns = [Turn(0, 2, "A"), Turn(3, 5, "B")]
    words = [W(0.1, 0.4, "раз"), W(2.2, 2.4, "два"), W(3.1, 3.3, "три"), W(9, 9.2, "далеко")]
    got = [s for _, s in assign_words_to_speakers(words, turns, max_gap=0.6)]
    assert got == ["A", "A", "B", "B"]  # «два» в паузе -> ближайший A (0.3 с); «далеко» наследует предыдущего


def test_assign_no_turns():
    got = assign_words_to_speakers([W(0, 1, "x")], [])
    assert got[0][1] == "SPEAKER_?"


def test_build_utterances_split_on_speaker_and_gap():
    lab = [(W(0, 1, "привет"), "A"), (W(1.1, 2, "всем"), "A"),
           (W(2.1, 3, "здравствуйте"), "B"),
           (W(10, 11, "потом"), "B")]
    u = build_utterances(lab, "system", gap_s=2.5)
    assert [(x.speaker, x.text) for x in u] == [("A", "привет всем"), ("B", "здравствуйте"), ("B", "потом")]


def test_build_utterances_long_monologue_splits_at_sentence():
    words = [(W(i, i + 0.9, "слово." if i == 50 else "слово"), "A") for i in range(0, 100)]
    u = build_utterances(words, "system", gap_s=2.5, max_len_s=45)
    assert len(u) == 2


def test_dedupe_bleed_removes_echo_only():
    system = [Utterance(10, 14, "S0", "давайте обсудим дедлайн по задаче", "system")]
    mic = [Utterance(10.2, 14.1, "SELF", "давайте обсудим дедлайн по задаче", "mic"),   # эхо
           Utterance(12, 13, "SELF", "да согласен", "mic")]                              # реальная реплика поверх
    out = dedupe_bleed(mic, system)
    assert [u.text for u in out] == ["да согласен"]


def test_drop_hallucinations():
    u = [Utterance(0, 1, "A", "Субтитры сделал DimaTorzok", "system"),
         Utterance(1, 2, "A", "ну да да да да да да да да да да да да", "system"),
         Utterance(2, 3, "A", "нормальная фраза", "system")]
    out = drop_hallucinations(u, ["субтитры сделал"])
    assert [x.text for x in out] == ["нормальная фраза"]


def test_merge_tracks_sorted():
    a = [Utterance(5, 6, "SELF", "b", "mic")]
    b = [Utterance(1, 2, "S", "a", "system")]
    assert [u.text for u in merge_tracks(a, b)] == ["a", "b"]
