"""Личный файл config.local.toml: термины и словарь замен живут в нём и в git не попадают."""
import json
import shutil
from pathlib import Path

import pytest

from meetscribe.cli import main
from meetscribe.config import load_config, local_config_path
from meetscribe.config_edit import LOCAL_KEYS, ConfigEditError, set_value, snapshot, target_file

ROOT = Path(__file__).resolve().parents[1]
MAIN = '''# Общие настройки
[asr]
backend = "gigaam"
glossary = ["Melon", "UFO"]   # общий список по умолчанию

[speakers]
self_name = "Аня"

[output]
raw_keep_days = 0
'''


def test_local_file_overrides_main_by_key(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(MAIN, encoding="utf-8")
    assert local_config_path(p) == tmp_path / "config.local.toml"
    assert load_config(p).asr.glossary == ["Melon", "UFO"]                       # личного файла нет — работает как раньше
    (tmp_path / "config.local.toml").write_text(
        '[asr]\nglossary = ["Papaya"]\nreplacements = [{ to = "Papaya", from = ["папая"] }]\n[output]\nraw_keep_days = 7\n',
        encoding="utf-8")
    c = load_config(p)
    assert c.asr.glossary == ["Papaya"] and c.asr.replacements == [{"to": "Papaya", "from": ["папая"]}]
    assert c.asr.backend == "gigaam" and c.speakers.self_name == "Аня"          # остальное — из общего файла
    assert c.output.raw_keep_days == 7 and c.root == tmp_path.resolve()

    (tmp_path / "config.local.toml").write_text("[asr]\nglosary = []\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"config\.toml / config\.local\.toml: неизвестные ключи в \[asr\]"):
        load_config(p)
    (tmp_path / "config.local.toml").write_text("[terms]\nx = 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"config\.local\.toml: неизвестные секции"):
        load_config(p)


def test_personal_lists_are_written_to_the_local_file_only(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(MAIN, encoding="utf-8")
    local = tmp_path / "config.local.toml"
    assert LOCAL_KEYS == {"asr.glossary", "asr.replacements", "speakers.self_name", "paths.recordings",
                          "paths.glossary", "postprocess.glossary_enabled", "postprocess.glossary_v2",
                          "postprocess.llm.enabled", "speakers.weak_voice_threshold", "asr.normalize",
                          "asr.bias", "asr.bias_weight",
                          "postprocess.llm.backend", "postprocess.llm.model", "postprocess.llm.base_url",
                          "summary.mode", "summary.continuity", "summary.local_fallback_model", "summary.share_glossary",
                          "summary.enabled", "summary.backend", "summary.claude_model",
                          "summary.openai_model", "summary.openai_base_url",
                          "summary.deepseek_model", "summary.deepseek_base_url"}
    assert target_file(p, "asr.glossary") == local and target_file(p, "asr.backend") == p

    set_value(p, "asr.glossary", ["Papaya", "апельсин"])                            # личного файла ещё нет — создаётся
    text = local.read_text(encoding="utf-8")
    assert text.startswith("# Личные настройки этого Mac") and '[asr]\nglossary = ["Papaya", "апельсин"]\n' in text
    assert p.read_text(encoding="utf-8") == MAIN                                # общий файл не тронут
    assert load_config(p).asr.glossary == ["Papaya", "апельсин"]

    rules = [{"to": "Papaya", "from": ["папая", "папайо"]}]
    set_value(p, "asr.replacements", rules)
    assert load_config(p).asr.replacements == rules and p.read_text(encoding="utf-8") == MAIN
    assert '    { to = "Papaya", from = ["папая", "папайо"] },\n' in local.read_text(encoding="utf-8")
    set_value(p, "asr.glossary", [])                                            # пустой список — тоже личный: общий не «всплывает»
    assert load_config(p).asr.glossary == [] and "glossary = []" in local.read_text(encoding="utf-8")

    set_value(p, "paths.recordings", str(tmp_path / "мои записи"))              # путь с именем пользователя — тоже личный
    assert p.read_text(encoding="utf-8") == MAIN and "мои записи" in local.read_text(encoding="utf-8")
    assert load_config(p).recordings_dir == (tmp_path / "мои записи").resolve()

    set_value(p, "asr.backend", "parakeet")                                     # обычный ключ — в общий файл
    assert 'backend = "parakeet"' in p.read_text(encoding="utf-8") and "backend" not in local.read_text(encoding="utf-8")
    set_value(p, "output.raw_keep_days", 7)
    assert "raw_keep_days = 7" in p.read_text(encoding="utf-8")

    with pytest.raises(ConfigEditError):                                        # негодное значение не создаёт и не портит файлы
        set_value(tmp_path / "other.toml", "asr.replacements", [{"to": "а1", "from": ["б1"]}, {"to": "б1", "from": ["в1"]}])
    assert not (tmp_path / "other.local.toml").exists()


def test_key_overridden_locally_is_edited_where_it_lives(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(MAIN, encoding="utf-8")
    local = tmp_path / "config.local.toml"
    local.write_text('[output]\nraw_keep_days = 7   # на этом Mac мало места\n', encoding="utf-8")
    assert load_config(p).output.raw_keep_days == 7 and target_file(p, "output.raw_keep_days") == local
    set_value(p, "output.raw_keep_days", 30)                                    # иначе правка в общем файле осталась бы невидимой
    assert load_config(p).output.raw_keep_days == 30 and p.read_text(encoding="utf-8") == MAIN
    assert "raw_keep_days = 30   # на этом Mac мало места" in local.read_text(encoding="utf-8")
    local.write_text("[output\n", encoding="utf-8")
    with pytest.raises(ConfigEditError, match="config.local.toml не читается"):
        set_value(p, "output.raw_keep_days", 30)


def test_owner_name_is_personal_too(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(MAIN, encoding="utf-8")
    set_value(p, "speakers.self_name", "Борис")                                 # имя владельца в git не попадает
    assert load_config(p).speakers.self_name == "Борис" and p.read_text(encoding="utf-8") == MAIN
    assert 'self_name = "Борис"' in (tmp_path / "config.local.toml").read_text(encoding="utf-8")


def test_cli_config_shows_merged_values_and_writes_personal_keys_locally(tmp_path, capsys):
    p = tmp_path / "config.toml"
    p.write_text(MAIN, encoding="utf-8")
    c = ["--config", str(p)]
    assert main(c + ["config", "set", "asr.replacements", json.dumps([{"to": "Papaya", "from": ["папая"]}], ensure_ascii=False)]) == 0
    snap = json.loads(capsys.readouterr().out)
    assert snap["values"]["asr.replacements"] == [{"to": "Papaya", "from": ["папая"]}]
    assert snap["values"]["asr.glossary"] == ["Melon", "UFO"]                    # пока не перекрыт — из общего файла
    assert snap["config"] == str(p.resolve()) and snap["local_config"] == str((tmp_path / "config.local.toml").resolve())
    assert p.read_text(encoding="utf-8") == MAIN and snapshot(p)["values"] == snap["values"]


def test_repo_ships_a_template_and_no_personal_lists():
    """В репозитории — только образец; настоящие термины и словарь владельца лежат в config.local.toml вне git."""
    main_text = (ROOT / "config.toml").read_text(encoding="utf-8")
    assert "replacements" not in "".join(line for line in main_text.splitlines(True) if not line.lstrip().startswith("#"))
    from meetscribe.config import tomllib
    shared = tomllib.loads(main_text)
    assert shared["asr"]["glossary"] == []
    assert "app" not in shared and "apps" not in shared                         # приложения для встреч — тоже личное
    assert load_config(ROOT / "config.toml").apps == [] if not (ROOT / "config.local.toml").exists() else True
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").split()
    assert "config.local.toml" in ignored
    example = ROOT / "config.local.example.toml"
    assert example.exists()


def test_template_works_as_a_local_file(tmp_path):
    shutil.copy(ROOT / "config.toml", tmp_path / "config.toml")
    shutil.copy(ROOT / "config.local.example.toml", tmp_path / "config.local.toml")
    c = load_config(tmp_path / "config.toml")
    assert c.asr.glossary and c.asr.replacements                                # образец читается и что-то задаёт
    calls, standup = c.apps
    assert calls.key == "calls" and calls.configured and calls.enabled and calls.exclude_title_regex
    assert standup.title == "Планёрка" and standup.configured and not standup.enabled
    assert [a.key for a in c.active_apps] == ["calls"]
    from meetscribe import replacements as repl
    assert repl.normalize(c.asr.replacements) == c.asr.replacements             # и словарь в нём годный
