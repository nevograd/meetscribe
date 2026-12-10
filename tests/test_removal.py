"""Встреча или только её аудио — в Корзину (пункты «Удалить встречу» и «Удалить все аудио» в меню приложения)."""
import json
from pathlib import Path

import pytest

from meetscribe.cli import main
from meetscribe.removal import RemovalError, trash_audio, trash_meeting
from meetscribe.status import SUMMARY_STATE, sessions, write_status
from meetscribe.util import now_iso, write_json_atomic

NAME = "2026-12-04_1100"
AUDIO = {"mic.wav": 100, "system.wav": 400, f"{NAME}.mp3": 50}
KEPT = [f"{NAME}.json", f"{NAME}.txt", f"{NAME}_итоги.md", "speakers.json", "status.json"]


@pytest.fixture
def trash(tmp_path, monkeypatch):
    """Корзина во временной папке: тесты не трогают настоящую."""
    home = tmp_path / "home"
    (home / ".Trash").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home / ".Trash"


def make_session(root: Path, name: str = NAME, state: str = "done", transcript: bool = True) -> Path:
    d = root / name
    d.mkdir(parents=True)
    for f, n in AUDIO.items():
        (d / f.replace(NAME, name)).write_bytes(b"x" * n)
    (d / "clips").mkdir()
    (d / "clips" / "SPEAKER_00_1.mp3").write_bytes(b"x" * 7)
    if transcript:
        write_json_atomic(d / f"{name}.json", {"version": 2, "processed_at": "2026-12-04T12:00:00+03:00"})
        (d / f"{name}.txt").write_text("# стенограмма\n", encoding="utf-8")
        (d / f"{name}_итоги.md").write_text("## Кратко\n", encoding="utf-8")
        (d / "speakers.json").write_text("{}", encoding="utf-8")
    write_status(d, state, "")
    return d


def test_audio_goes_to_trash_as_one_folder_and_transcript_stays(tmp_path, trash):
    root = tmp_path / "rec"
    d = make_session(root)
    assert sessions(root)[0]["audio_bytes"] == 557
    res = trash_audio(root, NAME)
    assert res["what"] == "audio" and res["bytes"] == 557
    assert res["files"] == sorted([*AUDIO, "clips"])
    dst = Path(res["trash"])
    assert dst.parent == trash and dst.name.startswith(f"{NAME} — аудио (meetscribe ")
    assert sorted(p.name for p in dst.iterdir()) == sorted([*AUDIO, "clips"])
    assert sorted(p.name for p in d.iterdir()) == sorted(KEPT)      # стенограмма, итоги, отпечатки — на месте
    row = sessions(root)[0]
    assert row["audio_bytes"] == 0 and row["mp3"] is None and row["txt"] and row["state"] == "done"
    with pytest.raises(RemovalError, match="аудио у этой встречи уже нет"):
        trash_audio(root, NAME)


def test_audio_is_kept_while_it_is_all_the_meeting_has(tmp_path, trash):
    root = tmp_path / "rec"
    make_session(root, "2026-12-04_1200", state="recorded", transcript=False)
    make_session(root, "2026-12-04_1300", state="error", transcript=False)
    make_session(root, "2026-12-04_1400", state="done", transcript=False)     # статус есть, а стенограммы нет
    for name in ("2026-12-04_1200", "2026-12-04_1300", "2026-12-04_1400"):
        with pytest.raises(RemovalError, match="ещё нет стенограммы"):
            trash_audio(root, name)
        assert (root / name / "system.wav").exists()
    # такую встречу можно убрать только целиком
    res = trash_meeting(root, "2026-12-04_1300")
    assert res["what"] == "meeting" and not (root / "2026-12-04_1300").exists()
    assert Path(res["trash"]).parent == trash and (Path(res["trash"]) / "system.wav").exists()
    assert [r["session"] for r in sessions(root)] == ["2026-12-04_1400", "2026-12-04_1200"]


def test_busy_meeting_is_not_touched(tmp_path, trash):
    root = tmp_path / "rec"
    rec = make_session(root, "2026-12-04_1200", state="recording", transcript=False)
    run = make_session(root, "2026-12-04_1300", state="running", transcript=False)
    summ = make_session(root, "2026-12-04_1400")
    write_json_atomic(summ / SUMMARY_STATE, {"state": "running", "updated_at": now_iso()})
    for d, why in ((rec, "идёт запись"), (run, "обрабатывается"), (summ, "пишутся итоги")):
        for fn in (trash_meeting, trash_audio):
            with pytest.raises(RemovalError, match=why):
                fn(root, d.name)
        assert (d / "system.wav").exists()
    assert not list(trash.iterdir())


def test_only_meetings_in_the_recordings_folder(tmp_path, trash):
    root = tmp_path / "rec"
    make_session(root)
    (root / ".control").mkdir()
    (root / "_test").mkdir()
    other = tmp_path / "other"
    other.mkdir()
    for bad in ("", ".control", "_test", "..", "../other", str(other), "2026-01-01_0000"):
        with pytest.raises(RemovalError, match="нет такой встречи"):
            trash_meeting(root, bad)
    assert other.is_dir() and (root / ".control").is_dir() and not list(trash.iterdir())


def test_cli_trash(cfg, trash, capsys):
    c = ["--config", str(cfg.root / "config.toml")]
    make_session(cfg.recordings_dir)
    capsys.readouterr()
    assert main(c + ["trash", NAME, "--audio"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["what"] == "audio" and out["bytes"] == 557
    assert main(c + ["trash", NAME, "--audio"]) == 1
    assert "аудио у этой встречи уже нет" in capsys.readouterr().err
    assert main(c + ["trash", NAME]) == 0
    assert json.loads(capsys.readouterr().out)["what"] == "meeting"
    assert not (cfg.recordings_dir / NAME).exists() and len(list(trash.iterdir())) == 2
