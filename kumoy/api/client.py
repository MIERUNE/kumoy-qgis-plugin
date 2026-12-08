"""Synchronous HTTP client for the Kumoy API.

Calls block the calling thread. QgsBlockingNetworkRequest is designed to be
used from worker threads, so UI code runs these calls through
kumoy.tasks.run_task instead of calling them on the main thread.
"""

import json
import threading
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlencode

from qgis.core import Qgis, QgsBlockingNetworkRequest, QgsMessageLog
from qgis.PyQt.QtCore import QByteArray, QUrl
from qgis.PyQt.QtNetwork import QNetworkRequest

from ...pyqt_version import Q_NETWORK_REQUEST_ATTRIBUTE, Q_NETWORK_REQUEST_HEADER
from .. import session
from ..constants import LOG_CATEGORY, OAUTH_CLIENT_ID
from . import config
from .error import AppError, UnauthorizedError, error_from_response, format_api_error

_refresh_lock = threading.Lock()


def server_url() -> str:
    return config.get_api_config().SERVER_URL


def _decode(content: QByteArray) -> Any:
    if content is None or content.isEmpty():
        return None
    text = bytes(content.data()).decode("utf-8", errors="replace").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        # Proxies and load balancers answer HTML on errors
        return None


def request(
    method: str,
    path: str,
    data: Any = None,
    params: Optional[Dict[str, Any]] = None,
    auth: bool = True,
    headers: Optional[Dict[str, str]] = None,
    response_headers: Optional[Dict[str, str]] = None,
    form: Optional[Dict[str, str]] = None,
) -> Any:
    """Send a request to `{server}{path}` and return the decoded JSON body.

    `path` includes the `/api` prefix. `data` is sent as JSON, `form` as
    x-www-form-urlencoded (the OAuth endpoints). Raises an AppError subclass on
    any failure, chosen by HTTP status (see error.py). When `response_headers`
    is given it is filled with the reply headers (lower-case names).

    An expired access token is refreshed once and the request resent.
    """
    url = f"{server_url()}{path}"
    if params:
        url = f"{url}?{urlencode(params)}"
    token = session.get_token() if auth else None
    if auth and not token:
        error = UnauthorizedError("Unauthorized", "Not logged in")
        error.rejected_token = token or ""
        raise error

    blocking, err = _send(method, url, token, data, form, headers)
    if auth and _status(blocking) == 401 and _refresh(token):
        token = session.get_token()
        blocking, err = _send(method, url, token, data, form, headers)

    reply = blocking.reply()
    if response_headers is not None:
        # QgsNetworkReplyContent has no rawHeaderPairs() (QNetworkReply does)
        for name in reply.rawHeaderList():
            key = bytes(name).decode("latin-1").lower()
            response_headers[key] = bytes(reply.rawHeader(name)).decode("latin-1")
    status = _status(blocking)
    content = _decode(reply.content())

    if err == QgsBlockingNetworkRequest.NoError and status is not None and status < 400:
        return content
    error = error_from_response(status, content, blocking.errorMessage())
    if isinstance(error, UnauthorizedError):
        # Lets the 401 handler tell this login from one made since
        error.rejected_token = token or ""
    raise error


def _send(
    method: str,
    url: str,
    token: Optional[str],
    data: Any,
    form: Optional[Dict[str, str]],
    headers: Optional[Dict[str, str]],
) -> Tuple[QgsBlockingNetworkRequest, int]:
    req = QNetworkRequest(QUrl(url))
    for key, value in (headers or {}).items():
        req.setRawHeader(key.encode("utf-8"), value.encode("utf-8"))
    if token:
        req.setRawHeader(b"Authorization", f"Bearer {token}".encode("utf-8"))

    body = QByteArray()
    if form is not None:
        req.setHeader(
            Q_NETWORK_REQUEST_HEADER.ContentTypeHeader,
            "application/x-www-form-urlencoded",
        )
        body = QByteArray(urlencode(form).encode("utf-8"))
    elif data is not None:
        req.setHeader(Q_NETWORK_REQUEST_HEADER.ContentTypeHeader, "application/json")
        body = QByteArray(json.dumps(data, ensure_ascii=False).encode("utf-8"))

    blocking = QgsBlockingNetworkRequest()
    if method == "GET":
        err = blocking.get(req, forceRefresh=True)
    elif method == "POST":
        err = blocking.post(req, body)
    elif method == "PUT":
        err = blocking.put(req, body)
    elif method == "DELETE":
        err = blocking.deleteResource(req)
    else:
        raise ValueError(f"Unsupported method: {method}")
    return blocking, err


def _status(blocking: QgsBlockingNetworkRequest) -> Optional[int]:
    status = blocking.reply().attribute(
        Q_NETWORK_REQUEST_ATTRIBUTE.HttpStatusCodeAttribute
    )
    return int(status) if status is not None else None


def _refresh(failed_token: Optional[str]) -> bool:
    """Rotate the tokens after `failed_token` got a 401.

    Returns True when a newer access token is there to retry with. Network
    and server errors are raised: they are no reason to log out.
    """
    # Refresh tokens rotate and the server revokes the whole family when a
    # used one is replayed, so concurrent refreshes (parallel syncs, Browser,
    # Processing) are serialized and the loser reuses the winner's tokens
    with _refresh_lock:
        session.reload_tokens()  # another QGIS process may have rotated them
        current = session.get_token()
        if current != failed_token:
            return bool(current)  # refreshed (or logged out) meanwhile
        refresh_token = session.get_refresh_token()
        if not refresh_token:
            return False  # a session token from before OAuth: nothing to refresh
        try:
            tokens = request(
                "POST",
                "/api/auth/oauth2/token",
                form={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": OAUTH_CLIENT_ID,
                },
                auth=False,
                headers={"Origin": server_url()},
            )
        except AppError as e:
            if e.status is None or e.status >= 500:
                raise
            tokens = None
            reason = format_api_error(e)
        else:
            reason = "no tokens in the response"
        access = tokens.get("access_token") if isinstance(tokens, dict) else None
        rotated = tokens.get("refresh_token") if isinstance(tokens, dict) else None
        if access and rotated:
            session.rotate(access, rotated)
            return True
        # invalid_grant (expired, revoked or replayed): only a new login helps
        QgsMessageLog.logMessage(
            f"Token refresh failed: {reason}", LOG_CATEGORY, Qgis.Warning
        )
        session.drop_refresh_token()
        return False


def get(path: str, params: Optional[Dict[str, Any]] = None) -> Any:
    return request("GET", f"/api{path}", params=params)


def post(path: str, data: Any = None) -> Any:
    return request("POST", f"/api{path}", data=data if data is not None else {})


def put(path: str, data: Any) -> Any:
    return request("PUT", f"/api{path}", data=data)


def delete(path: str) -> Any:
    return request("DELETE", f"/api{path}")
