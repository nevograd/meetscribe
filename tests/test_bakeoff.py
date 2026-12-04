from meetscribe.bakeoff import normalize, term_hits, wer


def test_normalize():
    assert normalize("Ёжик, ПРИВЕТ!") == ["ежик", "привет"]


def test_wer():
    assert wer("раз два три", "раз два три") == 0
    assert abs(wer("раз два три четыре", "раз два пять четыре") - 0.25) < 1e-9
    assert wer("раз два", "") == 1.0
    assert wer("", "") == 0.0


def test_terms():
    assert term_hits("обсудим Mango и UFO", ["mango", "UFO", "Melon"]) == {
        "mango": True, "UFO": True, "Melon": False}
