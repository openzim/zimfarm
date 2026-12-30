from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest
import requests
from cryptography.hazmat.primitives.asymmetric import rsa

from zimfarm_worker.common.requests import Response, query_api
from zimfarm_worker.common.worker import BaseWorker


def _make_http_response(
    *,
    status_code: int,
    body: str | bytes = "",
    content_type: str = "application/json",
    url: str = "https://api.example.org/v2/tasks/task-1",
) -> requests.Response:
    """Build a real requests.Response so Response.__bool__ matches production."""
    resp = requests.Response()
    resp.status_code = status_code
    resp.url = url
    resp.encoding = "utf-8"
    resp.headers["Content-Type"] = content_type
    raw = body.encode("utf-8") if isinstance(body, str) else body
    resp._content = raw
    return resp


def _return_value(value: Any) -> Any:
    def _fn(*_args: Any, **_kwargs: Any) -> Any:
        return value

    return _fn


def test_query_api_valid_json_200(monkeypatch: pytest.MonkeyPatch) -> None:
    """Valid 200 JSON responses return success=True with parsed payload."""
    mock_resp = _make_http_response(
        status_code=HTTPStatus.OK,
        body='{"id": "task-1", "status": "scraper_started"}',
    )
    monkeypatch.setattr(requests, "get", _return_value(mock_resp))

    result = query_api("https://api.example.org/v2/tasks/task-1")

    assert result == Response(
        status_code=HTTPStatus.OK,
        success=True,
        json={"id": "task-1", "status": "scraper_started"},
    )


@pytest.mark.parametrize(
    "body",
    [
        "<html><body>502 Proxy Error</body></html>",
        "{not valid json",
    ],
)
def test_query_api_malformed_json_200_returns_failure(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    body: str,
) -> None:
    """HTTP 200 with HTML or malformed JSON must return success=False and log body."""
    mock_resp = _make_http_response(
        status_code=HTTPStatus.OK,
        body=body,
        content_type="text/html",
    )
    monkeypatch.setattr(requests, "get", _return_value(mock_resp))

    with caplog.at_level("ERROR"):
        result = query_api("https://api.example.org/v2/tasks/task-1")

    assert result == Response(
        status_code=HTTPStatus.OK,
        success=False,
        json={},
    )
    assert "invalid JSON response" in caplog.text
    assert body in caplog.text


@pytest.mark.parametrize(
    "status_code",
    [
        HTTPStatus.UNAUTHORIZED,
        HTTPStatus.NOT_FOUND,
        HTTPStatus.BAD_GATEWAY,
        HTTPStatus.SERVICE_UNAVAILABLE,
    ],
)
def test_query_api_malformed_json_4xx_5xx_preserves_status_and_logs_body(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    status_code: HTTPStatus,
) -> None:
    """Non-JSON 4xx/5xx must preserve status_code (not -1) despite falsy Response.

    requests.Response.__bool__ returns resp.ok (False for 4xx/5xx), so checking
    `if resp` instead of `if resp is not None` drops 401/404/502/503 to -1 and
    breaks BaseWorker.query_api()'s 401 re-auth retry.
    """
    body = f"<html><body>HTTP {status_code.value} error page</body></html>"
    mock_resp = _make_http_response(
        status_code=status_code,
        body=body,
        content_type="text/html",
    )
    assert not bool(mock_resp)
    monkeypatch.setattr(requests, "get", _return_value(mock_resp))

    with caplog.at_level("ERROR"):
        result = query_api("https://api.example.org/v2/tasks/task-1")

    assert result == Response(
        status_code=status_code,
        success=False,
        json={},
    )
    assert "invalid JSON response" in caplog.text
    assert body in caplog.text


def test_query_api_valid_json_503_preserves_error_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HTTP 503 with valid JSON preserves status_code, body, and success=False."""
    mock_resp = _make_http_response(
        status_code=HTTPStatus.SERVICE_UNAVAILABLE,
        body='{"detail": "temporarily unavailable"}',
    )
    monkeypatch.setattr(requests, "get", _return_value(mock_resp))

    result = query_api("https://api.example.org/v2/tasks/task-1")

    assert result == Response(
        status_code=HTTPStatus.SERVICE_UNAVAILABLE,
        success=False,
        json={"detail": "temporarily unavailable"},
    )


@pytest.mark.parametrize(
    "body",
    ['["x"]', '"err"', "123", "null"],
)
def test_query_api_non_dict_json_200_returns_failure(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    body: str,
) -> None:
    """Valid JSON whose top-level value is not an object must return success=False."""
    mock_resp = _make_http_response(
        status_code=HTTPStatus.OK,
        body=body,
    )
    monkeypatch.setattr(requests, "get", _return_value(mock_resp))

    with caplog.at_level("WARNING"):
        result = query_api("https://api.example.org/v2/tasks/task-1")

    assert result == Response(
        status_code=HTTPStatus.OK,
        success=False,
        json={},
    )
    assert "expected JSON object" in caplog.text


@pytest.mark.parametrize(
    "body_text",
    ["", "   ", '{"message": "Scheduler is disabled"}'],
)
def test_query_api_204_no_content_skips_json_decoding(
    monkeypatch: pytest.MonkeyPatch,
    body_text: str,
) -> None:
    """204 No Content succeeds without attempting to parse a JSON body."""
    mock_resp = _make_http_response(
        status_code=HTTPStatus.NO_CONTENT,
        body=body_text,
    )

    def _fail_json() -> Any:
        raise AssertionError("resp.json() must not be called for 204")

    monkeypatch.setattr(mock_resp, "json", _fail_json)
    monkeypatch.setattr(requests, "patch", _return_value(mock_resp))

    result = query_api("https://api.example.org/v2/tasks/task-1", method="PATCH")

    assert result == Response(
        status_code=HTTPStatus.NO_CONTENT,
        success=True,
        json={},
    )


@pytest.mark.parametrize(
    ("status_code", "body_text"),
    [
        (HTTPStatus.OK, ""),
        (HTTPStatus.OK, "   \n\t "),
        (HTTPStatus.CREATED, ""),
        (HTTPStatus.ACCEPTED, ""),
    ],
)
def test_query_api_empty_2xx_body_returns_empty_dict_success(
    monkeypatch: pytest.MonkeyPatch,
    status_code: HTTPStatus,
    body_text: str,
) -> None:
    """Empty/whitespace 2xx bodies return success=True with json={}."""
    mock_resp = _make_http_response(
        status_code=status_code,
        body=body_text,
    )

    def _fail_json() -> Any:
        raise AssertionError("resp.json() must not be called on empty body")

    monkeypatch.setattr(mock_resp, "json", _fail_json)
    monkeypatch.setattr(requests, "get", _return_value(mock_resp))

    result = query_api("https://api.example.org/v2/auth/test")

    assert result == Response(
        status_code=status_code,
        success=True,
        json={},
    )


@pytest.mark.parametrize(
    "exc",
    [
        requests.Timeout("read timed out"),
        requests.ConnectionError("connection reset"),
        requests.exceptions.MissingSchema("Invalid URL 'bad'"),
    ],
)
def test_query_api_request_exceptions_return_failure_without_json_log(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    exc: Exception,
) -> None:
    """Request errors (including ValueError subclasses) are not logged as bad JSON."""

    def _raise(*_args: Any, **_kwargs: Any) -> Any:
        raise exc

    monkeypatch.setattr(requests, "get", _raise)

    with caplog.at_level("ERROR"):
        result = query_api("https://api.example.org/v2/tasks/task-1")

    assert result == Response(
        status_code=-1,
        success=False,
        json={},
    )
    assert "unexpected error while making request" in caplog.text
    assert "invalid JSON response" not in caplog.text


def test_query_api_body_read_error_preserves_status_code(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Errors while reading resp.text preserve status_code and return success=False."""

    class _BrokenTextResponse(requests.Response):
        @property
        def text(self) -> str:
            raise requests.exceptions.ChunkedEncodingError("stream interrupted")

    mock_resp = _BrokenTextResponse()
    mock_resp.status_code = HTTPStatus.OK
    monkeypatch.setattr(requests, "get", _return_value(mock_resp))

    with caplog.at_level("ERROR"):
        result = query_api("https://api.example.org/v2/tasks/task-1")

    assert result == Response(
        status_code=HTTPStatus.OK,
        success=False,
        json={},
    )
    assert "unexpected error while reading response" in caplog.text


def test_base_worker_query_api_retries_after_non_json_401_html(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Non-JSON 401 HTML preserves status_code=401 so BaseWorker retries auth."""
    worker = BaseWorker(
        worker_name="test-worker",
        webapi_uris=["https://api.example.org/v2"],
        workdir=tmp_path,
    )
    worker.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    responses = [
        _make_http_response(
            status_code=HTTPStatus.UNAUTHORIZED,
            body="<html><body>401 Unauthorized</body></html>",
            content_type="text/html",
        ),
        _make_http_response(
            status_code=HTTPStatus.OK,
            body='{"status": "ok"}',
        ),
    ]
    calls = 0

    def _fake_get(*_args: Any, **_kwargs: Any) -> requests.Response:
        nonlocal calls
        resp = responses[calls]
        calls += 1
        return resp

    monkeypatch.setattr(requests, "get", _fake_get)

    result = worker.query_api(method="GET", path="/tasks/task-1")

    assert calls == 2
    assert result == Response(
        status_code=HTTPStatus.OK,
        success=True,
        json={"status": "ok"},
    )
