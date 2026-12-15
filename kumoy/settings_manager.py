from dataclasses import dataclass
from typing import Dict

from qgis.core import Qgis, QgsApplication, QgsMessageLog
from qgis.PyQt.QtCore import QSettings

from . import constants
from .local_cache.settings import reset_local_cache_settings


@dataclass
class UserSettings:
    session_token: str = ""
    refresh_token: str = ""
    selected_organization_id: str = ""
    selected_project_id: str = ""
    use_custom_server: str = "false"
    custom_server_url: str = ""


SETTING_GROUP = "/Kumoy"

# Tokens live in the QGIS auth DB (encrypted with the master password), not in
# the plaintext QSettings ini.
_TOKEN_KEYS = ("session_token", "refresh_token")
_AUTH_SETTING_PREFIX = "kumoy_"
# Decrypted once and kept in memory: get_settings() runs on every menu open and
# on worker threads, where a master password prompt must not pop up.
_tokens: Dict[str, str] = {}


def _load_tokens(reload: bool = False) -> Dict[str, str]:
    auth = QgsApplication.authManager()
    # Reloading without the master password would prompt, possibly off the main thread
    if _tokens and not (reload and auth.masterPasswordIsSet()):
        return _tokens

    qsettings = QSettings()
    qsettings.beginGroup(SETTING_GROUP)
    loaded = {}
    for key in _TOKEN_KEYS:
        plaintext = qsettings.value(key, "")
        if plaintext:
            # Left by a plugin version that predates the auth DB. Kept in place
            # when it cannot be encrypted, so the next launch retries instead of
            # logging the user out.
            if auth.storeAuthSetting(_AUTH_SETTING_PREFIX + key, plaintext, True):
                qsettings.remove(key)
            loaded[key] = plaintext
        elif auth.existsAuthSetting(_AUTH_SETTING_PREFIX + key):
            # Checked first because decrypting asks for the master password,
            # which users who never logged in to Kumoy must not be asked for.
            loaded[key] = auth.authSetting(
                _AUTH_SETTING_PREFIX + key, "", True
            ) or _tokens.get(key, "")
        else:
            # A token that could not be encrypted only exists in memory
            loaded[key] = _tokens.get(key, "")
    qsettings.endGroup()
    # In place: a concurrent _store_token must not write to a discarded dict
    _tokens.update(loaded)
    return _tokens


def _store_token(key: str, value: str) -> None:
    tokens = _load_tokens()
    auth = QgsApplication.authManager()
    stored = bool(value) and auth.storeAuthSetting(
        _AUTH_SETTING_PREFIX + key, value, True
    )
    if not stored and auth.existsAuthSetting(_AUTH_SETTING_PREFIX + key):
        # Also after a failed store: a stale rotated token must not be replayed
        auth.removeAuthSetting(_AUTH_SETTING_PREFIX + key)
    if value and not stored:
        # No plaintext fallback: the login then lasts for this session only
        QgsMessageLog.logMessage(
            f"Could not save {key} to the QGIS authentication database; "
            "you will need to log in again after restarting QGIS",
            constants.LOG_CATEGORY,
            Qgis.Warning,
        )
    tokens[key] = value

    qsettings = QSettings()
    qsettings.beginGroup(SETTING_GROUP)
    qsettings.remove(key)
    qsettings.endGroup()


def get_settings(reload_tokens: bool = False):
    """reload_tokens re-reads the tokens another QGIS process may have rotated."""
    qsettings = QSettings()
    qsettings.beginGroup(SETTING_GROUP)

    try:
        tokens = _load_tokens(reload_tokens)
        loaded_settings = UserSettings(
            session_token=tokens["session_token"],
            refresh_token=tokens["refresh_token"],
            selected_organization_id=qsettings.value("selected_organization_id", ""),
            selected_project_id=qsettings.value("selected_project_id", ""),
            use_custom_server=qsettings.value("use_custom_server", "false"),
            custom_server_url=qsettings.value("custom_server_url", ""),
        )
    except Exception as e:
        QgsMessageLog.logMessage(
            f"Error loading settings, using default settings: {e}",
            constants.LOG_CATEGORY,
            Qgis.Warning,
        )
        # Clear potentially corrupted settings
        qsettings.remove(SETTING_GROUP)
        loaded_settings = UserSettings()

    finally:
        qsettings.endGroup()
    return loaded_settings


def store_setting(key, value):
    if key in _TOKEN_KEYS:
        _store_token(key, value or "")
        return

    qsettings = QSettings()
    qsettings.beginGroup(SETTING_GROUP)
    qsettings.setValue(key, value)
    qsettings.endGroup()


def reset_settings():
    qsettings = QSettings()
    qsettings.beginGroup(SETTING_GROUP)
    qsettings.remove("")
    qsettings.endGroup()
    for key in _TOKEN_KEYS:
        _store_token(key, "")

    reset_local_cache_settings()
