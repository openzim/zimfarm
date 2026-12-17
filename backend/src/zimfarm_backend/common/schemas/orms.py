import datetime
from collections import defaultdict
from ipaddress import IPv4Address, IPv6Address
from typing import Annotated, Any, Literal
from uuid import UUID

import pytz
from pydantic import AfterValidator, AnyUrl, Field, computed_field, field_serializer

from zimfarm_backend.common import getnow
from zimfarm_backend.common.constants import (
    API_ENDPOINT,
    WORKER_OFFLINE_DELAY_DURATION,
)
from zimfarm_backend.common.enums import DockerImageName
from zimfarm_backend.common.schemas import BaseModel
from zimfarm_backend.common.schemas.fields import (
    ZIMCPU,
    ZIMDisk,
    ZIMMemory,
)
from zimfarm_backend.common.schemas.models import (
    DockerImageVersionSchema,
    ExpandedRecipeConfigSchema,
    LanguageSchema,
    RecipeConfigSchema,
    RecipeNotificationSchema,
)
from zimfarm_backend.common.schemas.offliners.models import OfflinerSpecSchema
from zimfarm_backend.common.schemas.offliners.transformers import (
    get_extension_from_kind,
)


def make_datetime_aware(dt: datetime.datetime) -> datetime.datetime:
    """Make the datetime localized so that it is serialized with a trailing 'Z'"""
    if dt.tzinfo is None:
        return pytz.utc.localize(dt)
    return dt


MadeAwareDateTime = Annotated[datetime.datetime, AfterValidator(make_datetime_aware)]


class ListResult[T](BaseModel):
    nb_records: int
    records: list[T]


class ConfigResourcesSchema(BaseModel):
    """
    Schema for reading a config's resources
    """

    cpu: ZIMCPU
    disk: ZIMDisk
    memory: ZIMMemory


class ConfigWithOnlyResourcesSchema(BaseModel):
    """
    Schema for reading a config model with only its resources
    """

    resources: ConfigResourcesSchema


class ConfigWithOnlyOfflinerAndResourcesSchema(ConfigWithOnlyResourcesSchema):
    """
    Schema for reading a config model with only its offliner and resources
    """

    offliner: str


class MostRecentTaskSchema(BaseModel):
    """
    Schema for reading a most recent task model with some fields
    """

    id: UUID
    status: str
    updated_at: MadeAwareDateTime
    timestamp: list[tuple[str, datetime.datetime]]
    # whether this is a requested task instead of a task
    is_requested: bool = False


class BaseTaskSchema(BaseModel):
    """
    Schema for reading a task model with some fields
    """

    id: UUID
    status: str
    timestamp: list[tuple[str, datetime.datetime]]
    recipe_id: UUID | None = Field(exclude=True)
    recipe_name: str | None
    worker_name: str
    updated_at: datetime.datetime
    requested_by: str
    original_recipe_name: str
    context: str
    priority: int


class TaskLightSchema(BaseTaskSchema):
    """
    Schema for reading a task model with some fields
    """

    config: ConfigWithOnlyResourcesSchema
    recipe_enabled: bool | None = None
    recipe_most_recent_task: MostRecentTaskSchema | None = None


class ZimUrlSchema(BaseModel):
    """Schema for a single zim URL"""

    kind: Literal["view", "download", "zimcheck"]
    url: AnyUrl
    collection: str


class TaskFileSchema(BaseModel):
    """
    Schema for reading the files associated with a task
    """

    name: str
    task_id: UUID
    status: str
    size: int | None = None
    cms_on: datetime.datetime | None = None
    cms_notified: bool | None = None
    cms_notification_failed_permanently: bool = False
    created_timestamp: datetime.datetime | None = None
    uploaded_timestamp: datetime.datetime | None = None
    failed_timestamp: datetime.datetime | None = None
    check_timestamp: datetime.datetime | None = None

    check_result: int | None = None
    check_filename: str | None = None
    check_upload_timestamp: datetime.datetime | None = None
    info: dict[str, Any] = Field(default_factory=dict)
    zim_urls: list[ZimUrlSchema] | None = None


class TaskContainerProgressSchema(BaseModel):
    partial_zim: bool | None = None
    overall: int | None = None
    done: int | None = None
    total: int | None = None


class TaskResourceUsageSchema(BaseModel):
    max_usage: int | float | None = Field(default=None, alias="max")


class TaskCPUUsageSchema(TaskResourceUsageSchema):
    avg_usage: float | None = Field(default=None, alias="avg")


class TaskStatsSchema(BaseModel):
    memory: TaskResourceUsageSchema = Field(default_factory=TaskResourceUsageSchema)
    cpu: TaskCPUUsageSchema = Field(default_factory=TaskCPUUsageSchema)
    disk: TaskResourceUsageSchema = Field(default_factory=TaskResourceUsageSchema)


class TaskContainerSchema(BaseModel):
    """
    Schema for reading the container information of a task
    """

    log: str | None = None
    image: str | None = None
    stats: TaskStatsSchema | None = None
    artifacts: str | None = None
    stderr: str | None = None
    stdout: str | None = None
    command: list[str] = Field(default_factory=list)
    progress: TaskContainerProgressSchema | None = Field(
        default_factory=TaskContainerProgressSchema
    )
    exit_code: int | None = None


class TaskUploadConfigSchema(BaseModel):
    expiration: int | None = None
    upload_uri: str | None = None


class ZimUploadConfigSchema(TaskUploadConfigSchema):
    zimcheck: str | None = None
    disable_warehouse_path: bool | None = None


class TaskUploadSchema(BaseModel):
    zim: ZimUploadConfigSchema | None = None
    logs: TaskUploadConfigSchema | None = None
    artifacts: TaskUploadConfigSchema | None = None
    check: TaskUploadConfigSchema | None = None


class TaskFullSchema(BaseTaskSchema):
    """
    Schema for reading a task model with all fields
    """

    config: ExpandedRecipeConfigSchema
    events: list[dict[str, str | datetime.datetime]]
    debug: dict[str, Any]
    canceled_by: str | None
    container: TaskContainerSchema = Field(default_factory=TaskContainerSchema)
    priority: int
    notification: RecipeNotificationSchema | None
    files: dict[str, TaskFileSchema]
    upload: TaskUploadSchema
    offliner_definition_id: UUID = Field(exclude=True)
    offliner: str
    version: str


class RecipeAwareTaskFullSchema(TaskFullSchema):
    """
    Schema for reading a task model with all fields and its recipe name
    """


class BaseRequestedTaskSchema(BaseModel):
    id: UUID
    status: str
    timestamp: list[tuple[str, datetime.datetime]]
    requested_by: str
    requester_id: UUID = Field(exclude=True)
    priority: int
    recipe_name: str | None
    original_recipe_name: str
    worker_name: str | None
    updated_at: datetime.datetime
    context: str


class RequestedTaskLightSchema(BaseRequestedTaskSchema):
    """
    Schema for reading a requested task model with some fields
    """

    config: ConfigWithOnlyOfflinerAndResourcesSchema


class RequestedTaskFullSchema(BaseRequestedTaskSchema):
    """
    Schema for reading a requested task model with all fields
    """

    config: ExpandedRecipeConfigSchema
    events: list[dict[str, str | datetime.datetime]]
    upload: TaskUploadSchema
    notification: RecipeNotificationSchema | None
    rank: int | None = None
    recipe_id: UUID | None = Field(exclude=True)
    team_ids: list[UUID] = Field(exclude=True, default_factory=list)  # pyright: ignore[reportUnknownVariableType]
    context: str
    offliner_definition_id: UUID = Field(exclude=True)
    offliner: str
    version: str


class ConfigOfflinerOnlySchema(BaseModel):
    """
    Schema for reading a config model with only its offliner
    """

    offliner: str


class TeamLightSchema(BaseModel):
    """Schema for reading few fields of team from database."""

    name: str
    is_private: bool


class RecipeLightSchema(BaseModel):
    """
    Schema for reading a recipe model with some fields
    """

    id: UUID
    name: str
    most_recent_task: MostRecentTaskSchema | None
    config: ConfigOfflinerOnlySchema
    language: LanguageSchema
    enabled: bool
    archived: bool
    nb_requested_tasks: int = Field(exclude=True)
    context: str
    teams: list[TeamLightSchema]

    @computed_field
    @property
    def is_requested(self) -> bool:
        return self.nb_requested_tasks > 0


class RecipeDurationSchema(BaseModel):
    """
    Schema for reading a recipe duration model
    """

    value: int
    on: datetime.datetime
    worker_name: str | None
    default: bool


class TeamFullSchema(TeamLightSchema):
    id: UUID


class RecipeHistorySchema(BaseModel):
    """
    Schema for reading a recipe history model
    """

    id: UUID
    author: str
    created_at: datetime.datetime
    comment: str | None
    name: str
    enabled: bool
    language_code: str
    tags: list[str]
    periodicity: str
    context: str
    archived: bool
    offliner_definition_version: str | None = None
    # entries are serialized as dict[str, Any] instead of RecipeConfigSchema
    # because the entry is possibly outdated and would fail validation as the
    # offliner schema evolves
    config: dict[str, Any]
    notification: dict[str, Any] | None = None
    teams: list[TeamLightSchema]


class RecipeFullSchema(BaseModel):
    """
    Schema for reading a recipe model with all fields
    """

    id: UUID
    language: LanguageSchema
    durations: list[RecipeDurationSchema] = Field(exclude=True)
    name: str
    config: RecipeConfigSchema | ExpandedRecipeConfigSchema
    enabled: bool
    tags: list[str]
    teams: list[TeamLightSchema]
    periodicity: str
    notification: RecipeNotificationSchema | None
    most_recent_task: MostRecentTaskSchema | None
    nb_requested_tasks: int = Field(exclude=True)
    is_valid: bool
    archived: bool
    context: str
    offliner_definition_id: UUID = Field(exclude=True)
    similarity_data: list[str] = Field(exclude=True)
    offliner: str
    version: str

    @computed_field
    @property
    def is_requested(self) -> bool:
        return self.nb_requested_tasks > 0

    @computed_field
    @property
    def duration(self) -> dict[str, Any]:
        duration_res: dict[str, Any] = {}
        duration_res["available"] = False
        duration_res["default"] = None
        workers_duration: dict[str, dict[str, Any]] = defaultdict(dict)
        for duration in self.durations:
            if duration.default:
                duration_res["default"] = RecipeDurationSchema.model_validate(
                    duration
                ).model_dump(mode="json")
            if duration.worker_name:
                duration_res["available"] = True
                workers_duration["workers"][duration.worker_name] = (
                    RecipeDurationSchema.model_validate(duration).model_dump(
                        mode="json"
                    )
                )
        return {
            **duration_res,
            "workers": workers_duration["workers"] if workers_duration else None,
        }


class BaseWorkerSchema(BaseModel):
    id: UUID = Field(exclude=True)
    show_secrets: bool = Field(default=True, exclude=True)
    name: str
    offliners: list[str]
    last_seen: datetime.datetime | None = None
    cordoned: bool
    admin_disabled: bool
    contexts: dict[str, IPv4Address | IPv6Address | None]
    last_ip: IPv4Address | None = Field(exclude=True)
    selfish: bool
    docker_image: DockerImageVersionSchema | None
    platforms: dict[str, Any]

    @computed_field
    @property
    def ip_changed(self) -> bool:
        """Determine if last_ip is not found in context-set IPs"""
        context_ips = {ip for _, ip in self.contexts.items() if ip is not None}
        if context_ips:
            return self.last_ip not in context_ips
        return False

    @field_serializer("last_ip")
    def serialize_ip(self, last_ip: IPv4Address | None):
        return str(last_ip) if self.show_secrets else None

    @field_serializer("contexts")
    def serialize_context_ips(
        self, contexts: dict[str, IPv4Address | IPv6Address | None]
    ):
        if self.show_secrets:
            return {
                context: str(ip) if ip else None for context, ip in contexts.items()
            }
        return dict.fromkeys(contexts)


class Worker(BaseWorkerSchema):
    """
    Schema for reading a worker model
    """

    id: UUID
    cpu: ZIMCPU
    memory: ZIMMemory
    disk: ZIMDisk
    deleted: bool
    account_id: UUID


class WorkerResourcesSchema(BaseModel):
    available: ConfigResourcesSchema
    total: ConfigResourcesSchema


class WorkerLightSchema(BaseWorkerSchema):
    """
    Schema for reading a worker model with some fields
    """

    resources: WorkerResourcesSchema
    username: str

    @computed_field
    @property
    def status(self) -> str:
        if (
            self.last_seen
            and (getnow() - self.last_seen).total_seconds()
            < WORKER_OFFLINE_DELAY_DURATION
        ):
            return "online"
        return "offline"


class RunningTask(BaseModel):
    id: UUID
    updated_at: datetime.datetime
    config: ExpandedRecipeConfigSchema
    recipe_name: str | None
    status: str
    timestamp: list[tuple[str, datetime.datetime]]
    worker_name: str
    duration: RecipeDurationSchema
    remaining: float
    eta: datetime.datetime


class OfflinerDefinitionSchema(BaseModel):
    """
    Schema for reading a offliner definition model
    """

    id: UUID = Field(exclude=True)
    offliner: str
    version: str
    created_at: datetime.datetime
    # schema overshadows Pydantic's schema method, so, use schema_ instead
    schema_: OfflinerSpecSchema = Field(serialization_alias="schema")


class OfflinerSchema(BaseModel):
    """
    Schema for reading a offliner model
    """

    id: str
    base_model: str
    docker_image_name: DockerImageName
    command_name: str
    ci_secret_hash: str | None = Field(exclude=True)


class BaseAccountSchema(BaseModel):
    """
    Base schema for reading an account model
    """

    id: UUID
    username: str | None
    display_name: str
    has_password: bool


class AccountSchema(BaseAccountSchema):
    """
    Schema for reading an account model
    """

    role: str | None
    scope: dict[str, dict[str, bool]]
    teams: list[str]
    idp_sub: UUID | None


class BaseSshKeySchema(BaseModel):
    """
    Base schema for reading a ssh key model
    """

    key: str
    name: str
    type: str


class SshKeyRead(BaseSshKeySchema):
    """
    Schema for reading a ssh key model
    """

    added: datetime.datetime
    fingerprint: str


class BaseWorkerWithSshKeysSchema(BaseSshKeySchema):
    """
    Base schema for reading an account model with its ssh keys
    """

    worker_name: str


class BaseBlobSchema(BaseModel):
    flag_name: str
    kind: str
    checksum: str
    comments: str | None = None


class CreateBlobSchema(BaseBlobSchema):
    content: bytes


class BlobSchema(BaseBlobSchema):
    id: UUID
    recipe_id: UUID | None = Field(exclude=True, default=None)
    created_at: datetime.datetime
    content: bytes | None = Field(exclude=True)

    @computed_field
    @property
    def filename(self) -> str:
        return f"{self.id}{get_extension_from_kind(self.kind)}"

    @computed_field
    @property
    def url(self) -> str:
        return f"{API_ENDPOINT}/blobs/download/{self.filename}"


class WorkerMetricsSchema(WorkerLightSchema):
    """
    Schema for reading a worker model with full details and metrics
    """

    last_ip: IPv4Address | None
    running_tasks: list[RunningTask]
    nb_tasks_total: int
    nb_tasks_completed: int
    nb_tasks_succeeded: int
    nb_tasks_failed: int
    ssh_keys: list[SshKeyRead]

    @computed_field
    @property
    def current_usage(self) -> ConfigResourcesSchema:
        return ConfigResourcesSchema(
            cpu=self.resources.total.cpu - self.resources.available.cpu,
            memory=self.resources.total.memory - self.resources.available.memory,
            disk=self.resources.total.disk - self.resources.available.disk,
        )


class TeamHistorySchema(BaseModel):
    """
    Schema for reading a collection history model
    """

    id: UUID
    comment: str | None
    author: str
    name: str | None
    created_at: datetime.datetime
    is_private: bool
