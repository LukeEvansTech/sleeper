"""The deployed environment variable names keep landing where the app reads them."""

import pytest
from sleeper import config

DEPLOYED = {
    "SLEEPER_PUBLIC_URL": "https://sleeper.example/",
    "SLEEPER_TZ": "Europe/Paris",
    "APPRISE_URLS": "pover://user@token",
    "SLEEPER_SMTP_HOST": "smtp.example",
    "SLEEPER_SMTP_PORT": "2525",
    "SLEEPER_MAIL_FROM": "noreply@example.com",
    "SLEEPER_SUMMARY_TO": "luke@example.com",
    "SLEEPER_LLM_URL": "http://llm.example/",
    "SLEEPER_LLM_KEY": "sk-test",
    "SLEEPER_LLM_MODEL": "gpt",
    "APP_VERSION": "1.2.3",
}


@pytest.fixture(name="env")
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    for k, v in DEPLOYED.items():
        monkeypatch.setenv(k, v)
    return monkeypatch


@pytest.mark.usefixtures("env")
def test_each_deployed_name_lands_on_its_field(tmp_path):
    c = config.load().common
    assert c.data_dir == tmp_path
    assert c.db_path == tmp_path / "sleeper.db"
    assert c.public_url == "https://sleeper.example"
    assert c.timezone == "Europe/Paris"
    assert c.apprise_urls == "pover://user@token"
    assert (c.smtp_host, c.smtp_port) == ("smtp.example", 2525)
    assert c.mail_from == "noreply@example.com"
    assert c.mail_to == "luke@example.com"  # fails if mail_to= is dropped from Common.load
    assert (c.llm_url, c.llm_key, c.llm_model) == ("http://llm.example", "sk-test", "gpt")
    assert c.version == "1.2.3"
    assert c.mail_on


def test_the_summary_mail_is_off_without_its_recipient(env):
    env.delenv("SLEEPER_SUMMARY_TO")
    env.setenv("SLEEPER_MAIL_TO", "other@example.com")  # Common's own name is not deployed
    assert not config.load().common.mail_on


@pytest.mark.usefixtures("env")
def test_secrets_stay_out_of_repr():
    text = repr(config.load())
    assert "sk-test" not in text
    assert "pover://" not in text
