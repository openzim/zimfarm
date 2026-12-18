from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy.orm import Session as OrmSession

from zimfarm_backend.common import getnow
from zimfarm_backend.db.files import get_files_to_notify
from zimfarm_backend.db.models import File, Task


def test_get_files_to_notify_no_files(dbsession: OrmSession):
    results = get_files_to_notify(dbsession)
    assert results.nb_records == 0
    assert results.files == []


def test_get_files_to_notify_only_returns_eligible_files(
    dbsession: OrmSession, task: Task, create_file: Callable[..., File]
):
    create_file(task=task, name="eligible.zim")
    create_file(task=task, name="notified.zim", cms_notified=True)
    create_file(
        task=task,
        name="failed_permanently.zim",
        cms_notified=False,
        cms_notification_failed_permanently=True,
    )
    create_file(task=task, name="not_uploaded.zim", uploaded_timestamp=None)
    create_file(task=task, name="not_checked.zim", check_filename=None)

    results = get_files_to_notify(dbsession)

    assert results.nb_records == 1
    assert [file.filename for file in results.files] == ["eligible.zim"]


@pytest.mark.parametrize(
    "nb_files,limit,expected_nb_files",
    [
        (5, 20, 5),
        (5, 5, 5),
        (5, 2, 2),
        (5, 1, 1),
    ],
)
def test_get_files_to_notify_limit(
    dbsession: OrmSession,
    task: Task,
    create_file: Callable[..., File],
    nb_files: int,
    limit: int,
    expected_nb_files: int,
):
    for _ in range(nb_files):
        create_file(task=task)

    results = get_files_to_notify(dbsession, limit)

    assert results.nb_records == nb_files
    assert len(results.files) == expected_nb_files


@pytest.mark.parametrize(
    "check_age,created_age,retry_interval,expected_nb_records",
    [
        # no retry_interval: age does not matter
        pytest.param(
            timedelta(days=30), timedelta(days=30), None, 1, id="no-interval-old"
        ),
        pytest.param(
            timedelta(minutes=1), timedelta(minutes=1), None, 1, id="no-interval-new"
        ),
        # retry_interval is based on check_timestamp
        pytest.param(
            timedelta(minutes=10),
            timedelta(days=30),
            timedelta(hours=1),
            1,
            id="recent-check",
        ),
        pytest.param(
            timedelta(hours=2),
            timedelta(minutes=10),
            timedelta(hours=1),
            0,
            id="old-check",
        ),
        # retry_interval falls back to created_timestamp without check_timestamp
        pytest.param(
            None,
            timedelta(minutes=10),
            timedelta(hours=1),
            1,
            id="no-check-timestamp-recent-creation",
        ),
        pytest.param(
            None,
            timedelta(hours=2),
            timedelta(hours=1),
            0,
            id="no-check-timestamp-old-creation",
        ),
        # without any timestamp to compare against, file is skipped
        pytest.param(
            None,
            None,
            timedelta(hours=1),
            0,
            id="no-check-nor-created-timestamp",
        ),
        pytest.param(None, None, None, 1, id="no-timestamps-no-interval"),
    ],
)
def test_get_files_to_notify_retry_interval(
    dbsession: OrmSession,
    create_file: Callable[..., File],
    check_age: timedelta | None,
    created_age: timedelta | None,
    retry_interval: timedelta | None,
    expected_nb_records: int,
):
    now = getnow()
    create_file(
        check_timestamp=None if check_age is None else now - check_age,
        created_timestamp=None if created_age is None else now - created_age,
    )

    results = get_files_to_notify(
        dbsession,
        retry_interval=(
            None if retry_interval is None else retry_interval.total_seconds()
        ),
    )

    assert results.nb_records == expected_nb_records
    assert len(results.files) == expected_nb_records


@pytest.mark.parametrize(
    "info",
    [
        pytest.param({}, id="empty-info"),
        pytest.param({"counter": {}, "article_count": 10}, id="info-without-id"),
    ],
)
def test_get_files_to_notify_includes_files_missing_zim_info_until_failed_permanently(
    dbsession: OrmSession,
    task: Task,
    create_file: Callable[..., File],
    info: dict[str, Any],
):
    uploaded_timestamp = getnow() - timedelta(minutes=5)
    create_file(
        task=task,
        name="missing_info.zim",
        info=info,
        created_timestamp=None,
        uploaded_timestamp=uploaded_timestamp,
    )
    create_file(
        task=task,
        name="already_failed_permanently.zim",
        info=info,
        cms_notification_failed_permanently=True,
    )

    results = get_files_to_notify(dbsession)

    assert results.nb_records == 1
    assert len(results.files) == 1
    assert results.files[0].filename == "missing_info.zim"
    assert results.files[0].task_id == task.id
    assert results.files[0].created_timestamp == uploaded_timestamp
