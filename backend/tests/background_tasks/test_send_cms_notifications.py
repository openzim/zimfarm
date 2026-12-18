from collections.abc import Callable
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
import requests
from sqlalchemy.orm import Session as OrmSession

from zimfarm_backend.background_tasks import (
    send_cms_notifications as send_cms_notifications_module,
)
from zimfarm_backend.background_tasks.send_cms_notifications import (
    CMSClientTokenProvider,
    advertise_book_to_cms,
    notify_cms_for_checked_files,
)
from zimfarm_backend.common import getnow
from zimfarm_backend.common.schemas.models import FileCreateUpdateSchema
from zimfarm_backend.db.models import File, Task
from zimfarm_backend.db.tasks import create_or_update_task_file, get_task_by_id


def test_send_cms_notifications_disabled(
    dbsession: OrmSession,
    create_task: Callable[..., Task],
    monkeypatch: pytest.MonkeyPatch,
):
    """Test that send_cms_notifications task respects INFORM_CMS flag"""
    # Disable CMS notifications
    monkeypatch.setattr(send_cms_notifications_module, "INFORM_CMS", False)

    task = create_task()
    # Create a file that meets all criteria but INFORM_CMS is disabled
    create_or_update_task_file(
        dbsession,
        FileCreateUpdateSchema(
            task_id=task.id,
            name="test.zim",
            status="checked",
            check_result=1,
            check_filename="check_report.json",
            check_timestamp=getnow(),
            created_timestamp=getnow(),
            cms_notified=None,
        ),
    )
    dbsession.flush()

    with patch(
        "zimfarm_backend.background_tasks.send_cms_notifications.advertise_book_to_cms"
    ) as mock_advertise:
        notify_cms_for_checked_files(dbsession)
        mock_advertise.assert_not_called()


def test_send_cms_notifications_skip_already_notified(
    dbsession: OrmSession,
    create_task: Callable[..., Task],
    monkeypatch: pytest.MonkeyPatch,
):
    """Test that files already successfully notified are skipped"""
    monkeypatch.setattr(send_cms_notifications_module, "INFORM_CMS", True)
    task = create_task()

    # Create a file that was successfully notified
    create_or_update_task_file(
        dbsession,
        FileCreateUpdateSchema(
            task_id=task.id,
            name="already_notified.zim",
            status="checked",
            cms_notified=True,  # Already successfully notified
            check_result=1,
            check_filename="check_report.json",
            check_timestamp=getnow(),
            created_timestamp=getnow(),
            cms_on=getnow(),
        ),
    )
    dbsession.flush()

    with patch(
        "zimfarm_backend.background_tasks.send_cms_notifications.advertise_book_to_cms"
    ) as mock_advertise:
        notify_cms_for_checked_files(dbsession)
        mock_advertise.assert_not_called()


def test_send_cms_notifications_retry_failed(
    dbsession: OrmSession,
    create_task: Callable[..., Task],
    monkeypatch: pytest.MonkeyPatch,
):
    """Test that files with failed notifications are retried"""
    monkeypatch.setattr(send_cms_notifications_module, "INFORM_CMS", True)
    task = create_task()

    # Create a file that failed notification and meets all other criteria
    create_or_update_task_file(
        dbsession,
        FileCreateUpdateSchema(
            task_id=task.id,
            name="failed_notification.zim",
            status="checked",
            cms_notified=False,  # Failed notification
            cms_on=getnow(),
            check_result=1,
            check_filename="check_report.json",
            check_timestamp=getnow(),
            created_timestamp=getnow(),
            uploaded_timestamp=getnow(),
            info={"id": "book-id"},
        ),
    )
    dbsession.flush()

    with patch(
        "zimfarm_backend.background_tasks.send_cms_notifications.advertise_book_to_cms"
    ) as mock_advertise:
        notify_cms_for_checked_files(dbsession)
        mock_advertise.assert_called_once()


def test_send_cms_notifications_retry_never_notified(
    dbsession: OrmSession,
    create_task: Callable[..., Task],
    monkeypatch: pytest.MonkeyPatch,
):
    """Test that files never notified are attempted if they meet all criteria"""
    monkeypatch.setattr(send_cms_notifications_module, "INFORM_CMS", True)
    task = create_task()

    # Create a file that was never notified and meets all other criteria
    create_or_update_task_file(
        dbsession,
        FileCreateUpdateSchema(
            task_id=task.id,
            name="never_notified.zim",
            status="checked",
            cms_notified=None,  # Never attempted
            check_result=1,
            check_filename="check_report.json",
            check_timestamp=getnow(),
            created_timestamp=getnow(),
            uploaded_timestamp=getnow(),
            info={"id": "book-id"},
        ),
    )
    dbsession.flush()

    with patch(
        "zimfarm_backend.background_tasks.send_cms_notifications.advertise_book_to_cms"
    ) as mock_advertise:
        notify_cms_for_checked_files(dbsession)
        mock_advertise.assert_called_once()


def test_send_cms_notifications_with_check_result_only(
    dbsession: OrmSession,
    create_task: Callable[..., Task],
    monkeypatch: pytest.MonkeyPatch,
):
    """Test that files with only check_result (no check_filename) are not notified"""
    monkeypatch.setattr(send_cms_notifications_module, "INFORM_CMS", True)
    monkeypatch.setattr(
        send_cms_notifications_module, "CMS_MAXIMUM_RETRY_INTERVAL", 24 * 60 * 60
    )
    task = create_task()

    # Create a file with check_result but no check_filename
    create_or_update_task_file(
        dbsession,
        FileCreateUpdateSchema(
            task_id=task.id,
            name="only_result.zim",
            status="checked",
            cms_notified=None,
            check_result=1,  # Has check_result
            check_filename=None,  # No check_filename
            check_timestamp=getnow() - timedelta(hours=1),  # Recent
            created_timestamp=getnow() - timedelta(hours=1),
        ),
    )
    dbsession.flush()

    with patch(
        "zimfarm_backend.background_tasks.send_cms_notifications.advertise_book_to_cms"
    ) as mock_advertise:
        notify_cms_for_checked_files(dbsession)
        mock_advertise.assert_not_called()


def test_send_cms_notifications_with_check_filename_only(
    dbsession: OrmSession,
    create_task: Callable[..., Task],
    monkeypatch: pytest.MonkeyPatch,
):
    """Test that files with only check_filename (no check_result) are not notified"""
    monkeypatch.setattr(send_cms_notifications_module, "INFORM_CMS", True)
    monkeypatch.setattr(
        send_cms_notifications_module, "CMS_MAXIMUM_RETRY_INTERVAL", 24 * 60 * 60
    )
    task = create_task()

    # Create a file with check_filename but no check_result
    create_or_update_task_file(
        dbsession,
        FileCreateUpdateSchema(
            task_id=task.id,
            name="only_filename.zim",
            status="checked",
            cms_notified=None,
            check_result=None,  # No check_result
            check_timestamp=None,  # No check_timestamp
            check_filename="check_report.json",  # Has check_filename
            created_timestamp=getnow() - timedelta(hours=1),
        ),
    )
    dbsession.flush()

    with patch(
        "zimfarm_backend.background_tasks.send_cms_notifications.advertise_book_to_cms"
    ) as mock_advertise:
        notify_cms_for_checked_files(dbsession)
        mock_advertise.assert_not_called()


def test_send_cms_notifications_with_both_check_fields(
    dbsession: OrmSession,
    create_task: Callable[..., Task],
    monkeypatch: pytest.MonkeyPatch,
):
    """Test that files with both check_result and check_filename are notified"""
    monkeypatch.setattr(send_cms_notifications_module, "INFORM_CMS", True)
    monkeypatch.setattr(
        send_cms_notifications_module, "CMS_MAXIMUM_RETRY_INTERVAL", 24 * 60 * 60
    )
    task = create_task()

    # Create a file with both check fields and recent timestamp
    create_or_update_task_file(
        dbsession,
        FileCreateUpdateSchema(
            task_id=task.id,
            name="has_both_fields.zim",
            status="checked",
            cms_notified=None,
            check_result=1,
            check_filename="check_report.json",
            check_timestamp=getnow() - timedelta(hours=1),
            created_timestamp=getnow() - timedelta(hours=1),
            uploaded_timestamp=getnow() - timedelta(hours=1),
            info={"id": "book-id"},
        ),
    )
    dbsession.flush()

    with patch(
        "zimfarm_backend.background_tasks.send_cms_notifications.advertise_book_to_cms"
    ) as mock_advertise:
        notify_cms_for_checked_files(dbsession)
        mock_advertise.assert_called_once()


def test_send_cms_notifications_skip_without_check_fields(
    dbsession: OrmSession,
    create_task: Callable[..., Task],
    monkeypatch: pytest.MonkeyPatch,
):
    """Test that files without any check fields are skipped even if recent"""
    monkeypatch.setattr(send_cms_notifications_module, "INFORM_CMS", True)
    monkeypatch.setattr(
        send_cms_notifications_module, "CMS_MAXIMUM_RETRY_INTERVAL", 24 * 60 * 60
    )
    task = create_task()

    # Create a file without check fields but recent
    create_or_update_task_file(
        dbsession,
        FileCreateUpdateSchema(
            task_id=task.id,
            name="no_check_fields.zim",
            status="uploaded",
            cms_notified=None,
            check_result=None,  # No check_result
            check_filename=None,  # No check_filename
            check_timestamp=getnow() - timedelta(hours=1),  # Recent but no check fields
            created_timestamp=getnow() - timedelta(hours=1),
        ),
    )
    dbsession.flush()

    with patch(
        "zimfarm_backend.background_tasks.send_cms_notifications.advertise_book_to_cms"
    ) as mock_advertise:
        notify_cms_for_checked_files(dbsession)
        # Should NOT be notified - missing check fields
        mock_advertise.assert_not_called()


def test_send_cms_notifications_skip_old_timestamp(
    dbsession: OrmSession,
    create_task: Callable[..., Task],
    monkeypatch: pytest.MonkeyPatch,
):
    """Test that files older than wait interval are skipped even with check fields"""
    monkeypatch.setattr(send_cms_notifications_module, "INFORM_CMS", True)
    monkeypatch.setattr(
        send_cms_notifications_module, "CMS_MAXIMUM_RETRY_INTERVAL", 24 * 60 * 60
    )
    task = create_task()

    old_timestamp = getnow() - timedelta(days=30)
    # Create a file with check fields but too old
    create_or_update_task_file(
        dbsession,
        FileCreateUpdateSchema(
            task_id=task.id,
            name="old_file.zim",
            status="checked",
            cms_notified=None,
            check_result=1,  # Has check field
            check_filename="report.json",  # Has check field
            check_timestamp=old_timestamp,  # Too old
            created_timestamp=old_timestamp,
        ),
    )
    dbsession.flush()

    with patch(
        "zimfarm_backend.background_tasks.send_cms_notifications.advertise_book_to_cms"
    ) as mock_advertise:
        notify_cms_for_checked_files(dbsession)
        # Should NOT be notified - too old
        mock_advertise.assert_not_called()


def test_send_cms_notifications_coalesce_uses_created_timestamp(
    dbsession: OrmSession,
    create_task: Callable[..., Task],
    monkeypatch: pytest.MonkeyPatch,
):
    """Test that created_timestamp is used when check_timestamp is NULL"""
    monkeypatch.setattr(send_cms_notifications_module, "INFORM_CMS", True)
    monkeypatch.setattr(
        send_cms_notifications_module, "CMS_MAXIMUM_RETRY_INTERVAL", 24 * 60 * 60
    )
    task = create_task()

    recent_created = getnow() - timedelta(hours=1)
    # File with no check_timestamp but recent created_timestamp
    create_or_update_task_file(
        dbsession,
        FileCreateUpdateSchema(
            task_id=task.id,
            name="recent_created.zim",
            status="uploaded",
            cms_notified=None,
            check_result=1,  # Has check field
            check_filename="zimcheck.json",
            check_timestamp=None,  # NULL
            created_timestamp=recent_created,  # Should use this
            uploaded_timestamp=recent_created,
            info={"id": "book-id"},
        ),
    )
    dbsession.flush()

    with patch(
        "zimfarm_backend.background_tasks.send_cms_notifications.advertise_book_to_cms"
    ) as mock_advertise:
        notify_cms_for_checked_files(dbsession)
        # Should be notified - recent created_timestamp + has check field
        mock_advertise.assert_called_once()


def test_send_cms_notifications_skip_permanently_failed(
    dbsession: OrmSession,
    create_file: Callable[..., File],
    monkeypatch: pytest.MonkeyPatch,
):
    """Test that files marked as permanently failed are skipped"""
    monkeypatch.setattr(send_cms_notifications_module, "INFORM_CMS", True)
    create_file(
        name="permanently_failed.zim",
        cms_notified=False,
        cms_notification_failed_permanently=True,
        cms_on=getnow(),
        info={},
    )

    with patch(
        "zimfarm_backend.background_tasks.send_cms_notifications.advertise_book_to_cms"
    ) as mock_advertise:
        notify_cms_for_checked_files(dbsession)
        mock_advertise.assert_not_called()


def test_send_cms_notifications_missing_zim_info_logged_once(
    dbsession: OrmSession,
    create_file: Callable[..., File],
    monkeypatch: pytest.MonkeyPatch,
):
    """Test that missing ZIM info is logged only once and marked permanently failed"""
    monkeypatch.setattr(send_cms_notifications_module, "INFORM_CMS", True)
    file = create_file(name="missing_info.zim", info={})

    with (
        patch("requests.post") as mock_post,
        patch.object(send_cms_notifications_module, "logger") as mock_logger,
    ):
        # First run logs the error once and marks the file as permanently failed
        notify_cms_for_checked_files(dbsession)
        # Second run should not pick up the file or log the error again
        notify_cms_for_checked_files(dbsession)

        mock_post.assert_not_called()
        mock_logger.error.assert_called_once()
        message = mock_logger.error.call_args[0][0]
        assert "missing_info.zim" in message
        assert str(file.task_id) in message
        assert "created_file" in message

    dbsession.refresh(file)
    assert file.cms_on is not None
    assert file.cms_notified is False
    assert file.cms_notification_failed_permanently is True


def test_send_cms_notifications_retries_temporary_failure(
    dbsession: OrmSession,
    create_file: Callable[..., File],
    monkeypatch: pytest.MonkeyPatch,
):
    """Test that temporary CMS communication failures are retried and can succeed"""
    monkeypatch.setattr(send_cms_notifications_module, "INFORM_CMS", True)
    file = create_file(name="retry_me.zim", info={"id": "book-id"})

    mock_success_response = MagicMock()
    mock_success_response.status_code = 201

    with (
        patch.object(
            send_cms_notifications_module.cms_client_token_provider,
            "get_access_token",
            return_value="token",
        ),
        patch(
            "requests.post",
            side_effect=[
                requests.ConnectionError("CMS temporarily unreachable"),
                mock_success_response,
            ],
        ) as mock_post,
    ):
        # First run fails with a temporary network glitch
        notify_cms_for_checked_files(dbsession)
        dbsession.refresh(file)
        assert file.cms_on is not None
        assert file.cms_notified is False
        assert file.cms_notification_failed_permanently is False

        # Second run retries and succeeds
        notify_cms_for_checked_files(dbsession)
        dbsession.refresh(file)
        assert file.cms_notified is True
        assert file.cms_notification_failed_permanently is False
        assert mock_post.call_count == 2


def test_advertise_book_to_cms_missing_zim_info(
    dbsession: OrmSession,
    create_file: Callable[..., File],
):
    """Test that missing ZIM info records permanent failure without sending request"""
    file = create_file(name="missing_info.zim", info={})
    task = get_task_by_id(dbsession, file.task_id, accessible_team_ids=None)

    with (
        patch.object(
            send_cms_notifications_module.cms_client_token_provider,
            "get_access_token",
            return_value="token",
        ),
        patch("requests.post") as mock_post,
        patch.object(send_cms_notifications_module, "logger") as mock_logger,
    ):
        advertise_book_to_cms(dbsession, task, "missing_info.zim")
        mock_post.assert_not_called()
        mock_logger.error.assert_called_once()
        message = mock_logger.error.call_args[0][0]
        assert "missing_info.zim" in message
        assert str(file.task_id) in message
        assert "created_file" in message

    dbsession.refresh(file)
    assert file.cms_on is not None
    assert file.cms_notified is False
    assert file.cms_notification_failed_permanently is True


def test_advertise_book_to_cms_sends_digests(
    dbsession: OrmSession,
    create_file: Callable[..., File],
):
    """Test that worker-provided ZIM digests are sent to CMS"""
    digests = {"md5": "a" * 32, "sha1": "b" * 40, "sha256": "c" * 64}
    file = create_file(
        name="digest.zim", info={"id": "book-id", **digests}
    )
    task = get_task_by_id(dbsession, file.task_id, accessible_team_ids=None)

    with (
        patch.object(
            send_cms_notifications_module.cms_client_token_provider,
            "get_access_token",
            return_value="token",
        ),
        patch("requests.post") as mock_post,
    ):
        mock_post.return_value.status_code = 201
        advertise_book_to_cms(dbsession, task, "digest.zim")

    mock_post.assert_called_once()
    payload = mock_post.call_args.kwargs["json"]
    assert {algorithm: payload[algorithm] for algorithm in digests} == digests


def test_advertise_book_to_cms_skip_already_permanently_failed(
    dbsession: OrmSession,
    create_file: Callable[..., File],
):
    """Test that permanently failed files are skipped when called directly"""
    cms_on = getnow() - timedelta(minutes=5)
    file = create_file(
        name="missing_info.zim",
        info={},
        cms_on=cms_on,
        cms_notified=False,
        cms_notification_failed_permanently=True,
    )
    task = get_task_by_id(dbsession, file.task_id, accessible_team_ids=None)

    with (
        patch("requests.post") as mock_post,
        patch.object(send_cms_notifications_module, "logger") as mock_logger,
    ):
        advertise_book_to_cms(dbsession, task, "missing_info.zim")
        mock_post.assert_not_called()
        mock_logger.error.assert_not_called()
        mock_logger.warning.assert_called_once()

    dbsession.refresh(file)
    assert file.cms_on == cms_on
    assert file.cms_notified is False
    assert file.cms_notification_failed_permanently is True


def test_advertise_book_to_cms_request_exception(
    dbsession: OrmSession,
    create_file: Callable[..., File],
):
    """Test that network errors are recorded as retryable, not permanent failures"""
    file = create_file(name="book.zim", info={"id": "book-id"})
    task = get_task_by_id(dbsession, file.task_id, accessible_team_ids=None)

    with (
        patch.object(
            send_cms_notifications_module.cms_client_token_provider,
            "get_access_token",
            return_value="token",
        ),
        patch(
            "requests.post", side_effect=requests.Timeout("CMS timed out")
        ) as mock_post,
        patch.object(send_cms_notifications_module, "logger") as mock_logger,
    ):
        advertise_book_to_cms(dbsession, task, "book.zim")
        mock_post.assert_called_once()
        mock_logger.exception.assert_called_once()

    dbsession.refresh(file)
    assert file.cms_on is not None
    assert file.cms_notified is False
    assert file.cms_notification_failed_permanently is False


def test_advertise_book_to_cms_success(
    dbsession: OrmSession,
    create_file: Callable[..., File],
):
    """Test that successful CMS notifications are recorded"""
    file = create_file(name="book.zim", info={"id": "book-id"})
    task = get_task_by_id(dbsession, file.task_id, accessible_team_ids=None)

    mock_response = MagicMock()
    mock_response.status_code = 201

    with (
        patch.object(
            send_cms_notifications_module.cms_client_token_provider,
            "get_access_token",
            return_value="token",
        ),
        patch("requests.post", return_value=mock_response) as mock_post,
    ):
        advertise_book_to_cms(dbsession, task, "book.zim")
        mock_post.assert_called_once()
        assert mock_post.call_args[1]["json"]["id"] == "book-id"

    dbsession.refresh(file)
    assert file.cms_on is not None
    assert file.cms_notified is True
    assert file.cms_notification_failed_permanently is False


def test_cms_client_token_provider_initial_token_request():
    """Test that initial access token is requested from OAuth server"""
    provider = CMSClientTokenProvider()

    mock_response = MagicMock()
    mock_response.json.return_value = {
        "access_token": "test_token_123",
        "expires_in": 3600,
    }

    with patch("requests.post", return_value=mock_response) as mock_post:
        token = provider.get_access_token()

        assert token == "test_token_123"
        mock_post.assert_called_once()
        call_args = mock_post.call_args
        assert "/oauth2/token" in call_args[0][0]
        assert call_args[1]["data"] == {
            "grant_type": "client_credentials",
            "audience": "",
        }


def test_cms_client_token_provider_reuses_valid_token():
    """Test that valid token is reused without making new requests"""
    provider = CMSClientTokenProvider()

    mock_response = MagicMock()
    mock_response.json.return_value = {
        "access_token": "test_token_123",
        "expires_in": 3600,
    }

    with patch("requests.post", return_value=mock_response) as mock_post:
        # First call - should make request
        token1 = provider.get_access_token()
        assert token1 == "test_token_123"
        assert mock_post.call_count == 1

        # Second call - should reuse token without new request
        token2 = provider.get_access_token()
        assert token2 == "test_token_123"
        assert mock_post.call_count == 1


def test_cms_client_token_provider_refreshes_expired_token():
    """Test that expired token triggers a new token request"""
    provider = CMSClientTokenProvider()

    mock_response1 = MagicMock()
    mock_response1.json.return_value = {
        "access_token": "old_token",
        "expires_in": 0,  # Token expires immediately
    }

    mock_response2 = MagicMock()
    mock_response2.json.return_value = {
        "access_token": "new_token",
        "expires_in": 3600,
    }

    with patch(
        "requests.post", side_effect=[mock_response1, mock_response2]
    ) as mock_post:
        # First call - gets old token that expires immediately
        token1 = provider.get_access_token()
        assert token1 == "old_token"
        assert mock_post.call_count == 1

        # Second call - token expired, should get new token
        token2 = provider.get_access_token()
        assert token2 == "new_token"
        assert mock_post.call_count == 2
