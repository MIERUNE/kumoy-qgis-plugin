"""Tokens are kept encrypted in the QGIS auth DB instead of plaintext QSettings"""

import pytest
from qgis.core import QgsApplication
from qgis.PyQt.QtCore import QSettings


@pytest.fixture
def settings_manager(qgis_plugin_path):
    from plugin_dir.kumoy import settings_manager

    yield settings_manager
    settings_manager.store_setting("session_token", "")
    settings_manager.store_setting("refresh_token", "")


def test_tokens_are_encrypted_and_not_in_qsettings(settings_manager):
    settings_manager.store_setting("session_token", "at")
    settings_manager.store_setting("refresh_token", "rt")

    assert QSettings().value("/Kumoy/session_token", "") == ""
    assert QSettings().value("/Kumoy/refresh_token", "") == ""
    auth = QgsApplication.authManager()
    assert auth.authSetting("kumoy_session_token", "", False) not in ("", "at")
    assert auth.authSetting("kumoy_refresh_token", "", True) == "rt"

    # A restart only has the auth DB to read from
    settings_manager._tokens.clear()
    assert settings_manager.get_settings().session_token == "at"
    assert settings_manager.get_settings().refresh_token == "rt"

    settings_manager.store_setting("session_token", "")
    assert not auth.existsAuthSetting("kumoy_session_token")
    settings_manager._tokens.clear()
    assert settings_manager.get_settings().session_token == ""


def test_plaintext_tokens_of_older_plugin_are_migrated(settings_manager):
    QSettings().setValue("/Kumoy/session_token", "legacy_at")
    settings_manager._tokens.clear()

    assert settings_manager.get_settings().session_token == "legacy_at"
    assert settings_manager.get_settings().refresh_token == ""
    assert QSettings().value("/Kumoy/session_token", "") == ""
    auth = QgsApplication.authManager()
    assert auth.authSetting("kumoy_session_token", "", True) == "legacy_at"


def test_reload_sees_tokens_rotated_by_another_process(settings_manager):
    settings_manager.store_setting("session_token", "at")
    QgsApplication.authManager().storeAuthSetting("kumoy_session_token", "other", True)

    assert settings_manager.get_settings().session_token == "at"
    assert settings_manager.get_settings(reload_tokens=True).session_token == "other"


def test_token_stays_in_memory_when_it_cannot_be_encrypted(
    settings_manager, monkeypatch
):
    auth = QgsApplication.authManager()
    monkeypatch.setattr(
        type(auth), "storeAuthSetting", lambda self, key, value, encrypt: False
    )
    settings_manager.store_setting("session_token", "at")

    assert settings_manager.get_settings(reload_tokens=True).session_token == "at"
    assert QSettings().value("/Kumoy/session_token", "") == ""
    assert not auth.existsAuthSetting("kumoy_session_token")
