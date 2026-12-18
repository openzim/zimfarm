import datetime
from collections.abc import Sequence
from typing import Any, Literal, cast
from uuid import UUID

from sqlalchemy import exists, func, literal, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Bundle, selectinload
from sqlalchemy.orm import Session as OrmSession

from zimfarm_backend.common import getnow, is_valid_uuid
from zimfarm_backend.common.constants import parse_bool
from zimfarm_backend.common.enums import TaskStatus
from zimfarm_backend.common.schemas.models import FileCreateUpdateSchema
from zimfarm_backend.common.schemas.offliners.models import OfflinerSpecSchema
from zimfarm_backend.common.schemas.orms import (
    ConfigResourcesSchema,
    ConfigWithOnlyResourcesSchema,
    ExpandedRecipeConfigSchema,
    ListResult,
    MostRecentTaskSchema,
    OfflinerDefinitionSchema,
    RecipeNotificationSchema,
    RequestedTaskFullSchema,
    RunningTask,
    TaskContainerSchema,
    TaskFileSchema,
    TaskFullSchema,
    TaskLightSchema,
    TaskUploadSchema,
)
from zimfarm_backend.db.exceptions import (
    RecordAlreadyExistsError,
    RecordDoesNotExistError,
)
from zimfarm_backend.db.models import (
    Account,
    File,
    OfflinerDefinition,
    Recipe,
    RequestedTask,
    Task,
    TeamRecipe,
    Worker,
)
from zimfarm_backend.db.offliner import get_offliner
from zimfarm_backend.db.offliner_definition import create_offliner_instance
from zimfarm_backend.db.recipe import get_recipe_duration
from zimfarm_backend.utils.timestamp import (
    get_status_timestamp_expr,
    get_timestamp_for_status,
)


def create_task_file_schema(file: File) -> TaskFileSchema:
    return TaskFileSchema(
        name=file.name,
        task_id=file.task_id,
        size=file.size,
        status=file.status,
        created_timestamp=file.created_timestamp,
        uploaded_timestamp=file.uploaded_timestamp,
        failed_timestamp=file.failed_timestamp,
        check_timestamp=file.check_timestamp,
        check_result=file.check_result,
        check_filename=file.check_filename,
        check_upload_timestamp=file.check_upload_timestamp,
        info=file.info,
        cms_on=file.cms_on,
        cms_notified=file.cms_notified,
        cms_notification_failed_permanently=file.cms_notification_failed_permanently,
    )


def get_task_by_id_or_none(
    session: OrmSession, task_id: UUID, accessible_team_ids: Sequence[UUID] | None
) -> TaskFullSchema | None:
    """
    Get a task by id or None if it does not exist
    """
    stmt = (
        select(
            Task,
            OfflinerDefinition.id.label("offliner_definition_id"),
            OfflinerDefinition.offliner.label("offliner"),
            OfflinerDefinition.schema.label("offliner_schema"),
            OfflinerDefinition.version.label("offliner_version"),
            OfflinerDefinition.created_at.label("offliner_definition_created_at"),
            Recipe.name.label("recipe_name"),
            Worker.name.label("worker_name"),
        )
        .options(
            selectinload(Task.files),
            selectinload(Task.requested_by),
            selectinload(Task.canceled_by),
        )
        .join(OfflinerDefinition, Task.offliner_definition)
        .join(Recipe, Task.recipe, isouter=True)
        .join(Worker, Task.worker, isouter=True)
        .where(
            Task.id == task_id,
            exists().where(
                TeamRecipe.recipe_id == Task.recipe_id,
                TeamRecipe.team_id.in_(accessible_team_ids or []),
            )
            | (
                Task.recipe_id.is_(None)
                & Task.team_ids.overlap(accessible_team_ids or [])
            )
            | (accessible_team_ids is None),
        )
    )
    if row := session.execute(stmt).one_or_none():
        task = cast(Task, row.Task)
        return TaskFullSchema(
            id=task.id,
            status=task.status,
            timestamp=task.timestamp,
            config=ExpandedRecipeConfigSchema.model_validate(
                {
                    "warehouse_path": task.config["warehouse_path"],
                    "resources": task.config["resources"],
                    "platform": task.config.get("platform"),
                    "offliner": create_offliner_instance(
                        offliner=get_offliner(session, row.offliner),
                        offliner_definition=OfflinerDefinitionSchema(
                            id=row.offliner_definition_id,
                            version=row.offliner_version,
                            created_at=row.offliner_definition_created_at,
                            offliner=row.offliner,
                            schema_=OfflinerSpecSchema.model_validate(
                                row.offliner_schema
                            ),
                        ),
                        data=task.config["offliner"],
                        skip_validation=True,
                    ),
                    "monitor": parse_bool(task.config.get("monitor")),
                    "image": task.config["image"],
                    "mount_point": task.config["mount_point"],
                    "command": task.config["command"],
                    "str_command": task.config["str_command"],
                    "artifacts_globs": task.config.get("artifacts_globs", []),
                },
                context={"skip_validation": True},
            ),
            events=task.events,
            debug=task.debug,
            requested_by=task.requested_by.display_name,
            canceled_by=task.canceled_by.display_name if task.canceled_by else None,
            container=TaskContainerSchema.model_validate(task.container),
            priority=task.priority,
            notification=(
                RecipeNotificationSchema.model_validate(task.notification)
                if task.notification
                else None
            ),
            files={file.name: create_task_file_schema(file) for file in task.files},
            upload=TaskUploadSchema.model_validate(task.upload),
            updated_at=task.updated_at,
            original_recipe_name=task.original_recipe_name,
            recipe_id=task.recipe_id,
            recipe_name=row.recipe_name,
            worker_name=row.worker_name,
            context=task.context,
            offliner_definition_id=row.offliner_definition_id,
            version=row.offliner_version,
            offliner=row.offliner,
        )
    return None


def get_task_by_id(
    session: OrmSession, task_id: UUID, accessible_team_ids: Sequence[UUID] | None
) -> TaskFullSchema:
    if task := get_task_by_id_or_none(session, task_id, accessible_team_ids):
        return task
    raise RecordDoesNotExistError(f"Task with id {task_id} does not exist")


def get_tasks(
    session: OrmSession,
    *,
    skip: int,
    limit: int,
    accessible_team_ids: Sequence[UUID] | None,
    status: list[TaskStatus] | None = None,
    recipe_identifier: list[str] | None = None,
    sort_criteria: Literal["updated_at", "doing", "done", "failed"] = "updated_at",
    offliner: str | None = None,
    fetch_most_recent_tasks: bool = False,
) -> ListResult[TaskLightSchema]:
    # Determine the event/column to sort the results based on sort_criteria
    match sort_criteria:
        case "done":
            order_by = get_status_timestamp_expr(
                Task.timestamp, TaskStatus.succeeded
            ).desc()
        case "doing":
            order_by = get_status_timestamp_expr(
                Task.timestamp, TaskStatus.reserved
            ).desc()
        case "failed" | "updated_at":
            order_by = Task.updated_at.desc()
        case _:
            order_by = Task.updated_at.desc()

    if recipe_identifier is not None:
        if is_valid_uuid(recipe_identifier[0]):
            recipe_where_clause = Recipe.id.in_(recipe_identifier)
        else:
            recipe_where_clause = Recipe.name.in_(recipe_identifier)
    else:
        # if no recipe identifier, then we don't filter by that column and just set it
        # it to true so every row passes the condition
        recipe_where_clause = literal(True)

    status = status or list(TaskStatus)
    stmt = (  # pyright: ignore[reportUnknownVariableType]
        select(
            func.count().over().label("nb_records"),
            Task.id,
            Task.status,
            Task.timestamp,
            Task.original_recipe_name,
            Task.context,
            Task.priority,
            Bundle(  # pyright: ignore[reportUnknownArgumentType]
                "config",
                Task.config["resources"].label("resources"),
            ),
            Task.updated_at,
            Account.display_name.label("requested_by"),
            Recipe.name.label("recipe_name"),
            Recipe.id.label("recipe_id"),
            Recipe.enabled.label("recipe_enabled"),
            Worker.name.label("worker_name"),
        )
        .join(Account, Task.requested_by)
        .join(Worker, Task.worker, isouter=True)
        .join(Recipe, Task.recipe, isouter=True)
        .where(
            recipe_where_clause,
            (Recipe.config["offliner"]["offliner_id"].astext == offliner)
            | (offliner is None),
            (Task.status.in_(status)),
            exists().where(
                TeamRecipe.recipe_id == Task.recipe_id,
                TeamRecipe.team_id.in_(accessible_team_ids or []),
            )
            | (
                Task.recipe_id.is_(None)
                & Task.team_ids.overlap(accessible_team_ids or [])
            )
            | (accessible_team_ids is None),
        )
        .order_by(order_by)
        .offset(skip)
        .limit(limit)
    )

    results = ListResult[TaskLightSchema](nb_records=0, records=[])
    for (
        nb_records,
        _id,
        _status,
        timestamp,
        original_recipe_name,
        context,
        priority,
        config,
        updated_at,
        requested_by,
        _recipe_name,
        _recipe_id,
        _recipe_enabled,
        worker_name,
    ) in session.execute(
        stmt  # pyright: ignore[reportUnknownArgumentType]
    ).all():
        results.nb_records = nb_records
        results.records.append(
            TaskLightSchema(
                id=_id,
                status=_status,
                timestamp=timestamp,
                original_recipe_name=original_recipe_name,
                context=context,
                priority=priority,
                config=ConfigWithOnlyResourcesSchema(
                    resources=ConfigResourcesSchema(
                        cpu=config.resources["cpu"],
                        disk=config.resources["disk"],
                        memory=config.resources["memory"],
                    ),
                ),
                updated_at=updated_at,
                requested_by=requested_by,
                recipe_name=_recipe_name,
                recipe_id=_recipe_id,
                recipe_enabled=_recipe_enabled,
                worker_name=worker_name,
            )
        )

    if fetch_most_recent_tasks:
        recipe_ids: set[UUID] = {
            task.recipe_id for task in results.records if task.recipe_id
        }
        if recipe_ids:
            stmt = (
                select(
                    Task.recipe_id,
                    Task.id,
                    Task.status,
                    Task.updated_at,
                    Task.timestamp,
                )
                .join(Task, Recipe.most_recent_task, isouter=True)
                .where(Task.recipe_id.in_(list(recipe_ids)))
            )
            for (
                schedule_id,
                task_id,
                task_status,
                task_updated_at,
                task_timestamp,
            ) in session.execute(stmt).all():
                for task in results.records:
                    if schedule_id == task.recipe_id:
                        task.recipe_most_recent_task = MostRecentTaskSchema(
                            id=task_id,
                            status=task_status,
                            updated_at=task_updated_at,
                            timestamp=task_timestamp,
                        )

            # a requested task is always more recent than any task of the recipe,
            # and there is at most one of them per recipe
            requested_stmt = select(
                RequestedTask.recipe_id,
                RequestedTask.id,
                RequestedTask.status,
                RequestedTask.updated_at,
                RequestedTask.timestamp,
            ).where(RequestedTask.recipe_id.in_(list(recipe_ids)))
            for (
                schedule_id,
                requested_task_id,
                requested_task_status,
                requested_task_updated_at,
                requested_task_timestamp,
            ) in session.execute(requested_stmt).all():
                for task in results.records:
                    if schedule_id == task.recipe_id:
                        task.recipe_most_recent_task = MostRecentTaskSchema(
                            id=requested_task_id,
                            status=requested_task_status,
                            updated_at=requested_task_updated_at,
                            timestamp=requested_task_timestamp,
                            is_requested=True,
                        )

    return results


def create_task(
    session: OrmSession,
    *,
    requested_task: RequestedTaskFullSchema,
    worker_id: UUID,
    accessible_team_ids: Sequence[UUID] | None,
) -> TaskFullSchema:
    """
    Create a task from a requested task
    """
    task = Task(
        updated_at=requested_task.updated_at,
        events=requested_task.events,
        debug={},
        status=requested_task.status,
        timestamp=requested_task.timestamp,
        container={},
        priority=requested_task.priority,
        config=requested_task.config.model_dump(
            mode="json", context={"show_secrets": True}
        ),
        notification=(
            requested_task.notification.model_dump(mode="json")
            if requested_task.notification
            else {}
        ),
        upload=requested_task.upload.model_dump(mode="json"),
        original_recipe_name=requested_task.original_recipe_name,
        context=requested_task.context,
    )
    task.id = requested_task.id
    task.requested_by_id = requested_task.requester_id
    task.recipe_id = requested_task.recipe_id
    task.team_ids = list(requested_task.team_ids)
    task.worker_id = worker_id
    task.offliner_definition_id = requested_task.offliner_definition_id
    session.add(task)
    try:
        session.flush()
    except IntegrityError as exc:
        raise RecordAlreadyExistsError(
            f"Task with id {requested_task.id} already exists"
        ) from exc
    return get_task_by_id(session, requested_task.id, accessible_team_ids)


def get_oldest_task_timestamp(
    session: OrmSession, status: TaskStatus
) -> datetime.datetime:
    """
    Get the oldest task timestamp for a given status or now if no tasks with this status
    """
    rows: list[list[tuple[str, datetime.datetime]]] = list(
        session.scalars(
            select(
                Task.timestamp,
            ).where(Task.status == status)
        ).all()
    )
    return min([getnow(), *[timestamp for row in rows for _, timestamp in row]])


def get_currently_running_tasks(
    session: OrmSession,
    worker_name: str | None = None,
) -> list[RunningTask]:
    """list of tasks being run at this moment, including ETA"""

    stmt = (
        select(Task)
        .join(Worker)
        .where(
            Task.status.notin_(TaskStatus.complete()),
            (Worker.name == worker_name) | (worker_name is None),
        )
    )
    return [
        RunningTask(
            id=task.id,
            config=ExpandedRecipeConfigSchema.model_validate(
                {
                    **task.config,
                    "offliner": create_offliner_instance(
                        offliner=get_offliner(
                            session, task.offliner_definition.offliner
                        ),
                        offliner_definition=task.offliner_definition,
                        data=task.config["offliner"],
                        skip_validation=True,
                    ),
                },
                context={"skip_validation": True},
            ),
            recipe_name=task.recipe.name if task.recipe else None,
            timestamp=task.timestamp,
            updated_at=task.updated_at,
            worker_name=task.worker.name,
            status=task.status,
            **compute_task_eta(session, task),
        )
        for task in session.scalars(stmt).all()
    ]


def compute_task_eta(session: OrmSession, task: Task) -> dict[str, Any]:
    """compute task duration (dict), remaining (seconds) and eta (datetime)"""
    now = getnow()
    duration = get_recipe_duration(
        session,
        recipe_identifier=task.recipe.name if task.recipe else None,
        worker_name=task.worker.name,
        accessible_team_ids=None,
    )
    elapsed = now - get_timestamp_for_status(
        task.timestamp, "started", get_timestamp_for_status(task.timestamp, "reserved")
    )
    remaining = max([duration.value - elapsed.total_seconds(), 60])  # seconds
    remaining *= 1.005  # .5% margin
    eta = now + datetime.timedelta(seconds=remaining)
    return {
        "duration": duration,
        "remaining": remaining,
        "eta": eta,
    }


def get_task_file_or_none(
    session: OrmSession, task_id: UUID, filename: str
) -> TaskFileSchema | None:
    """Get a task file by task id and file id."""
    file = session.scalars(
        select(File).where(File.task_id == task_id, File.name == filename)
    ).one_or_none()
    return create_task_file_schema(file) if file else None


def get_task_file(session: OrmSession, task_id: UUID, filename: str) -> TaskFileSchema:
    """Get a task file by task id and file name."""
    if file := get_task_file_or_none(session, task_id, filename):
        return file
    raise RecordDoesNotExistError(f"Task {task_id} has no file {filename}")


def create_or_update_task_file(
    session: OrmSession,
    request: FileCreateUpdateSchema,
):
    """Create or update a task file using insert with on conflict update."""
    values = request.model_dump(exclude_unset=True, mode="json")
    stmt = insert(File).values(**values)
    stmt = stmt.on_conflict_do_update(
        index_elements=[File.task_id, File.name],
        set_={
            **request.model_dump(
                exclude_unset=True, exclude={"task_id", "name"}, mode="json"
            )
        },
    )
    session.execute(stmt)
