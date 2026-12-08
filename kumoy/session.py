"""The login tokens.

The OAuth access token (one hour, scoped to what QGIS needs) and its refresh
token, which api.client uses to get a new pair on a 401. Tokens stored by
earlier versions are better-auth session tokens without a refresh token; they
work until they expire. Both are stored encrypted in the QGIS authentication
database instead of QSettings, whose file sits in the profile folder that people back up, sync and share.
Encryption needs the QGIS master password; QGIS asks for it (or reads it from
the OS keychain) the first time. When encrypted storage is unavailable the
token is kept in memory only, so the user logs in again after a restart:
falling back to plain text would defeat the point.

Worker threads read the token through get_token(), which only touches the
in-memory copy; anything that may prompt runs on the main thread.
"""

from typing import Callable, List, Optional, Tuple

from qgis.core import Qgis, QgsApplication, QgsMessageLog
from qgis.PyQt.QtCore import QSettings

from .constants import LOG_CATEGORY

AUTH_SETTING_KEY = "kumoy/session_token"
REFRESH_SETTING_KEY = "kumoy/refresh_token"
# Where versions up to 2.x stored the token in plain text
LEGACY_QSETTINGS_KEY = "Kumoy/session_token"

_token: Optional[str] = None
_refresh_token: Optional[str] = None
_loaded = False
# Called on the main thread after the login state changes (load, login, logout)
_listeners: List[Callable[[], None]] = []


def add_listener(fn: Callable[[], None]) -> None:
    _listeners.append(fn)


def remove_listener(fn: Callable[[], None]) -> None:
    if fn in _listeners:
        _listeners.remove(fn)


def _notify() -> None:
    for fn in list(_listeners):
        fn()


def _auth_manager():
    am = QgsApplication.authManager()
    if am is None or am.isDisabled():
        return None
    return am


def _unlock(am) -> bool:
    # Prompts on first use unless the OS keychain holds the master password
    return am.masterPasswordIsSet() or am.setMasterPassword(True)


def _persist(token: Optional[str], refresh_token: Optional[str], prompt=True) -> bool:
    """Store both tokens. Without `prompt` nothing asks for the master password
    (worker threads): unless it is unlocked already, False is returned."""
    am = _auth_manager()
    if am is None:
        return False
    # Clearing needs no master password
    unlocked = bool(token or refresh_token) and (
        am.masterPasswordIsSet() or (prompt and _unlock(am))
    )
    stored = True
    for key, value in ((AUTH_SETTING_KEY, token), (REFRESH_SETTING_KEY, refresh_token)):
        if value and unlocked and am.storeAuthSetting(key, value, True):
            continue
        # Also after a failed store: a rotated refresh token must not be
        # replayed after a restart (the server would revoke the new one)
        if am.existsAuthSetting(key):
            am.removeAuthSetting(key)
        stored = stored and not value
    return stored


def load() -> None:
    """Load the stored token. Main thread only: it may ask for the master password."""
    global _token, _loaded
    if _loaded:
        return
    _loaded = True

    settings = QSettings()
    legacy = settings.value(LEGACY_QSETTINGS_KEY, "")
    if legacy:
        # Remove the plain-text copy even if encrypting fails
        settings.remove(LEGACY_QSETTINGS_KEY)
        set_token(str(legacy))
        return
    _load_from_auth_db()
    _notify()


def _load_from_auth_db() -> None:
    global _token, _refresh_token

    am = _auth_manager()
    if am is None or not am.existsAuthSetting(AUTH_SETTING_KEY):
        return
    if not _unlock(am):
        QgsMessageLog.logMessage(
            "The QGIS master password was not entered; log in to Kumoy again.",
            LOG_CATEGORY,
            Qgis.Warning,
        )
        return
    _token, _refresh_token = _read(am)


def _read(am) -> Tuple[Optional[str], Optional[str]]:
    token, refresh_token = (
        am.authSetting(key, None, True)
        for key in (AUTH_SETTING_KEY, REFRESH_SETTING_KEY)
    )
    return (
        str(token) if token else None,
        str(refresh_token) if refresh_token else None,
    )


def has_stored_token() -> bool:
    """Whether a login exists, without decrypting (never prompts)."""
    if _token:
        return True
    am = _auth_manager()
    return bool(am and am.existsAuthSetting(AUTH_SETTING_KEY))


def get_token() -> Optional[str]:
    return _token


def get_refresh_token() -> Optional[str]:
    return _refresh_token


def reload_tokens() -> None:
    """Re-read the tokens another QGIS process may have rotated. Any thread:
    skipped when that would ask for the master password."""
    global _token, _refresh_token
    am = _auth_manager()
    if am is None or not am.masterPasswordIsSet() or not _loaded:
        return
    if am.existsAuthSetting(AUTH_SETTING_KEY):
        _token, _refresh_token = _read(am)


def rotate(token: str, refresh_token: str) -> None:
    """Keep the refreshed tokens. Any thread; the login state is unchanged, so
    listeners are not called. Kept in memory only if storing would prompt."""
    global _token, _refresh_token
    _token, _refresh_token = token, refresh_token
    if not _persist(token, refresh_token, prompt=False):
        QgsMessageLog.logMessage(
            "Could not store the refreshed Kumoy tokens; log in again after "
            "restarting QGIS.",
            LOG_CATEGORY,
            Qgis.Warning,
        )


def drop_refresh_token() -> None:
    """The server rejected it: only a new login helps. Any thread."""
    global _refresh_token
    _refresh_token = None
    am = _auth_manager()
    if am is not None and am.existsAuthSetting(REFRESH_SETTING_KEY):
        am.removeAuthSetting(REFRESH_SETTING_KEY)


def is_logged_in() -> bool:
    return bool(_token)


def set_token(token: str, refresh_token: Optional[str] = None) -> bool:
    """Store the login. Returns False when it is kept in memory only."""
    global _token, _refresh_token, _loaded
    _token = token
    _refresh_token = refresh_token
    _loaded = True
    persisted = _persist(token, refresh_token)
    if not persisted:
        QgsMessageLog.logMessage(
            "Could not store the Kumoy session in the QGIS authentication "
            "database; it is kept until QGIS closes.",
            LOG_CATEGORY,
            Qgis.Warning,
        )
    _notify()
    return persisted


def clear() -> None:
    global _token, _refresh_token
    _token = None
    _refresh_token = None
    _persist(None, None)
    _notify()
