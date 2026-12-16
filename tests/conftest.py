import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from meetscribe.config import load_config


@pytest.fixture(autouse=True)
def fake_keychain(tmp_path_factory, monkeypatch):
    """Ни один тест не ходит в настоящую связку ключей и не видит настоящих ключей служб из окружения."""
    d = tmp_path_factory.mktemp("keychain")
    prog = d / "security"
    prog.write_text(f"#!{sys.executable}\n" + (Path(__file__).parent / "fake_security.py").read_text(encoding="utf-8"),
                    encoding="utf-8")
    prog.chmod(prog.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("MEETSCRIBE_SECURITY", str(prog))
    monkeypatch.setenv("FAKE_KEYCHAIN_FILE", str(d / "store.json"))
    for name in ("OPENAI_API_KEY", "DEEPSEEK_API_KEY", "FAKE_KEYCHAIN_LOCKED"):
        monkeypatch.delenv(name, raising=False)
    return d / "store.json"


@pytest.fixture(autouse=True)
def plenty_of_memory(monkeypatch):
    """Тесты не зависят от того, сколько памяти свободно на этой машине: тяжёлые шаги не ждут.
    (Само ожидание проверяется в test_stages.py — там свободная память подставляется явно.)"""
    monkeypatch.setenv("MEETSCRIBE_FREE_GB", "64")


@pytest.fixture
def cfg(tmp_path):
    (tmp_path / "config.toml").write_text(
        '[paths]\nrecordings = "rec"\nvoices = "voices/voices.json"\nglossary = "voices/glossary.yaml"\n'
        '[apps.calls]\nowner_name = "Созвон"\nbundle_id = "ru.example.calls"\n'
        '[watch]\nstart_after_polls = 2\nstop_after_s = 10\nmin_duration_s = 5\n'
        '[speakers]\nself_name = "Матвей"\n',
        encoding="utf-8",
    )
    return load_config(tmp_path / "config.toml")


def make_wav(path: Path, seconds: float, freq: int = 440, silent: bool = False):
    src = "anullsrc=r=16000:cl=mono" if silent else f"sine=frequency={freq}:sample_rate=16000"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", src, "-t", str(seconds), str(path)],
        check=True,
    )
