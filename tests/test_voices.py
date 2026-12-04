from meetscribe.voices import VoiceDB, cosine, match_clusters


def test_cosine():
    assert abs(cosine([1, 0], [1, 0]) - 1) < 1e-9
    assert abs(cosine([1, 0], [0, 1])) < 1e-9


def test_add_sample_and_roundtrip(tmp_path):
    db = VoiceDB(tmp_path / "v.json")
    assert db.add_sample("Иван", [1, 0, 0], "s1:A", 30) == 1
    assert db.add_sample("Иван", [0.9, 0.1, 0], "s2:A", 40) == 2
    db.save()
    db2 = VoiceDB.load(tmp_path / "v.json")
    assert db2.names() == ["Иван"]
    c = db2.people["Иван"]["centroid"]
    assert c[0] > 0.9 and abs(sum(x * x for x in c) - 1) < 1e-3


def test_max_samples_keeps_longest(tmp_path):
    db = VoiceDB(tmp_path / "v.json")
    for i in range(5):
        db.add_sample("А", [1, i * 0.01, 0], f"s{i}", speech_s=10 + i, max_samples=3)
    assert len(db.people["А"]["samples"]) == 3
    assert min(s["speech_s"] for s in db.people["А"]["samples"]) == 12


def test_dimension_mismatch(tmp_path):
    import pytest
    db = VoiceDB(tmp_path / "v.json")
    db.add_sample("А", [1, 0, 0], "s", 10)
    with pytest.raises(ValueError):
        db.add_sample("А", [1, 0], "s", 10)


def test_match_statuses(tmp_path):
    db = VoiceDB(tmp_path / "v.json")
    db.add_sample("Иван", [1, 0, 0], "s", 30)
    db.add_sample("Пётр", [0, 1, 0], "s", 30)
    res = match_clusters(
        db,
        {"A": [1, 0.05, 0], "B": [0.6, 0.8, 0], "C": [0, 0, 1]},
        match_threshold=0.9, uncertain_threshold=0.5,
    )
    assert res["A"].status == "matched" and res["A"].name == "Иван"
    assert res["B"].status == "uncertain" and res["B"].candidate == "Пётр"   # 0.8 к Пётру, но < 0.9
    assert res["C"].status == "unknown" and res["C"].name is None


def test_uncertain_not_duplicating_confident(tmp_path):
    db = VoiceDB(tmp_path / "v.json")
    db.add_sample("Иван", [1, 0], "s", 30)
    res = match_clusters(db, {"A": [1, 0.01], "B": [0.7, 0.7]}, match_threshold=0.95, uncertain_threshold=0.5)
    assert res["A"].status == "matched"
    assert res["B"].status == "unknown"   # кандидат Иван уже занят уверенным совпадением


def test_empty_db(tmp_path):
    res = match_clusters(VoiceDB(tmp_path / "v.json"), {"A": [1, 0]}, 0.65, 0.5)
    assert res["A"].status == "unknown"
