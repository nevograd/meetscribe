import pytest

from meetscribe.config import load_config


def test_defaults_and_paths(cfg):
    assert cfg.apps[0].bundle_id == "ru.example.calls"
    assert cfg.recordings_dir.name == "rec"
    assert cfg.voices_path.name == "voices.json"
    assert cfg.speakers.self_name == "Андрей"


def test_unknown_key_is_error(tmp_path):
    p = tmp_path / "c.toml"
    for section in ("[apps.calls]", "[app]"):              # и в новой таблице, и в старой секции
        p.write_text(f"{section}\nowner_nme = 'x'\n", encoding="utf-8")
        with pytest.raises(ValueError):
            load_config(p)


def test_repo_config_loads():
    from meetscribe.config import default_config_path
    c = load_config(default_config_path())
    assert c.asr.backend in ("whisper_mlx", "parakeet", "gigaam")     # модель выбирает владелец в настройках
    assert c.speakers.match_threshold > c.speakers.uncertain_threshold
