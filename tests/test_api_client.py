"""kumoy.api.client against a real local HTTP server.

The other tests mock the API layer, so these are the ones that exercise the
real QgsBlockingNetworkRequest / QgsNetworkReplyContent calls.
"""

import http.server
import json
import threading
import time
from urllib.parse import parse_qs

import pytest

seen = {}


class _Handler(http.server.BaseHTTPRequestHandler):
    def _reply(self, status, body):
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        seen["authorization"] = self.headers.get("Authorization")
        if self.path == "/api/me":
            # Only the refreshed token is valid
            ok = self.headers.get("Authorization") == "Bearer new"
            self._reply(200 if ok else 401, {"me": ok})
        elif self.path.startswith("/api/ok"):
            self._reply(200, {"path": self.path})
        elif self.path == "/api/forbidden":
            self._reply(403, {"message": "Forbidden", "error": "role"})
        else:
            self._reply(401, {"message": "Unauthorized", "error": "expired"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length) or b"{}"
        if self.path == "/api/auth/oauth2/token":
            seen.setdefault("refresh_forms", []).append(
                {k: v[0] for k, v in parse_qs(body.decode()).items()}
            )
            time.sleep(0.2)  # concurrent 401s all arrive meanwhile
            status, reply = seen.get(
                "refresh_reply",
                (200, {"access_token": "new", "refresh_token": "new-rt"}),
            )
            self._reply(status, reply)
            return
        self._reply(200, json.loads(body))

    def log_message(self, *args):
        pass


@pytest.fixture
def client(qgis_app, monkeypatch):
    from plugin_dir.kumoy import session
    from plugin_dir.kumoy.api import client

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    host, port = httpd.server_address
    monkeypatch.setattr(client, "server_url", lambda: f"http://{host}:{port}")
    monkeypatch.setattr(session, "_token", "tok")
    monkeypatch.setattr(session, "_refresh_token", "rt")
    seen.clear()
    yield client
    httpd.shutdown()


def test_get_json_auth_and_params(client):
    assert client.get("/ok", params={"q": "a b"}) == {"path": "/api/ok?q=a+b"}
    assert seen["authorization"] == "Bearer tok"


def test_post_sends_json(client):
    assert client.post("/echo", {"name": "日本"}) == {"name": "日本"}


def test_response_headers_are_returned(client):
    headers = {}
    client.request("GET", "/api/ok", response_headers=headers)
    assert headers["content-type"] == "application/json"
    assert "date" in headers  # used as the server clock by the vector sync


def test_status_maps_to_typed_errors(client, monkeypatch):
    from plugin_dir.kumoy import session
    from plugin_dir.kumoy.api.error import ForbiddenError, UnauthorizedError

    monkeypatch.setattr(session, "_refresh_token", None)  # no refresh (TestRefresh)

    with pytest.raises(ForbiddenError) as e:
        client.get("/forbidden")
    assert e.value.error == "role"
    with pytest.raises(UnauthorizedError) as e:
        client.get("/other")
    # The 401 handler compares it with the current login
    assert e.value.rejected_token == "tok"


def test_network_error(client, monkeypatch):
    from plugin_dir.kumoy.api.error import NetworkError

    # Nothing listens on port 1
    monkeypatch.setattr(client, "server_url", lambda: "http://127.0.0.1:1")
    with pytest.raises(NetworkError):
        client.get("/ok")


class TestRefresh:
    """A 401 rotates the OAuth tokens once and resends the request."""

    def test_refreshes_and_retries(self, client):
        from plugin_dir.kumoy import session

        assert client.get("/me") == {"me": True}
        assert seen["refresh_forms"] == [
            {
                "grant_type": "refresh_token",
                "refresh_token": "rt",
                "client_id": "kumoy-qgis",
            }
        ]
        assert (session.get_token(), session.get_refresh_token()) == ("new", "new-rt")

    def test_rejected_refresh_raises_the_401_and_drops_the_refresh_token(self, client):
        from plugin_dir.kumoy import session
        from plugin_dir.kumoy.api.error import UnauthorizedError

        seen["refresh_reply"] = (400, {"error": "invalid_grant"})
        with pytest.raises(UnauthorizedError) as e:
            client.get("/me")
        assert e.value.rejected_token == "tok"
        assert session.get_refresh_token() is None

    def test_server_error_is_no_logout(self, client):
        from plugin_dir.kumoy import session
        from plugin_dir.kumoy.api.error import AppError, UnauthorizedError

        seen["refresh_reply"] = (502, {})
        with pytest.raises(AppError) as e:
            client.get("/me")
        assert not isinstance(e.value, UnauthorizedError)
        assert session.get_refresh_token() == "rt"

    def test_pre_oauth_token_is_not_refreshed(self, client, monkeypatch):
        from plugin_dir.kumoy import session
        from plugin_dir.kumoy.api.error import UnauthorizedError

        monkeypatch.setattr(session, "_refresh_token", None)
        with pytest.raises(UnauthorizedError):
            client.get("/me")
        assert "refresh_forms" not in seen

    def test_concurrent_401s_refresh_once(self, client):
        # Replaying a rotated refresh token would make the server revoke all
        results = []
        threads = [
            threading.Thread(target=lambda: results.append(client.get("/me")))
            for _ in range(3)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        assert results == [{"me": True}] * 3
        assert len(seen["refresh_forms"]) == 1
