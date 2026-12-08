"""Итоги через внешние службы: ключ в связке ключей, запрос к службе, ошибки, настройки подключения, удаление модели.

Службы — подставной сервер на этом же компьютере; связка ключей — подставная программа (conftest.fake_keychain).
"""
import io
import json
import signal

import pytest

from meetscribe import keys, minutes, modelstore
from meetscribe.cli import main
from meetscribe.config import load_config
from meetscribe.config_edit import LOCAL_KEYS, ConfigEditError, parse_value, set_value
from meetscribe.status import SUMMARY_STATE, summary_path

from fake_service import Service
from test_minutes import NAME, _until, _watch, session

# подставной ключ; собран из частей, чтобы поиск секретов в репозитории не принимал его за настоящий
KEY = "-".join(["sk", "test", "Abc_123.def456"])


@pytest.fixture
def service():
    s = Service()
    yield s
    s.close()


def with_service(cfg, service, name="openai", model="pelican-2"):
    conf = cfg.root / "config.toml"
    conf.write_text(conf.read_text(encoding="utf-8") + f'[summary]\nbackend = "{name}"\n{name}_model = "{model}"\n'
                    f'{name}_base_url = "{service.url}"\ntimeout_s = 10\n', encoding="utf-8")
    return load_config(conf)


# -- ключи ------------------------------------------------------------------------------------------------

def test_key_is_kept_in_the_keychain_and_never_in_process_arguments(fake_keychain, monkeypatch):
    assert keys.get("openai") == (None, None) and keys.source("deepseek") is None
    keys.put("openai", f"  {KEY}\n")
    assert keys.get("openai") == (KEY, "keychain") and keys.get("deepseek") == (None, None)
    argv = (fake_keychain.parent / "store.json.argv").read_text(encoding="utf-8")
    assert KEY not in argv and "find-generic-password" in argv          # ключ ушёл через stdin, не аргументом
    keys.put("openai", KEY + "x")                                        # замена
    assert keys.get("openai")[0] == KEY + "x"
    assert keys.remove("openai") is True and keys.remove("openai") is False
    assert keys.get("openai") == (None, None)

    monkeypatch.setenv("DEEPSEEK_API_KEY", " env-key-12345 ")            # запасной путь: переменная окружения
    assert keys.get("deepseek") == ("env-key-12345", "env")
    keys.put("deepseek", KEY)
    assert keys.get("deepseek") == (KEY, "keychain")                     # связка главнее


@pytest.mark.parametrize("bad", ["", "   ", "short", "sk-with space-12345", 'sk-quote"12345678', "sk-кириллица-123456",
                                 "sk-new\nline-12345678", "a" * 401])
def test_bad_keys_are_rejected_without_echoing_them(bad):
    with pytest.raises(keys.KeyStoreError) as e:
        keys.put("openai", bad)
    assert bad.strip() == "" or bad.strip() not in str(e.value)
    assert keys.get("openai") == (None, None)


def test_keychain_failures_are_reported(monkeypatch):
    with pytest.raises(keys.KeyStoreError, match="только для способов"):
        keys.put("claude", KEY)
    monkeypatch.setenv("FAKE_KEYCHAIN_LOCKED", "1")                      # программа вернула 0, но ничего не записала
    with pytest.raises(keys.KeyStoreError, match="не сохранила"):
        keys.put("openai", KEY)
    monkeypatch.setenv("MEETSCRIBE_SECURITY", "/нет/такой/программы")    # не macOS: связки нет
    assert keys.get("openai") == (None, None)
    with pytest.raises(keys.KeyStoreError, match="не ответила"):
        keys.put("openai", KEY)
    monkeypatch.setenv("OPENAI_API_KEY", "env-key-12345")
    assert keys.get("openai") == ("env-key-12345", "env")


# -- запрос к службе ----------------------------------------------------------------------------------------

def test_service_gets_the_transcript_and_the_key_in_the_header(cfg, service):
    cfg = with_service(cfg, service)
    keys.put("openai", KEY)
    sd = session(cfg)
    res = minutes.write(sd, cfg)
    assert res["backend"] == "openai" and res["model"] == "pelican-2-0801"       # модель — та, что назвала служба
    (req,) = service.requests
    assert req["path"] == "/v1/chat/completions" and req["auth"] == f"Bearer {KEY}"
    assert set(req["body"]) == {"model", "messages"} and req["body"]["model"] == "pelican-2"
    system, user = req["body"]["messages"]
    assert system == {"role": "system", "content": minutes.SYSTEM} and user["role"] == "user"
    assert "Давайте про поставку" in user["content"] and "Участники" in user["content"]
    text = summary_path(sd).read_text(encoding="utf-8")
    assert "## Задачи" in text and "службой ChatGPT: pelican-2-0801" in text and KEY not in text


def test_deepseek_uses_its_own_key_address_and_signature(cfg, service):
    cfg = with_service(cfg, service, "deepseek", "mango-pro")
    keys.put("openai", KEY)                                              # чужой ключ не подходит
    sd = session(cfg)
    with pytest.raises(minutes.MinutesError, match="нет ключа API"):
        minutes.write(sd, cfg)
    assert service.requests == []
    keys.put("deepseek", "sk-deep-00112233")
    minutes.write(sd, cfg)
    assert service.requests[0]["auth"] == "Bearer sk-deep-00112233"
    assert "службой DeepSeek: pelican-2-0801" in summary_path(sd).read_text(encoding="utf-8")


@pytest.mark.parametrize("code, payload, expect", [
    (401, {"error": {"message": f"Incorrect API key provided: {KEY}", "code": "invalid_api_key"}}, "не приняла ключ"),
    (402, {"error": {"message": "Insufficient Balance"}}, "не хватает средств"),
    (429, {"error": {"message": "You exceeded your quota", "type": "insufficient_quota"}}, "не хватает средств"),
    (429, {"error": {"message": "slow down", "type": "rate_limit_error"}}, "слишком много запросов: slow down"),
    (404, {"error": {"message": "The model `pelican-2` does not exist", "code": "model_not_found"}}, "не знает модели «pelican-2»"),
    (403, {"error": {"message": "Country not supported", "code": "unsupported_country_region_territory"}}, "из этой страны"),
    (400, {"error": {"message": f"bad request for key {KEY} and sk-other-999999"}}, r"не приняла запрос \(код 400\): bad request for key … and …"),
    (503, b"<html>overloaded</html>", "сбой на её стороне"),
    (200, b"<html>login page</html>", "не по протоколу"),
    (200, {"choices": []}, "не по протоколу"),
    (200, {"choices": [{"message": {"content": "  "}, "finish_reason": "length"}]}, r"пустой ответ \(причина: length\)"),
])
def test_service_errors_are_explained_without_the_key(cfg, service, code, payload, expect):
    cfg = with_service(cfg, service)
    keys.put("openai", KEY)
    sd = session(cfg)
    service.reply = (code, payload)
    with pytest.raises(minutes.MinutesError, match=expect) as e:
        minutes.write(sd, cfg)
    assert KEY not in str(e.value) and "sk-other" not in str(e.value)
    assert not summary_path(sd).exists()
    res = minutes.run(sd, cfg, log=lambda m: None)                       # и в состоянии встречи ключа нет
    assert res["state"] == "error" and KEY not in json.dumps(res, ensure_ascii=False)


def test_redirect_is_an_error_and_the_key_does_not_follow_it(cfg, service):
    other = Service()
    try:
        cfg = with_service(cfg, service)
        keys.put("openai", KEY)
        service.reply = (302, {})
        service.headers = {"Location": other.url + "/chat/completions"}
        with pytest.raises(minutes.MinutesError, match="переадресует"):
            minutes.get_backend(cfg, "openai").generate("s", "u")
        assert len(service.requests) == 1 and other.requests == []
    finally:
        other.close()


def test_no_connection_no_model_and_timeouts(cfg, service, monkeypatch):
    cfg = with_service(cfg, service, model="")
    keys.put("openai", KEY)
    with pytest.raises(minutes.MinutesError, match="не задана модель"):
        minutes.get_backend(cfg, "openai").generate("s", "u")
    be = minutes.ApiBackend("openai", load_config(cfg.root / "config.toml").summary)
    be._model, be.url = "pelican-2", "http://127.0.0.1:9"               # порт, на котором никто не слушает
    with pytest.raises(minutes.MinutesError, match="нет связи со службой «ChatGPT»"):
        be.generate("s", "u")

    class Slow:
        def open(self, req, timeout):
            raise TimeoutError("timed out")
    be = minutes.ApiBackend("openai", cfg.summary, key=KEY, opener=Slow())
    be._model = "pelican-2"
    with pytest.raises(minutes.MinutesError, match="не ответила за 10 с"):
        be.generate("s", "u")


@pytest.mark.parametrize("url, ok", [
    ("https://api.example.com/v1/", True), ("http://127.0.0.1:8080/v1", True), ("http://localhost:1234", True),
    ("http://api.example.com/v1", False), ("api.example.com", False), ("ftp://example.com", False),
    ("https://user:pass" + "@" + "example.com/v1", False), ("https://example.com/v1?key=abc", False),
    ("https://example.com:порт", False), ("", False),
])
def test_service_address_must_be_encrypted_and_plain(url, ok):
    if ok:
        assert minutes.base_url(url) == url.rstrip("/")
    else:
        with pytest.raises(minutes.MinutesError):
            minutes.base_url(url)


def test_long_transcript_goes_to_a_service_in_one_request(cfg, service):
    cfg = with_service(cfg, service)
    keys.put("openai", KEY)
    be = minutes.get_backend(cfg, "openai")
    assert be.whole is False and be.max_chars >= 300_000 and be.chunk_chars > minutes.CHUNK_CHARS
    data = json.loads((session(cfg) / f"{NAME}.json").read_text(encoding="utf-8"))
    data["utterances"] = data["utterances"] * 200                        # около 100 тысяч знаков
    minutes.compose(be, data, cfg)
    assert len(service.requests) == 1


# -- проверка подключения -----------------------------------------------------------------------------------

def test_connection_check(cfg, service, capsys, monkeypatch, tmp_path):
    cfg = with_service(cfg, service)
    conf = str(cfg.root / "config.toml")
    assert main(["--config", conf, "summary-backend", "check", "openai"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and "нет ключа API" in out["message"] and service.requests == []

    keys.put("openai", KEY)
    assert main(["--config", conf, "summary-backend", "check", "openai"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"backend": "openai", "ok": True, "model": "pelican-2-0801", "message": out["message"]}
    assert "отвечает" in out["message"] and KEY not in json.dumps(out)
    sent = service.requests[0]["body"]["messages"][1]["content"]
    assert "Проверка связи" in sent and "поставку" not in sent           # текста встреч в проверочном запросе нет

    service.reply = (401, {"error": {"message": "bad key"}})
    assert main(["--config", conf, "summary-backend", "check", "openai"]) == 1
    assert "не приняла ключ" in json.loads(capsys.readouterr().out)["message"]

    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hub"))            # локальная модель: не скачана
    assert main(["--config", conf, "summary-backend", "check", "local"]) == 1
    msg = json.loads(capsys.readouterr().out)["message"]
    assert "не скачана" in msg or "не установлен пакет" in msg
    with pytest.raises(minutes.MinutesError, match="неизвестный способ"):
        minutes.check(cfg, "облако")


def test_key_commands_read_stdin_and_never_print_the_key(cfg, capsys, monkeypatch):
    conf = str(cfg.root / "config.toml")
    monkeypatch.setattr("sys.stdin", io.StringIO(KEY + "\n"))
    assert main(["--config", conf, "summary-backend", "key", "deepseek"]) == 0
    out = capsys.readouterr()
    assert json.loads(out.out) == {"backend": "deepseek", "has_key": True, "key_source": "keychain"}
    assert KEY not in out.out + out.err and keys.get("deepseek")[0] == KEY

    monkeypatch.setattr("sys.stdin", io.StringIO("с пробелом и кириллицей\n"))
    assert main(["--config", conf, "summary-backend", "key", "deepseek"]) == 1
    out = capsys.readouterr()
    assert "не похож на ключ" in out.err and "кириллицей" not in out.err and keys.get("deepseek")[0] == KEY
    monkeypatch.setattr("sys.stdin", io.StringIO(KEY))
    assert main(["--config", conf, "summary-backend", "key", "claude"]) == 1          # у программы ключа нет
    capsys.readouterr()

    assert main(["--config", conf, "summary-backend", "forget", "deepseek"]) == 0
    assert json.loads(capsys.readouterr().out) == {"backend": "deepseek", "removed": True, "has_key": False,
                                                   "key_source": None}
    monkeypatch.setenv("DEEPSEEK_API_KEY", "env-key-12345")              # в окружении ключ остался — так и сказано
    assert main(["--config", conf, "summary-backend", "forget", "deepseek"]) == 0
    assert json.loads(capsys.readouterr().out) == {"backend": "deepseek", "removed": False, "has_key": True,
                                                   "key_source": "env"}


def test_engine_writes_summary_through_a_service_and_the_key_stays_out_of_the_log(cfg, service):
    """Настоящий `meetscribe watch --status-json`: заявка -> отдельный процесс -> запрос к службе -> событие и файл."""
    cfg = with_service(cfg, service)
    keys.put("openai", KEY)
    sd = session(cfg)
    minutes.request(sd)
    p = _watch(cfg, {})
    try:
        done, _ = _until(p, "summary_done")
        assert done["data"] == {"session": NAME, "md": str(summary_path(sd)), "backend": "openai", "model": "pelican-2-0801"}
    finally:
        p.send_signal(signal.SIGTERM)
        _, err = p.communicate(timeout=20)
    assert p.returncode == 0 and service.requests[0]["auth"] == f"Bearer {KEY}"
    assert KEY not in err and "поставку" not in err                       # ни ключа, ни текста встречи в журнале
    assert "службой ChatGPT" in summary_path(sd).read_text(encoding="utf-8")

    minutes.request(sd, force=True)                                         # служба перестала принимать ключ
    service.reply = (401, {"error": {"message": f"Incorrect API key provided: {KEY}"}})
    p = _watch(cfg, {})
    try:
        failed, _ = _until(p, "summary_failed")
        assert "не приняла ключ" in failed["data"]["message"] and KEY not in json.dumps(failed)
    finally:
        p.send_signal(signal.SIGTERM)
        _, err = p.communicate(timeout=20)
    assert KEY not in err and KEY not in (sd / SUMMARY_STATE).read_text(encoding="utf-8")
    assert "службой ChatGPT" in summary_path(sd).read_text(encoding="utf-8")   # прежние итоги на месте


# -- настройки ------------------------------------------------------------------------------------------------

def test_settings_list_shows_four_ways_and_what_each_needs(cfg, capsys, monkeypatch, tmp_path):
    conf = str(cfg.root / "config.toml")
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hub"))
    assert main(["--config", conf, "models", "list", "--json"]) == 0
    s = json.loads(capsys.readouterr().out)["summary"]
    assert [(b["id"], b["kind"]) for b in s["backends"]] == [("claude", "program"), ("openai", "api"),
                                                             ("deepseek", "api"), ("local", "local")]
    by = {b["id"]: b for b in s["backends"]}
    assert by["claude"]["connection"]["model"] == "sonnet" and by["local"]["connection"] is None
    for name, title in (("openai", "ChatGPT"), ("deepseek", "DeepSeek")):
        b = by[name]
        assert b["title"] == title and b["ready"] is False and "нет ключа API" in b["detail"]
        assert "отправляется на серверы" in b["note"] and b["model"] is None
        c = b["connection"]
        assert c["has_key"] is False and c["key_source"] is None and c["base_url"].startswith("https://")
        assert c["model"] == c["model_default"] and c["base_url"] == c["base_url_default"]

    keys.put("openai", KEY)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "env-key-12345")
    set_value(cfg.root / "config.toml", "summary.backend", "openai")
    assert main(["--config", conf, "models", "list", "--json"]) == 0
    raw = capsys.readouterr().out
    assert KEY not in raw and "env-key-12345" not in raw                  # сами ключи в списке не отдаются
    by = {b["id"]: b for b in json.loads(raw)["summary"]["backends"]}
    assert by["openai"]["ready"] and by["openai"]["selected"] and "связке ключей" in by["openai"]["detail"]
    assert by["openai"]["connection"]["key_source"] == "keychain"
    assert by["deepseek"]["ready"] and "DEEPSEEK_API_KEY" in by["deepseek"]["detail"]

    conf_path = cfg.root / "config.toml"
    conf_path.write_text(conf_path.read_text(encoding="utf-8") + '[summary]\nopenai_base_url = "http://example.com/v1"\n',
                         encoding="utf-8")                              # вписано руками, без шифрования
    assert main(["--config", conf, "models", "list", "--json"]) == 0
    by = {b["id"]: b for b in json.loads(capsys.readouterr().out)["summary"]["backends"]}
    assert by["openai"]["ready"] is False and "http://" in by["openai"]["detail"]


def test_connection_settings_are_personal_and_validated(tmp_path):
    conf = tmp_path / "config.toml"
    conf.write_text('[paths]\nrecordings = "rec"\n', encoding="utf-8")
    cfg = load_config(conf)
    assert cfg.summary.openai_base_url == "https://api.openai.com/v1" and cfg.summary.deepseek_base_url == "https://api.deepseek.com"
    assert cfg.summary.openai_model and cfg.summary.deepseek_model
    new = {"summary.claude_model": "opus", "summary.openai_model": "pelican-2", "summary.openai_base_url": "https://gw.example.com/v1/",
           "summary.deepseek_model": "mango-pro", "summary.deepseek_base_url": "http://localhost:8080"}
    assert set(new) <= LOCAL_KEYS
    for key, value in new.items():
        set_value(conf, key, parse_value(key, value))
    assert "summary" not in conf.read_text(encoding="utf-8")                    # общий файл (он в git) не тронут
    s = load_config(conf).summary
    assert (s.claude_model, s.openai_model, s.openai_base_url, s.deepseek_model, s.deepseek_base_url) == \
        ("opus", "pelican-2", "https://gw.example.com/v1", "mango-pro", "http://localhost:8080")
    set_value(conf, "summary.claude_model", parse_value("summary.claude_model", ""))    # пусто — модель самой программы
    assert load_config(conf).summary.claude_model == ""
    for key, bad in (("summary.openai_model", ""), ("summary.openai_model", "две модели"), ("summary.deepseek_model", 'a"b'),
                     ("summary.openai_base_url", "http://gw.example.com/v1"), ("summary.deepseek_base_url", "https://u:p" + "@" + "example.com"),
                     ("summary.openai_base_url", "")):
        with pytest.raises(ConfigEditError):
            parse_value(key, bad)
    with pytest.raises(ConfigEditError):
        parse_value("summary.openai_key", KEY)                                  # ключ в файл настроек не пишется


# -- удаление скачанной модели ------------------------------------------------------------------------------

def fake_model(cache, repo: modelstore.Repo, shared: bool = False) -> None:
    d = modelstore._repo_dir(repo.repo, cache)
    snap = d / "snapshots" / "abc"
    snap.mkdir(parents=True)
    (d / "blobs").mkdir()
    for i, f in enumerate(repo.files):
        blob = d / "blobs" / f"blob{i}"
        if shared and i == 0:                       # часть файлов библиотека кладёт в общую папку, в репозитории — ссылка
            real = cache / "blobs" / "ab" / f"{repo.repo.replace('/', '-')}-{i}"
            real.parent.mkdir(parents=True, exist_ok=True)
            real.write_bytes(b"x" * 1000)
            blob.symlink_to(real)
        else:
            blob.write_bytes(b"x" * 1000)
        (snap / f).symlink_to(blob)
    (cache / ".locks" / d.name).mkdir(parents=True)


def test_model_files_are_removed_from_the_cache_and_nothing_else(tmp_path):
    cache = tmp_path / "hub"
    spec, other = modelstore.SUMMARY_MODEL, modelstore.get_spec("gigaam")
    fake_model(cache, spec.repos[0], shared=True)
    for r in other.repos:
        fake_model(cache, r, shared=True)
    kept = cache / "blobs" / "ab" / "общий"
    kept.write_bytes(b"y" * 500)                                          # общий файл, на который ссылаются обе модели
    for s in (spec, other):
        (modelstore._repo_dir(s.repos[0].repo, cache) / "blobs" / "both").symlink_to(kept)
    assert modelstore.is_downloaded(spec, cache) and modelstore.is_downloaded(other, cache)

    freed = modelstore.remove(spec, cache)
    assert freed == 1000 * len(spec.repos[0].files)                       # свои файлы, включая лежавший в общей папке
    assert not modelstore.is_downloaded(spec, cache) and not modelstore._repo_dir(spec.repo, cache).exists()
    assert not (cache / ".locks" / modelstore._repo_dir(spec.repo, cache).name).exists()
    assert modelstore.is_downloaded(other, cache) and kept.exists()       # чужая модель и общий файл целы
    assert modelstore.remove(spec, cache) == 0                            # повтор ничего не ломает

    assert modelstore.remove(other, cache) == 1000 * sum(len(r.files) for r in other.repos) + 500
    assert not kept.exists() and list((cache / "blobs" / "ab").iterdir()) == []


def test_cli_removes_only_an_unused_model(cfg, capsys, monkeypatch, tmp_path):
    cache = tmp_path / "hub"
    monkeypatch.setenv("HF_HUB_CACHE", str(cache))
    conf = str(cfg.root / "config.toml")
    assert main(["--config", conf, "models", "remove", "summary_local"]) == 1
    assert "не скачана" in capsys.readouterr().err
    fake_model(cache, modelstore.SUMMARY_MODEL.repos[0])
    selected = modelstore.get_spec(cfg.asr.backend)
    for r in selected.repos:
        fake_model(cache, r)

    sd = session(cfg)
    minutes.set_state(sd, "running", "пишу итоги", backend="local")
    assert main(["--config", conf, "models", "remove", "summary_local"]) == 1
    assert "сейчас пишутся итоги" in capsys.readouterr().err and modelstore.is_downloaded(modelstore.SUMMARY_MODEL, cache)
    minutes.set_state(sd, "done", "")

    assert main(["--config", conf, "models", "remove", selected.id]) == 1          # выбранную модель распознавания — нельзя
    assert "выбрана для распознавания" in capsys.readouterr().err and modelstore.is_downloaded(selected, cache)
    assert main(["--config", conf, "models", "remove", "нет-такой"]) == 1
    capsys.readouterr()

    assert main(["--config", conf, "models", "remove", "summary_local"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"model": "summary_local", "removed": True, "freed_bytes": 1000 * len(modelstore.SUMMARY_MODEL.repos[0].files)}
    assert not modelstore.is_downloaded(modelstore.SUMMARY_MODEL, cache) and modelstore.is_downloaded(selected, cache)
    assert (sd / f"{NAME}.json").exists()                                           # записи и стенограммы не тронуты
