import subprocess
from pathlib import Path

import pytest

from meetscribe.config import load_config


@pytest.fixture
def cfg(tmp_path):
    (tmp_path / "config.toml").write_text(
        '[paths]\nrecordings = "rec"\nvoices = "voices/voices.json"\n'
        '[apps.calls]\nowner_name = "Созвон"\nbundle_id = "ru.example.calls"\n'
        '[watch]\nstart_after_polls = 2\nstop_after_s = 10\nmin_duration_s = 5\n'
        '[speakers]\nself_name = "Андрей"\n',
        encoding="utf-8",
    )
    return load_config(tmp_path / "config.toml")


def make_wav(path: Path, seconds: float, freq: int = 440, silent: bool = False):
    src = "anullsrc=r=16000:cl=mono" if silent else f"sine=frequency={freq}:sample_rate=16000"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", src, "-t", str(seconds), str(path)],
        check=True,
    )
