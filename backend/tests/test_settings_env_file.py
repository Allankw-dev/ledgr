"""The test suite must never read a developer's backend/.env.

That file holds real M-Pesa, SMTP, SMS and AI credentials. When the settings picked it up, tests that expect M-Pesa to
be unconfigured failed on a developer's machine (but passed in CI, which has no .env), and a test that forgot to mock a
provider could have reached a real one. conftest.py sets LEDGR_ENV_FILE="" before the app is imported, which switches
the file off; everywhere else the default is still .env.
"""

import os

from app.core import config


def test_the_suite_runs_with_the_env_file_switched_off():
    assert os.environ.get("LEDGR_ENV_FILE") == ""
    assert config.Settings.model_config.get("env_file") is None


def test_a_dotenv_in_the_working_directory_is_ignored(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("MPESA_SHORTCODE=174379\nGEMINI_API_KEY=real-key-from-a-dev-machine\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MPESA_SHORTCODE", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    s = config.Settings()  # type: ignore[call-arg]

    assert s.mpesa_shortcode is None
    assert s.gemini_api_key is None


def test_outside_the_suite_the_default_is_still_dotenv(monkeypatch):
    monkeypatch.delenv("LEDGR_ENV_FILE", raising=False)
    assert config.env_file_from_environment() == ".env"
    monkeypatch.setenv("LEDGR_ENV_FILE", "/etc/ledgr/api.env")
    assert config.env_file_from_environment() == "/etc/ledgr/api.env"
    monkeypatch.setenv("LEDGR_ENV_FILE", "")
    assert config.env_file_from_environment() is None
