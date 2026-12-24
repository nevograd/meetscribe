"""GigaAM через onnx-asr: v3 e2e — модель приложения, v4 — кандидат на замену (пока только в бенчмарке).

Берём ONNX-версию (`istupakov/gigaam-v3-onnx`, вариант e2e_rnnt): ей не нужны ни torch, ни код из
репозитория модели — только onnxruntime. Считается на процессоре.

GigaAM обучена на коротких фразах, поэтому длинную запись режем по паузам (Silero VAD, куски до 20 с)
и распознаём по кускам. Модель отдаёт подслова и время, когда каждое из них «выпало» из декодера;
слова собирает words_from_tokens(). Язык — только русский. Глоссарий при распознавании — только если включена
подсветка терминов ([asr] bias, asr/bias.py: свой цикл выбора токенов у загруженной модели); иначе термины правятся
после распознавания.

v4 (класс GigaAMv4) отличается набором файлов: у неё два декодера (rnnt и ctc) и два вывода на каждый — «сырой»
и e2e, с пунктуацией. Нужен onnx-asr не старше 0.13; код из репозитория модели не запускается и здесь.
"""
from __future__ import annotations

import math
from pathlib import Path

from ..config import AsrCfg
from ..models import Word

MODEL = "gigaam-v3-e2e-rnnt"                # имя модели в onnx-asr
MODEL_ID = "istupakov/gigaam-v3-onnx (v3_e2e_rnnt)"
MAX_SEGMENT_S = 20.0
TAIL_S = 0.24                               # сколько длится слово после своего последнего подслова
MIN_WORD_S = 0.02
RATE = 16_000
BATCH = 8                                   # сколько кусков модель берёт за раз (столько же берёт onnx-asr с VAD)
PROVIDERS = ["CPUExecutionProvider"]
# знаки, которые модель иногда отдаёт отдельным «словом», а пишутся они слитно с предыдущим
_CLOSING = frozenset(".,?!:;…»)%\"'")


def words_from_tokens(tokens: list[str], timestamps: list[float], logprobs: list[float] | None = None,
                      offset: float = 0.0, end: float | None = None) -> list[Word]:
    """Слова с таймкодами из подслов модели.

    tokens — подслова, пробел в начале подслова означает начало нового слова («ра», «бо», «та», « идёт»).
    timestamps — время каждого подслова от начала куска, offset — начало куска в записи, end — его конец.
    Конца слова модель не сообщает: считаем, что слово длится до следующего, но не дольше TAIL_S после
    своего последнего подслова.
    """
    raw: list[dict] = []
    for i, tok in enumerate(tokens):
        if tok.startswith("<") and tok.endswith(">"):          # <unk>, <blk> и прочие служебные
            continue
        ts = offset + float(timestamps[i])
        for j, part in enumerate(tok.split(" ")):
            if j > 0 or not raw:
                raw.append({"text": "", "start": ts, "last": ts, "lp": []})
            if not part:
                continue
            cur = raw[-1]
            if not cur["text"]:
                cur["start"] = cur["last"] = ts
            cur["text"] += part
            if any(c.isalnum() for c in part):                  # знак препинания «выпадает» уже в паузе
                cur["last"] = ts
            if logprobs is not None:
                cur["lp"].append(float(logprobs[i]))
    merged: list[dict] = []
    for w in raw:
        if not w["text"]:
            continue
        if merged and all(c in _CLOSING for c in w["text"]):
            merged[-1]["text"] += w["text"]
            merged[-1]["lp"] += w["lp"]
        else:
            merged.append(w)
    words: list[Word] = []
    for i, w in enumerate(merged):
        stop = w["last"] + TAIL_S
        if i + 1 < len(merged):
            stop = min(stop, merged[i + 1]["start"])
        if end is not None:
            stop = min(stop, end)
        stop = max(stop, w["start"] + MIN_WORD_S)
        prob = round(math.exp(sum(w["lp"]) / len(w["lp"])), 3) if w["lp"] else None
        words.append(Word(round(w["start"], 2), round(stop, 2), w["text"], prob))
    return words


def read_wav16(wav: Path):
    """Звук 16 кГц моно s16 (такой готовит audio.to_asr_wav) — числами от −1 до 1."""
    import wave

    import numpy as np

    with wave.open(str(wav), "rb") as f:
        if (f.getframerate(), f.getnchannels(), f.getsampwidth()) != (RATE, 1, 2):
            raise ValueError(f"{Path(wav).name}: нужен WAV 16 кГц моно s16")
        return np.frombuffer(f.readframes(f.getnframes()), dtype="<i2").astype("float32") / 32768.0


def speech_segments(wav: Path) -> list[tuple[float, float]]:
    """Куски речи, на которые запись режет GigaAM в приложении (Silero VAD, до 20 с): [(начало, конец)] в секундах."""
    import numpy as np
    import onnx_asr  # type: ignore

    sound = read_wav16(wav)
    vad = onnx_asr.load_vad("silero", providers=PROVIDERS)
    if not len(sound):
        return []
    found = vad.segment_batch(sound[None, :], np.array([len(sound)], dtype=np.int64), RATE,
                              max_speech_duration_s=MAX_SEGMENT_S)
    return [(a / RATE, b / RATE) for a, b in next(iter(found))]


class GigaAM:
    name = "gigaam"
    model_id = MODEL_ID

    def __init__(self, cfg: AsrCfg):
        self.cfg = cfg
        self._model = None
        self._asr = None
        self.bias_info: dict | None = None

    def set_bias(self, items: list[str], weight: float) -> dict:
        """Подсветка терминов (asr/bias.py) для всего дальнейшего распознавания этой моделью; пустой список или
        вес 0 — выключить. Ответ: {"phrases": сколько терминов вошло, "weight"}."""
        from . import bias

        self.load()
        self.bias_info = bias.attach(self._asr.asr, items, weight)
        return self.bias_info

    def bias_stats(self) -> dict | None:
        """Сколько раз с начала подсветки термин пробовали, дописали и взяли (asr/bias.py)."""
        stats = getattr(self._asr.asr, "_bias_stats", None) if self._asr is not None else None
        return dict(stats) if stats else None

    def _load_asr(self):
        import onnx_asr  # type: ignore

        # onnx-asr сначала ищет файлы в кэше моделей и в сеть идёт, только если их там нет.
        return onnx_asr.load_model(MODEL, providers=PROVIDERS)

    def _options(self) -> dict:
        """Добавочные параметры распознавания (язык задаётся только у многоязычной модели)."""
        return {}

    def load(self) -> None:
        """Загрузить модель заранее — чтобы замер времени распознавания не включал загрузку."""
        if self._asr is None:
            self._asr = self._load_asr()

    def _load(self):
        if self._model is None:
            import onnx_asr  # type: ignore

            self.load()
            vad = onnx_asr.load_vad("silero", providers=PROVIDERS)
            self._model = self._asr.with_vad(vad, max_speech_duration_s=MAX_SEGMENT_S).with_timestamps()
        return self._model

    def transcribe_segments(self, wav: Path, segments: list[tuple[float, float]]) -> list[Word]:
        """То же распознавание, но по готовым кускам речи (бенчмарк режет запись одинаково для всех моделей)."""
        self.load()
        sound = read_wav16(wav)
        asr = self._asr.with_timestamps()
        words: list[Word] = []
        for i in range(0, len(segments), BATCH):
            part = segments[i:i + BATCH]
            results = asr.recognize([sound[int(a * RATE):int(b * RATE)] for a, b in part], sample_rate=RATE,
                                    **self._options())
            for (a, b), res in zip(part, results):
                if res.tokens and res.timestamps is not None:
                    words += words_from_tokens(res.tokens, res.timestamps, res.logprobs, offset=a, end=b)
        return words

    def transcribe(self, wav: Path, glossary: list[str], language: str) -> list[Word]:
        words: list[Word] = []
        for seg in self._load().recognize(str(wav), **self._options()):
            if not seg.tokens or seg.timestamps is None:
                continue
            words += words_from_tokens(seg.tokens, seg.timestamps, seg.logprobs, offset=seg.start, end=seg.end)
        return words


class GigaAMv4(GigaAM):
    """GigaAM v4: decoder — rnnt | ctc, e2e — с пунктуацией и заглавными буквами, иначе «сырой» вывод.

    Файлы берутся из папки, скачанной по команде владельца (trial.py); сама модель ничего не скачивает."""

    def __init__(self, cfg: AsrCfg, decoder: str = "rnnt", e2e: bool = True):
        super().__init__(cfg)
        self.decoder, self.e2e = decoder, e2e
        self.name = f"gigaam_v4_{decoder}" + ("" if e2e else "_raw")
        self.model_id = f"istupakov/gigaam-v4-onnx (v4_{decoder}{'_e2e' if e2e else ''})"

    def _load_asr(self):
        import onnx_asr  # type: ignore

        folder = candidate_folder(f"gigaam_v4_{self.decoder}")
        return onnx_asr.load_model(f"gigaam-v4-{'e2e-' if self.e2e else ''}{self.decoder}", folder, providers=PROVIDERS)


def candidate_folder(name: str) -> Path:
    """Папка модели-кандидата, скачанной по команде владельца (trial.py); сама модель ничего не скачивает."""
    from ..trial import snapshot

    folder = snapshot(name)
    if folder is None:
        raise RuntimeError(f"модель {name} не скачана — команда: meetscribe trial download {name}")
    return folder


class GigaAMMultilingual(GigaAM):
    """GigaAM Multilingual v2 RNN-T с пунктуацией. Языки задаются: «ru-en» — встречи русские с английскими словами."""

    name = "gigaam_multilingual_v2"
    model_id = "istupakov/gigaam-multilingual-v2-onnx (multilingual_v2_rnnt_e2e, ru-en)"
    language = "ru-en"

    def _options(self) -> dict:
        return {"language": self.language}

    def _load_asr(self):
        import onnx_asr  # type: ignore

        return onnx_asr.load_model("gigaam-multilingual-v2-e2e-rnnt", candidate_folder(self.name), providers=PROVIDERS)


# файлы дообученной v4 названы не так, как их ищет onnx-asr: {имя, которое он ждёт: имя в репозитории модели}
DEV_NAMES = {"config.json": "config.json", "v4_rnnt_encoder.onnx": "encoder.int8.onnx",
             "v4_rnnt_e2e_decoder.onnx": "decoder.onnx", "v4_rnnt_e2e_joint.onnx": "joint.onnx",
             "v4_rnnt_e2e_vocab.txt": "vocab.txt"}


def renamed_view(source: Path, names: dict[str, str], view: Path) -> Path:
    """Папка ссылок на файлы скачанной модели под другими именами; сами файлы не трогаются и не копируются."""
    view.mkdir(parents=True, exist_ok=True)
    for new, old in names.items():
        link = view / new
        link.unlink(missing_ok=True)
        link.symlink_to((source / old).resolve())
    return view


class GigaAMDev(GigaAM):
    """GigaAM v4 e2e, дообученная под ИТ-термины (сторонний репозиторий, веса int8)."""

    name = "gigaam_dev"
    model_id = "Valeriy-P/gigaam-dev-onnx (int8)"

    def _load_asr(self):
        import onnx_asr  # type: ignore

        from ..trial import trial_dir

        view = renamed_view(candidate_folder(self.name), DEV_NAMES, trial_dir() / "views" / self.name)
        return onnx_asr.load_model("gigaam-v4-e2e-rnnt", view, providers=PROVIDERS)


class FluidSpeechPro(GigaAM):
    """Дообученный Parakeet v3 (веса int8). Распознаётся тем же путём, что GigaAM: через onnx-asr по кускам речи."""

    name = "fluid_speech_pro"
    model_id = "FluidVoice-Labs/fluid-speech-pro-onnx (int8)"

    def _load_asr(self):
        import onnx_asr  # type: ignore

        return onnx_asr.load_model("nemo-conformer-tdt", candidate_folder(self.name), quantization="int8",
                                   providers=PROVIDERS)
