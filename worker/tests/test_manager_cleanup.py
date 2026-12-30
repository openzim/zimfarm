from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import requests
from docker.errors import APIError, NotFound

from zimfarm_worker.common.constants import CANCEL_REQUESTED, CANCELED, CANCELING
from zimfarm_worker.common.requests import Response, query_api
from zimfarm_worker.manager import worker as manager_module
from zimfarm_worker.manager.worker import TaskIdent, WorkerManager

API_URI = "https://api.farm.openzim.org/v2"
TASK_ID = "11111111-1111-1111-1111-111111111111"
ORPHAN_TASK_ID = "22222222-2222-2222-2222-222222222222"


def _empty_labels() -> dict[str, str]:
    return {}


@dataclass
class FakeContainer:
    name: str
    status: str = "running"
    labels: dict[str, str] = field(default_factory=_empty_labels)


def _make_zimtask(
    task_id: str = TASK_ID,
    *,
    status: str = "running",
    webapi_uri: str | None = API_URI,
    include_task_id: bool = True,
) -> FakeContainer:
    labels: dict[str, str] = {"zimfarm": "", "zimtask": "yes"}
    if include_task_id:
        labels["task_id"] = task_id
    if webapi_uri is not None:
        labels["webapi_uri"] = webapi_uri
    return FakeContainer(name=f"zimtask_{task_id[:8]}", status=status, labels=labels)


def _make_child(
    kind: str,
    task_id: str,
    *,
    status: str = "running",
) -> FakeContainer:
    return FakeContainer(
        name=f"{kind}_{task_id[:8]}",
        status=status,
        labels={"zimfarm": "", "task_id": task_id},
    )


def _make_manager(tmp_path: Path) -> WorkerManager:
    manager = object.__new__(WorkerManager)
    manager.worker_name = "test-worker"
    manager.webapi_uris = [API_URI]
    manager.workdir = tmp_path
    manager.docker = MagicMock()
    manager.tasks = {}
    return manager


def _make_workdir(tmp_path: Path, task_id: str) -> Path:
    task_dir = tmp_path / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    (task_dir / "artifact.zim").write_bytes(b"data")
    return task_dir


def _install_docker_mocks(
    monkeypatch: pytest.MonkeyPatch,
    containers: list[FakeContainer],
) -> tuple[list[str], list[str], list[dict[str, Any]]]:
    """Patch manager docker helpers to operate on an in-memory container list."""
    stopped: list[str] = []
    removed: list[str] = []
    list_calls: list[dict[str, Any]] = []

    def fake_list_containers(_client: Any, **kwargs: Any) -> list[FakeContainer]:
        list_calls.append(kwargs)
        filters: dict[str, Any] = kwargs.get("filters") or {}
        labels: list[str] = filters.get("label", [])
        include_all = bool(kwargs.get("all", False))
        exited_filter: int | None = filters.get("exited")

        result: list[FakeContainer] = []
        for c in containers:
            if not include_all and c.status != "running":
                continue
            if exited_filter is not None and c.status != "exited":
                continue
            if all(
                (
                    item.split("=", 1)[0] in c.labels
                    and c.labels[item.split("=", 1)[0]] == item.split("=", 1)[1]
                )
                if "=" in item
                else item in c.labels
                for item in labels
            ):
                result.append(c)
        return result

    def fake_stop_container(_client: Any, container: str, **_kwargs: Any) -> None:
        stopped.append(container)

    def fake_remove_container(_client: Any, **kwargs: Any) -> None:
        removed.append(str(kwargs["container"]))

    monkeypatch.setattr(manager_module, "list_containers", fake_list_containers)
    monkeypatch.setattr(manager_module, "stop_container", fake_stop_container)
    monkeypatch.setattr(manager_module, "remove_container", fake_remove_container)
    return stopped, removed, list_calls


@pytest.mark.parametrize(
    "api_response",
    [
        Response(status_code=HTTPStatus.SERVICE_UNAVAILABLE, success=False, json={}),
        Response(status_code=-1, success=False, json={}),  # Timeout / ConnectionError
    ],
    ids=["http-503", "network-error"],
)
def test_transient_api_failures_across_back_to_back_syncs_preserve_live_task(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    api_response: Response,
) -> None:
    """Two consecutive sync+cleanup cycles during API outage must spare live tasks."""
    manager = _make_manager(tmp_path)
    workdir = _make_workdir(tmp_path, TASK_ID)
    containers = [_make_zimtask(TASK_ID), _make_child("zimscraper", TASK_ID)]
    stopped, removed, _ = _install_docker_mocks(monkeypatch, containers)

    def _return_api_response(**_kwargs: Any) -> Response:
        return api_response

    monkeypatch.setattr(manager, "query_api", _return_api_response)

    # Cycle 1 (e.g., __init__ sync + cleanup) and Cycle 2 (first run() loop)
    for _ in range(2):
        manager.sync_tasks_and_containers()
        manager.cleanup_leftovers()

    assert stopped == []
    assert removed == []
    assert workdir.exists()


def test_sync_recovers_after_transient_503(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A task protected during a 503 outage is tracked again once API returns 200."""
    manager = _make_manager(tmp_path)
    workdir = _make_workdir(tmp_path, TASK_ID)
    ident = TaskIdent(API_URI, TASK_ID)
    containers = [_make_zimtask(TASK_ID), _make_child("zimscraper", TASK_ID)]
    stopped, removed, _ = _install_docker_mocks(monkeypatch, containers)

    responses = iter(
        [
            Response(
                status_code=HTTPStatus.SERVICE_UNAVAILABLE,
                success=False,
                json={},
            ),
            Response(
                status_code=HTTPStatus.OK,
                success=True,
                json={"id": TASK_ID, "status": "scraper_started", "events": []},
            ),
        ]
    )

    def _next_response(**_kwargs: Any) -> Response:
        return next(responses)

    monkeypatch.setattr(manager, "query_api", _next_response)

    manager.sync_tasks_and_containers()
    manager.cleanup_leftovers()
    assert ident not in manager.tasks
    assert workdir.exists()

    manager.sync_tasks_and_containers()
    manager.cleanup_leftovers()
    assert ident in manager.tasks
    assert manager.tasks[ident]["status"] == "scraper_started"
    assert stopped == []
    assert removed == []
    assert workdir.exists()


def test_start_task_with_post_201_then_get_503_preserves_running_task(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If POST=201 starts a container but GET=503 fails, cleanup must not delete it."""
    manager = _make_manager(tmp_path)
    workdir = _make_workdir(tmp_path, TASK_ID)
    containers: list[FakeContainer] = []
    stopped, removed, _ = _install_docker_mocks(monkeypatch, containers)

    def fake_query_api(*, method: str, **_kwargs: Any) -> Response:
        if method == "POST":
            return Response(
                status_code=HTTPStatus.CREATED,
                success=True,
                json={"id": TASK_ID},
            )
        return Response(
            status_code=HTTPStatus.SERVICE_UNAVAILABLE,
            success=False,
            json={},
        )

    def fake_start_task_worker(_req: dict[str, Any], _uri: str) -> None:
        containers.extend([_make_zimtask(TASK_ID), _make_child("zimscraper", TASK_ID)])

    monkeypatch.setattr(manager, "query_api", fake_query_api)
    monkeypatch.setattr(manager, "start_task_worker", fake_start_task_worker)

    manager.start_task({"id": TASK_ID}, API_URI)
    manager.sync_tasks_and_containers()
    manager.cleanup_leftovers()

    assert stopped == []
    assert removed == []
    assert workdir.exists()


def test_check_cancellation_html_200_does_not_cancel_or_wipe_task(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An HTTP 200 HTML response must fail JSON decoding and leave task data intact."""
    manager = _make_manager(tmp_path)
    ident = TaskIdent(API_URI, TASK_ID)
    original_data: dict[str, Any] = {
        "id": TASK_ID,
        "status": "scraper_started",
        "events": [],
    }
    manager.tasks[ident] = original_data.copy()

    bad_resp = requests.Response()
    bad_resp.status_code = HTTPStatus.OK
    bad_resp.url = f"{API_URI}/tasks/{TASK_ID}"
    bad_resp.encoding = "utf-8"
    bad_resp.headers["Content-Type"] = "text/html"
    bad_resp._content = b"<html><body>Proxy error</body></html>"

    def _return_bad_resp(*_args: Any, **_kwargs: Any) -> requests.Response:
        return bad_resp

    def _call_raw_query_api(
        *, path: str, method: str, webapi_uri: str, **_kwargs: Any
    ) -> Response:
        return query_api(url=f"{webapi_uri}{path}", method=method)

    monkeypatch.setattr(requests, "get", _return_bad_resp)
    # Bypass JWT signing while still exercising common.requests.query_api end-to-end
    monkeypatch.setattr(manager, "query_api", _call_raw_query_api)

    stop_worker = MagicMock()
    monkeypatch.setattr(manager, "stop_task_worker", stop_worker)

    manager.check_cancellation()

    stop_worker.assert_not_called()
    assert manager.tasks[ident] == original_data


@pytest.mark.parametrize(
    "task_payload",
    [
        {"id": TASK_ID, "events": []},
        {"id": TASK_ID, "status": None, "events": []},
        {"id": TASK_ID, "status": "", "events": []},
        {},
        {"id": TASK_ID, "events": [{"code": CANCEL_REQUESTED}]},
        {"id": TASK_ID, "status": None, "events": [{"code": CANCELED}]},
        {"id": TASK_ID, "status": "", "events": [{"code": CANCEL_REQUESTED}]},
    ],
)
def test_check_cancellation_missing_status_does_not_default_to_canceled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    task_payload: dict[str, Any],
) -> None:
    """Missing/empty status must never default to CANCELED and kill a running task."""
    manager = _make_manager(tmp_path)
    ident = TaskIdent(API_URI, TASK_ID)
    manager.tasks[ident] = {"id": TASK_ID, "status": "scraper_started", "events": []}

    def _return_task_payload(**_kwargs: Any) -> Response:
        return Response(status_code=HTTPStatus.OK, success=True, json=task_payload)

    monkeypatch.setattr(manager, "query_api", _return_task_payload)
    cancel_mock = MagicMock()
    monkeypatch.setattr(manager, "cancel_task", cancel_mock)

    manager.check_cancellation()

    cancel_mock.assert_not_called()
    assert ident in manager.tasks


@pytest.mark.parametrize(
    "task_payload",
    [
        {"id": TASK_ID, "status": CANCEL_REQUESTED, "events": []},
        {
            "id": TASK_ID,
            "status": "scraper_started",
            "events": [{"code": CANCEL_REQUESTED}],
        },
    ],
    ids=["status-cancel-requested", "event-cancel-requested"],
)
def test_cancel_requested_stays_tracked_and_protected_from_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    task_payload: dict[str, Any],
) -> None:
    """CANCEL_REQUESTED stops the worker with remove=False and protects cleanup."""
    manager = _make_manager(tmp_path)
    ident = TaskIdent(API_URI, TASK_ID)
    workdir = _make_workdir(tmp_path, TASK_ID)
    manager.tasks[ident] = {"id": TASK_ID, "status": "scraper_started", "events": []}

    containers = [
        _make_zimtask(TASK_ID, status="exited"),
        _make_child("zimscraper", TASK_ID, status="exited"),
    ]
    stopped, removed, _ = _install_docker_mocks(monkeypatch, containers)
    stop_worker = MagicMock()
    monkeypatch.setattr(manager, "stop_task_worker", stop_worker)

    def _return_task_payload(**_kwargs: Any) -> Response:
        return Response(status_code=HTTPStatus.OK, success=True, json=task_payload)

    monkeypatch.setattr(manager, "query_api", _return_task_payload)

    manager.check_cancellation()

    stop_worker.assert_called_once_with(ident, timeout=60)
    assert ident in manager.tasks
    assert manager.tasks[ident]["status"] == CANCELING

    # Even though zimtask is already exited, known_task_ids keeps it protected
    manager.cleanup_leftovers()
    assert stopped == []
    assert removed == []
    assert workdir.exists()


@pytest.mark.parametrize(
    "api_response",
    [
        Response(
            status_code=HTTPStatus.OK,
            success=True,
            json={"id": TASK_ID, "status": CANCELED, "events": []},
        ),
        Response(
            status_code=HTTPStatus.NOT_FOUND,
            success=False,
            json={
                "success": False,
                "message": f"Task with id {TASK_ID} does not exist",
            },
        ),
    ],
    ids=["canceled", "confirmed-404"],
)
def test_canceled_and_404_tasks_removed_and_cleaned_up_after_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    api_response: Response,
) -> None:
    """Confirmed CANCELED or 404 tasks stop once and are cleaned up once exited."""
    manager = _make_manager(tmp_path)
    ident = TaskIdent(API_URI, TASK_ID)
    workdir = _make_workdir(tmp_path, TASK_ID)
    manager.tasks[ident] = {"id": TASK_ID, "status": "scraper_started", "events": []}

    zimtask = _make_zimtask(TASK_ID, status="exited")
    scraper = _make_child("zimscraper", TASK_ID, status="exited")
    stopped, removed, _ = _install_docker_mocks(monkeypatch, [zimtask, scraper])

    stop_worker = MagicMock()
    monkeypatch.setattr(manager, "stop_task_worker", stop_worker)

    def _return_api_response(**_kwargs: Any) -> Response:
        return api_response

    monkeypatch.setattr(manager, "query_api", _return_api_response)

    manager.check_cancellation()

    # Must be stopped exactly once (no double cancel on 404)
    stop_worker.assert_called_once_with(ident, timeout=60)
    assert ident not in manager.tasks

    manager.cleanup_leftovers()

    assert set(stopped) == {zimtask.name, scraper.name}
    assert set(removed) == {zimtask.name, scraper.name}
    assert not workdir.exists()


@pytest.mark.parametrize(
    ("status", "should_protect"),
    [
        ("running", True),
        ("paused", True),
        ("restarting", True),
        ("created", False),
        ("exited", False),
        ("dead", False),
        ("removing", False),
    ],
)
def test_cleanup_leftovers_live_zimtask_status_matrix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    *,
    should_protect: bool,
) -> None:
    """Only running, paused, and restarting zimtask containers protect task state."""
    manager = _make_manager(tmp_path)
    workdir = _make_workdir(tmp_path, TASK_ID)
    zimtask = _make_zimtask(TASK_ID, status=status)
    scraper = _make_child("zimscraper", TASK_ID, status="exited")
    stopped, removed, _ = _install_docker_mocks(monkeypatch, [zimtask, scraper])

    manager.cleanup_leftovers()

    if should_protect:
        assert stopped == []
        assert removed == []
        assert workdir.exists()
    else:
        assert set(stopped) == {zimtask.name, scraper.name}
        assert set(removed) == {zimtask.name, scraper.name}
        assert not workdir.exists()


def test_cleanup_leftovers_removes_orphan_containers_and_workdirs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Orphan child containers and workdirs without a live zimtask are cleaned up."""
    manager = _make_manager(tmp_path)
    orphan_dir = _make_workdir(tmp_path, ORPHAN_TASK_ID)
    stale_dir = _make_workdir(tmp_path, "33333333-3333-3333-3333-333333333333")
    live_dir = _make_workdir(tmp_path, TASK_ID)

    orphan_containers = [
        _make_child("zimscraper", ORPHAN_TASK_ID, status="exited"),
        _make_child("dnscache", ORPHAN_TASK_ID, status="running"),
        _make_child("uploader", ORPHAN_TASK_ID, status="exited"),
    ]
    live_containers = [
        _make_zimtask(TASK_ID, status="running"),
        _make_child("zimscraper", TASK_ID, status="running"),
    ]
    manager_container = FakeContainer(
        name="zimfarm-manager",
        status="running",
        labels={"zimfarm": ""},
    )
    stopped, removed, list_calls = _install_docker_mocks(
        monkeypatch, [*orphan_containers, *live_containers, manager_container]
    )

    manager.cleanup_leftovers()

    assert list_calls[0]["ignore_removed"] is True
    assert set(stopped) == {c.name for c in orphan_containers}
    assert set(removed) == {c.name for c in orphan_containers}
    assert "zimfarm-manager" not in stopped
    assert "zimfarm-manager" not in removed
    assert not orphan_dir.exists()
    assert not stale_dir.exists()
    assert live_dir.exists()


@pytest.mark.parametrize(
    "docker_exc",
    [
        NotFound("container vanished"),
        APIError("docker daemon error"),
    ],
)
def test_cleanup_leftovers_aborts_before_workdir_cleanup_on_list_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    docker_exc: Exception,
) -> None:
    """If listing containers fails, cleanup_leftovers must NOT delete any workdir."""
    manager = _make_manager(tmp_path)
    workdir = _make_workdir(tmp_path, TASK_ID)

    def _raise(*_args: Any, **_kwargs: Any) -> Any:
        raise docker_exc

    monkeypatch.setattr(manager_module, "list_containers", _raise)

    manager.cleanup_leftovers()

    assert workdir.exists()


def test_sync_tasks_and_containers_passes_ignore_removed_and_skips_missing_labels(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """sync_tasks_and_containers uses container.labels directly with ignore_removed."""
    manager = _make_manager(tmp_path)
    valid = _make_zimtask(TASK_ID)
    missing_task_id = _make_zimtask(include_task_id=False)
    missing_uri = _make_zimtask(ORPHAN_TASK_ID, webapi_uri=None)
    _, _, list_calls = _install_docker_mocks(
        monkeypatch, [valid, missing_task_id, missing_uri]
    )

    queried_paths: list[str] = []

    def fake_query_api(*, path: str, **_kwargs: Any) -> Response:
        queried_paths.append(path)
        return Response(
            status_code=HTTPStatus.OK,
            success=True,
            json={"id": TASK_ID, "status": "scraper_started", "events": []},
        )

    monkeypatch.setattr(manager, "query_api", fake_query_api)

    manager.sync_tasks_and_containers()

    assert len(list_calls) == 2
    assert all(call["ignore_removed"] is True for call in list_calls)
    assert queried_paths == [f"/tasks/{TASK_ID}"]
    assert list(manager.tasks.keys()) == [TaskIdent(API_URI, TASK_ID)]


def test_cleanup_leftovers_handles_not_found_during_stop_and_remove(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Containers vanishing right after listing must not abort remaining cleanup."""
    manager = _make_manager(tmp_path)
    vanished = _make_child("zimscraper", ORPHAN_TASK_ID, status="exited")
    remaining = _make_child("dnscache", ORPHAN_TASK_ID, status="exited")
    orphan_dir = _make_workdir(tmp_path, ORPHAN_TASK_ID)

    removed: list[str] = []

    def fake_list_containers(_client: Any, **_kwargs: Any) -> list[FakeContainer]:
        return [vanished, remaining]

    def fake_stop_container(_client: Any, name: str, **_kwargs: Any) -> None:
        if name == vanished.name:
            raise NotFound("gone")

    def fake_remove_container(_client: Any, **kwargs: Any) -> None:
        name = str(kwargs["container"])
        if name == vanished.name:
            raise NotFound("gone")
        removed.append(name)

    monkeypatch.setattr(manager_module, "list_containers", fake_list_containers)
    monkeypatch.setattr(manager_module, "stop_container", fake_stop_container)
    monkeypatch.setattr(manager_module, "remove_container", fake_remove_container)

    manager.cleanup_leftovers()

    assert removed == [remaining.name]
    assert not orphan_dir.exists()


def test_update_task_data_empty_200_does_not_overwrite_cached_task(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An empty-body HTTP 200 for GET /tasks/{id} must not wipe cached task state."""
    manager = _make_manager(tmp_path)
    ident = TaskIdent(API_URI, TASK_ID)
    original: dict[str, Any] = {
        "id": TASK_ID,
        "status": "scraper_started",
        "events": [],
    }
    manager.tasks[ident] = original.copy()

    def _return_empty_ok(**_kwargs: Any) -> Response:
        return Response(status_code=HTTPStatus.OK, success=True, json={})

    monkeypatch.setattr(manager, "query_api", _return_empty_ok)

    assert manager.update_task_data(ident) is False
    assert manager.tasks[ident] == original


def test_cleanup_leftovers_continues_after_remove_api_error_and_rmtree_oserror(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Non-NotFound APIError and rmtree OSError are logged without aborting cleanup."""
    manager = _make_manager(tmp_path)
    failing_container = _make_child("zimscraper", ORPHAN_TASK_ID, status="exited")
    other_container = _make_child("dnscache", ORPHAN_TASK_ID, status="exited")
    locked_dir = _make_workdir(tmp_path, ORPHAN_TASK_ID)
    removable_dir = _make_workdir(tmp_path, "33333333-3333-3333-3333-333333333333")

    removed: list[str] = []
    real_rmtree = manager_module.shutil.rmtree

    def fake_list_containers(_client: Any, **_kwargs: Any) -> list[FakeContainer]:
        return [failing_container, other_container]

    def fake_stop_container(_client: Any, _name: str, **_kwargs: Any) -> None:
        return None

    def fake_remove_container(_client: Any, **kwargs: Any) -> None:
        name = str(kwargs["container"])
        if name == failing_container.name:
            raise APIError("docker daemon busy")
        removed.append(name)

    def fake_rmtree(path: Path) -> None:
        if path == locked_dir:
            raise OSError("permission denied")
        real_rmtree(path)

    monkeypatch.setattr(manager_module, "list_containers", fake_list_containers)
    monkeypatch.setattr(manager_module, "stop_container", fake_stop_container)
    monkeypatch.setattr(manager_module, "remove_container", fake_remove_container)
    monkeypatch.setattr(manager_module.shutil, "rmtree", fake_rmtree)

    with caplog.at_level("WARNING"):
        manager.cleanup_leftovers()

    assert removed == [other_container.name]
    assert locked_dir.exists()
    assert not removable_dir.exists()
    assert f"Failed to remove container {failing_container.name}" in caplog.text
    assert f"Failed to remove workdir folder {locked_dir}" in caplog.text


@pytest.mark.parametrize(
    ("body", "content_type"),
    [
        ("<html><body>404 Not Found</body></html>", "text/html"),
        ("404 page not found", "text/plain"),
        ("", "application/json"),
        ('["not found"]', "application/json"),
        ('"not found"', "application/json"),
        ("null", "application/json"),
        ('{"detail":"Not Found"}', "application/json"),
        ('{"message":"no Route matched"}', "application/json"),
        ('{"success":true,"message":"not found"}', "application/json"),
        ('{"success":false,"message":"   "}', "application/json"),
        ('{"success":false,"message":404}', "application/json"),
    ],
    ids=[
        "html-404",
        "plain-text-404",
        "empty-404",
        "json-list-404",
        "json-string-404",
        "json-null-404",
        "fastapi-route-mismatch-404",
        "gateway-no-route-404",
        "success-true-404",
        "blank-message-404",
        "non-string-message-404",
    ],
)
def test_unconfirmed_404_does_not_cancel_live_task(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    body: str,
    content_type: str,
) -> None:
    """Proxy/gateway/route-mismatch 404s must NOT cancel live tasks."""
    manager = _make_manager(tmp_path)
    ident = TaskIdent(API_URI, TASK_ID)
    original: dict[str, Any] = {
        "id": TASK_ID,
        "status": "scraper_started",
        "events": [],
    }
    manager.tasks[ident] = original.copy()

    resp = requests.Response()
    resp.status_code = HTTPStatus.NOT_FOUND
    resp.url = f"{API_URI}/tasks/{TASK_ID}"
    resp.encoding = "utf-8"
    resp.headers["Content-Type"] = content_type
    resp._content = body.encode("utf-8")

    def _return_resp(*_args: Any, **_kwargs: Any) -> requests.Response:
        return resp

    def _call_raw_query_api(
        *, path: str, method: str, webapi_uri: str, **_kwargs: Any
    ) -> Response:
        return query_api(url=f"{webapi_uri}{path}", method=method)

    stop_worker = MagicMock()
    monkeypatch.setattr(requests, "get", _return_resp)
    monkeypatch.setattr(manager, "query_api", _call_raw_query_api)
    monkeypatch.setattr(manager, "stop_task_worker", stop_worker)

    with caplog.at_level("WARNING"):
        manager.check_cancellation()

    stop_worker.assert_not_called()
    assert manager.tasks[ident] == original
    assert "unexpected non-API 404" in caplog.text


def test_real_zimfarm_404_response_cancels_task_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A real Zimfarm API 404 JSON envelope still cancels and removes the task."""
    manager = _make_manager(tmp_path)
    ident = TaskIdent(API_URI, TASK_ID)
    manager.tasks[ident] = {"id": TASK_ID, "status": "scraper_started", "events": []}

    resp = requests.Response()
    resp.status_code = HTTPStatus.NOT_FOUND
    resp.url = f"{API_URI}/tasks/{TASK_ID}"
    resp.encoding = "utf-8"
    resp.headers["Content-Type"] = "application/json"
    resp._content = (
        f'{{"success":false,"message":"Task with id {TASK_ID} does not exist"}}'
    ).encode()

    def _return_resp(*_args: Any, **_kwargs: Any) -> requests.Response:
        return resp

    def _call_raw_query_api(
        *, path: str, method: str, webapi_uri: str, **_kwargs: Any
    ) -> Response:
        return query_api(url=f"{webapi_uri}{path}", method=method)

    stop_worker = MagicMock()
    monkeypatch.setattr(requests, "get", _return_resp)
    monkeypatch.setattr(manager, "query_api", _call_raw_query_api)
    monkeypatch.setattr(manager, "stop_task_worker", stop_worker)

    manager.check_cancellation()

    stop_worker.assert_called_once_with(ident, timeout=60)
    assert ident not in manager.tasks


def test_running_zimtask_missing_webapi_uri_skipped_in_sync_and_protected_in_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Running zimtask missing webapi_uri is skipped by sync but spared by cleanup."""
    manager = _make_manager(tmp_path)
    workdir = _make_workdir(tmp_path, TASK_ID)
    zimtask = _make_zimtask(TASK_ID, status="running", webapi_uri=None)
    scraper = _make_child("zimscraper", TASK_ID, status="running")
    stopped, removed, _ = _install_docker_mocks(monkeypatch, [zimtask, scraper])

    query_mock = MagicMock()
    monkeypatch.setattr(manager, "query_api", query_mock)

    manager.sync_tasks_and_containers()
    manager.cleanup_leftovers()

    query_mock.assert_not_called()
    assert manager.tasks == {}
    assert stopped == []
    assert removed == []
    assert workdir.exists()


@pytest.mark.parametrize("status", [CANCELING, CANCELED])
def test_check_cancellation_skips_already_canceling_or_canceled_task(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
) -> None:
    """Tasks already in CANCELING/CANCELED are skipped without re-fetching."""
    manager = _make_manager(tmp_path)
    ident = TaskIdent(API_URI, TASK_ID)
    manager.tasks[ident] = {"id": TASK_ID, "status": status, "events": []}

    update_mock = MagicMock()
    cancel_mock = MagicMock()
    monkeypatch.setattr(manager, "update_task_data", update_mock)
    monkeypatch.setattr(manager, "cancel_task", cancel_mock)

    manager.check_cancellation()

    update_mock.assert_not_called()
    cancel_mock.assert_not_called()


def test_cleanup_leftovers_handles_nonexistent_workdir_and_regular_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nonexistent workdir and regular files inside workdir must not crash cleanup."""
    _install_docker_mocks(monkeypatch, [])

    # Nonexistent workdir
    missing_dir = tmp_path / "does-not-exist"
    manager_missing = _make_manager(missing_dir)
    manager_missing.cleanup_leftovers()
    assert not missing_dir.exists()

    # Regular file inside existing workdir alongside an orphan dir
    stray_file = tmp_path / "keep-me.txt"
    stray_file.write_text("metadata", encoding="utf-8")
    orphan_dir = _make_workdir(tmp_path, ORPHAN_TASK_ID)
    manager = _make_manager(tmp_path)
    manager.cleanup_leftovers()

    assert stray_file.exists()
    assert not orphan_dir.exists()
