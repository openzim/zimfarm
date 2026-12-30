#!/usr/bin/env python3
# vim: ai ts=4 sts=4 et sw=4 nu

import datetime
import os
import shutil
import signal
import time
import urllib.parse
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Any, NamedTuple

from docker.errors import NotFound

from zimfarm_worker.common import getnow, logger
from zimfarm_worker.common.constants import (
    CANCEL_REQUESTED,
    CANCELED,
    CANCELING,
    CORDONED,
    PHYSICAL_CPU,
    PHYSICAL_MEMORY,
    PLATFORMS_TASKS,
    SUPPORTED_OFFLINERS,
    ZIMFARM_CPUS,
    ZIMFARM_MEMORY,
    getenv,
    parse_bool,
)
from zimfarm_worker.common.docker import (
    get_running_container_name,
    inspect_container,
    inspect_image,
    list_containers,
    query_host_stats,
    remove_container,
    start_task_worker,
    stop_container,
    stop_task_worker,
)
from zimfarm_worker.common.requests import Response
from zimfarm_worker.common.utils import format_size
from zimfarm_worker.common.worker import BaseWorker


def _is_confirmed_task_not_found(response: Response) -> bool:
    """Return True only for a structured Zimfarm API 404 response.

    Zimfarm's RecordDoesNotExistError and HTTPException handlers return
    ``{"success": False, "message": "..."}``. Rejecting HTML, plain-text,
    empty, non-dict, and generic route-mismatch ``{"detail": "Not Found"}``
    404s prevents misrouted proxies or gateway errors from canceling live tasks.
    """
    message = response.json.get("message")
    return (
        response.status_code == HTTPStatus.NOT_FOUND
        and response.json.get("success") is False
        and isinstance(message, str)
        and bool(message.strip())
    )


class TaskIdent(NamedTuple):
    api_uri: str
    id: str


def ident_repr(self: TaskIdent):
    netloc = urllib.parse.urlparse(self.api_uri).netloc
    return f"{self.id}@{netloc}"


TaskIdent.__str__ = ident_repr


@dataclass
class WorkerManagerVersion:
    hash: str
    created_at: datetime.datetime


class WorkerManager(BaseWorker):
    poll_interval = int(
        getenv("POLL_INTERVAL", default=180)
    )  # seconds between each poll
    sleep_interval = int(
        getenv("SLEEP_INTERVAL", default=5)
    )  # seconds to sleep while idle
    selfish = parse_bool(
        getenv("SELFISH", default="false")
    )  # whether to only accept assigned tasks

    def __init__(
        self,
        webapi_uris: list[str],
        workdir: Path,
        worker_name: str,
    ):
        super().__init__(worker_name, webapi_uris, workdir)
        # worker manager versions from API and the one we have locally
        self.api_worker_manager_version: WorkerManagerVersion | None = None
        self.local_worker_manager_version: WorkerManagerVersion | None = None

        self.print_config(
            webapi_uris=webapi_uris,
            workdir=workdir,
            worker_name=worker_name,
            OFFLINERS=SUPPORTED_OFFLINERS,
            PLATFORMS_TASKS=PLATFORMS_TASKS,
            poll_interval=self.poll_interval,
            sleep_interval=self.sleep_interval,
            selfish=self.selfish,
        )
        if ZIMFARM_MEMORY > PHYSICAL_MEMORY:
            logger.warning(
                f"Declared memory {ZIMFARM_MEMORY} appears to be greater than actual "
                f"memory {PHYSICAL_MEMORY}"
            )

        if ZIMFARM_CPUS > PHYSICAL_CPU:
            logger.warning(
                f"Declared CPU count {ZIMFARM_CPUS} appears to be greater than actual "
                f"CPU count {PHYSICAL_CPU}"
            )

        # set data holders
        self.tasks: dict[TaskIdent, dict[str, Any]] = {}
        self.last_poll = datetime.datetime(2020, 1, 1)
        self.should_stop = False

        # check workdir
        self.check_workdir()

        # check SSH private key
        self.check_private_key()

        # ensure we have valid credentials
        self.check_auth()

        # ensure we have access to docker API
        self.check_docker()

        # display resources. These aren't the actual "host" statistics but an
        # aggregation of the total stats used by our own containers.
        host_stats = query_host_stats(self.docker)
        disk_free = self.free_disk_space()
        if host_stats.disk.available > disk_free:
            self.should_stop = True
            logger.critical(
                "Configured disk space is not available. Only "
                f"{format_size(disk_free)} currently available while we expect at "
                f"least {format_size(host_stats.disk.available)} to be available. This "
                "computation is based on running tasks expected disk consumption and a "
                f"configured total of {format_size(host_stats.disk.total)} available "
                "for Zimfarm on the machine. Potential causes might be a task which "
                "consumes more disk than configured in its recipe, dangling objects "
                "(containers, volumes, images) or something else on the host "
                "consuming more disk than anticipated. Exiting..."
            )
            return

        logger.info(
            "Hardware resources:"
            f"\n\tCPU : {host_stats.cpu.total} (total) ;  {host_stats.cpu.available} "
            "(avail)"
            f"\n\tRAM : {format_size(host_stats.memory.total)} (total) ;  "
            f"{format_size(host_stats.memory.available)} (avail)"
            f"\n\tDisk: {format_size(host_stats.disk.total)} (configured) ; "
            f"{format_size(host_stats.disk.available)} (avail) ; "
            f"{format_size(host_stats.disk.used)} (reserved) ; "
        )

        self.check_in()

        # register stop/^C
        self.register_signals()

        self.sync_tasks_and_containers()

    @property
    def should_poll(self):
        return (getnow() - self.last_poll).total_seconds() > self.poll_interval

    def sleep(self):
        time.sleep(self.sleep_interval)

    def get_next_webapi_uri(self) -> str:
        """Next endpoint URI in line for polling

        Maintains an ordered iterator so each are called one after another"""

        def _get_iter():
            index = 0
            while True:
                yield self.webapi_uris[index]
                index += 1
                if index >= len(self.webapi_uris):
                    index = 0

        if not hasattr(self, "uri_iter"):
            self.uri_iter = _get_iter()

        return next(self.uri_iter)

    def poll(self):
        self.check_cancellation()  # update our tasks register

        # a *poll* is *n* calls to our backend APIs
        for _ in range(len(self.webapi_uris)):
            # dont poll other APIs if we received a task. this will ensure the received
            # task gets to start and assign its resources before requesting more
            if self.poll_api(self.get_next_webapi_uri()):
                break

    def poll_api(self, webapi_uri: str) -> bool:
        logger.debug(f"polling {webapi_uri}…")
        self.last_poll = getnow()

        host_stats = query_host_stats(self.docker)
        disk_free = self.free_disk_space()
        if host_stats.disk.available > disk_free:
            self.should_stop = True
            logger.critical(
                f"Available disk space ({format_size(disk_free)}) "
                "is lower than expected "
                f"({format_size(host_stats.disk.available)}). "
                "Exiting..."
            )
            return False

        response = self.query_api(
            method="GET",
            path="/requested-tasks/worker",
            params={
                "worker_name": self.worker_name,
                "total_cpu": host_stats.cpu.total,
                "total_memory": host_stats.memory.total,
                "total_disk": host_stats.disk.total,
                "avail_cpu": host_stats.cpu.available,
                "avail_memory": host_stats.memory.available,
                "avail_disk": host_stats.disk.available,
            },
            webapi_uri=webapi_uri,
        )
        if not response.success:
            logger.warning(
                f"poll failed with HTTP {response.status_code}: {response.json}"
            )
            return False

        if self.selfish:
            response.json["items"] = [
                t
                for t in response.json["items"]
                if t["worker_name"] == self.worker_name
            ]

        if response.json["items"]:
            logger.info(
                "API is offering {nb} task(s): {ids}".format(
                    nb=len(response.json["items"]),
                    ids=[task["id"] for task in response.json["items"]],
                )
            )
            self.start_task(response.json["items"].pop(), webapi_uri)
            # we need to allow the task to start, its container to start and
            # eventually its scraper to start so docker can report to us
            # the assigned resources (on the scraper) _before_ polling again
            self.last_poll = getnow() + datetime.timedelta(seconds=90)
            return True
        return False

    def check_in(self):
        """check_in_at() to all connections"""
        for uri in self.webapi_uris:
            self.check_in_at(uri)

    def check_in_at(self, webapi_uri: str):
        """inform backend that we started a manager, sending resources info"""
        netloc = urllib.parse.urlparse(webapi_uri).netloc
        logger.info(f"checking-in with the API at {netloc}…")

        host_stats = query_host_stats(self.docker)
        try:
            container_info = inspect_container(
                self.docker, get_running_container_name()
            )
            if container_info.get("Image"):
                # Retrieve the image info by stripping the sha256 away from the
                # digest
                image_info = inspect_image(
                    self.docker, container_info["Image"].split(":", 1)[1]
                )
                if image_info.get("RepoDigests") and image_info.get("Created"):
                    # RepoDigests is a list with entries of the form
                    # ghcr.io/...@sha256:...
                    self.local_worker_manager_version = WorkerManagerVersion(
                        hash=image_info["RepoDigests"][0].split("@", 1)[1],
                        created_at=datetime.datetime.fromisoformat(
                            image_info["Created"]
                        ),
                    )
                else:
                    logger.warning("Image has no repo digests.")
        except Exception:
            logger.exception("Failed to retrieve docker image information.")

        payload: dict[str, Any] = {
            "selfish": self.selfish,
            "cpu": host_stats.cpu.total,
            "memory": host_stats.memory.total,
            "disk": host_stats.disk.total,
            "offliners": SUPPORTED_OFFLINERS,
            "platforms": PLATFORMS_TASKS,
            "cordoned": CORDONED,
        }
        if self.local_worker_manager_version:
            payload["docker_image"] = {
                "hash": self.local_worker_manager_version.hash,
                "created_at": self.local_worker_manager_version.created_at.isoformat(),
            }

        response = self.query_api(
            method="PUT",
            path=f"/workers/{self.worker_name}/check-in",
            webapi_uri=webapi_uri,
            payload=payload,
        )
        if not response.success:
            logger.error("\tunable to check-in with the API.")
            logger.debug(response.status_code)
            logger.debug(response.json)
            raise SystemExit()

        logger.info("\tchecked-in!")

        if response.json.get("worker_manager"):
            self.api_worker_manager_version = WorkerManagerVersion(
                hash=response.json["worker_manager"]["hash"],
                created_at=datetime.datetime.fromisoformat(
                    response.json["worker_manager"]["created_at"]
                ),
            )

        if (
            self.local_worker_manager_version
            and self.api_worker_manager_version
            and self.local_worker_manager_version.hash
            != self.api_worker_manager_version.hash
            and self.local_worker_manager_version.created_at
            < self.api_worker_manager_version.created_at
        ):
            logger.warning(
                "Local worker manager image is out of date: "
                f"\n\tLatest Image Hash={self.api_worker_manager_version.hash}"
                f"\n\t\tCreated={self.api_worker_manager_version.created_at.isoformat()}"
                f"\n\tLocal Image Hash={self.local_worker_manager_version.hash}"
                f"\n\t\tCreated={self.local_worker_manager_version.created_at.isoformat()}"
                "\nPlease, update the worker manager to the latest "
                "version using the `zimfarm start` command."
            )

    def check_cancellation(self):
        cancel_events = {CANCEL_REQUESTED, CANCELED}
        for task_ident in list(self.tasks.keys()):
            if self.tasks.get(task_ident, {}).get("status") in [CANCELED, CANCELING]:
                continue  # already handling cancellation

            if not self.update_task_data(task_ident):
                continue

            logger.debug(f"Checking if task {task_ident} should be cancelled...")
            task_data = self.tasks.get(task_ident)
            if not task_data:
                continue

            task_status = task_data.get("status")
            if not task_status:
                logger.warning(
                    f"Task {task_ident} data is missing status; skipping cancellation "
                    "check."
                )
                continue

            event_codes = {event["code"] for event in task_data.get("events", [])}
            if task_status in cancel_events or event_codes & cancel_events:
                # If a task is CANCEL_REQUESTED, then, we don't want to remove it
                # from the list of tasks as it would already by handling cancellation
                # signal
                self.cancel_task(task_ident, remove=task_status == CANCELED)

    def cancel_task(self, task_ident: TaskIdent, *, remove: bool = True):
        """Cancel task and optionally remove task from list of tasks.

        Removing a task from list of tasks marks it's containers and workdir folders
        for deletion.
        """
        logger.debug(f"canceling task: {task_ident}")
        try:
            self.tasks[task_ident]["status"] = CANCELING
        except KeyError:
            pass
        self.stop_task_worker(task_ident, timeout=60)
        if remove:
            self.tasks.pop(task_ident, None)

    def update_task_data(self, task_ident: TaskIdent):
        """request task object from server and update locally"""

        logger.debug(f"update_task_data: {task_ident}")
        response = self.query_api(
            method="GET",
            path=f"/tasks/{task_ident.id}",
            webapi_uri=task_ident.api_uri,
        )
        if response.success and response.status_code == HTTPStatus.OK:
            if not response.json:
                logger.warning(
                    f"received empty task detail for {task_ident.id}; ignoring"
                )
                return False
            self.tasks[task_ident] = response.json
            return True

        if _is_confirmed_task_not_found(response):
            logger.warning(f"task {task_ident.id} is gone. cancelling it")
            self.cancel_task(task_ident)
        elif response.status_code == HTTPStatus.NOT_FOUND:
            logger.warning(
                f"received unexpected non-API 404 for task {task_ident.id}; "
                "not cancelling it"
            )
        else:
            logger.warning(f"couldn't retrieve task detail for {task_ident.id}")
        return response.success

    def sync_tasks_and_containers(self):
        # list of completed containers (successfully ran)
        completed_containers = list_containers(
            self.docker,
            all=True,
            filters={"label": ["zimtask=yes"], "exited": 0},
            ignore_removed=True,
        )

        # list of running containers
        running_containers = list_containers(
            self.docker,
            filters={"label": ["zimtask=yes"]},
            ignore_removed=True,
        )

        # list of task_idents for running containers
        running_task_idents: list[TaskIdent] = []
        for container in running_containers:
            webapi_uri = container.labels.get("webapi_uri")
            task_id = container.labels.get("task_id")
            if not webapi_uri or not task_id:
                logger.warning(
                    f"Skipping running container {container.name} missing "
                    "webapi_uri or task_id label."
                )
                continue
            running_task_idents.append(TaskIdent(webapi_uri, task_id))

        # remove completed containers
        for container in completed_containers:
            logger.info(f"container {container.name} exited successfully, removing.")
            remove_container(self.docker, container=container.name)

        # make sure we are tracking task for all running containers
        for task_ident in running_task_idents:
            if task_ident not in self.tasks.keys():
                logger.info(f"found running container for {task_ident}.")
                self.update_task_data(task_ident)

        # filter our tasks register of gone containers
        for task_ident in list(self.tasks.keys()):
            if task_ident not in running_task_idents:
                logger.info(f"task {task_ident} is not running anymore, unwatching.")
                self.tasks.pop(task_ident, None)

    def cleanup_leftovers(self):
        """Clean up leftover containers and workdir folders."""
        logger.debug("Running cleanup of leftover containers and workdir folders")

        known_task_ids = {task_ident.id for task_ident in self.tasks.keys()}

        try:
            all_zimfarm_containers = list_containers(
                self.docker,
                all=True,
                filters={"label": ["zimfarm"]},
                ignore_removed=True,
            )
        except Exception as exc:
            logger.warning(f"Error listing containers during cleanup: {exc}")
            return

        # Derive live zimtask IDs from the same snapshot so tasks whose API lookup
        # failed transiently remain protected. Explicitly avoid RUNNING_STATUSES here
        # because it includes "created" and "removing", which would leak failed
        # created containers and block cleanup of removing tasks.
        live_zimtask_ids: set[str] = {
            task_id
            for container in all_zimfarm_containers
            if container.labels.get("zimtask") == "yes"
            and container.status in ("running", "paused", "restarting")
            and (task_id := container.labels.get("task_id"))
        }
        protected_task_ids = known_task_ids | live_zimtask_ids

        # Clean up leftover containers
        for container in all_zimfarm_containers:
            try:
                task_id = container.labels.get("task_id")

                if not task_id:
                    continue

                if task_id not in protected_task_ids:
                    logger.info(
                        f"Cleaning up leftover container {container.name} "
                        f"for task {task_id}"
                    )
                    try:
                        stop_container(self.docker, container.name, timeout=10)
                    except Exception as exc:
                        logger.debug(
                            f"Could not stop container {container.name}: {exc}"
                        )

                    try:
                        remove_container(
                            self.docker, container=container.name, force=True
                        )
                        logger.info(f"Removed leftover container {container.name}")
                    except NotFound as exc:
                        logger.debug(
                            f"Container {container.name} already removed: {exc}"
                        )
                    except Exception as exc:
                        logger.warning(
                            f"Failed to remove container {container.name}: {exc}"
                        )

            except Exception as exc:
                logger.debug(f"Could not process container {container.name}: {exc}")

        # Clean up leftover workdir folders
        try:
            if not self.workdir.exists():
                logger.debug(
                    f"Workdir {self.workdir} does not exist, skipping folder cleanup"
                )
                return

            for item in self.workdir.iterdir():
                if not item.is_dir():
                    continue

                # Folder name should be a task_id
                folder_task_id = item.name

                if folder_task_id in protected_task_ids:
                    continue

                logger.info(
                    f"Cleaning up leftover workdir folder {item} "
                    f"for task {folder_task_id}"
                )
                try:
                    shutil.rmtree(item)
                    logger.info(f"Removed leftover workdir folder {item}")
                except Exception as exc:
                    logger.warning(f"Failed to remove workdir folder {item}: {exc}")
        except Exception as exc:
            logger.warning(f"Error during workdir cleanup: {exc}")

    def stop_task_worker(self, task_ident: TaskIdent, timeout: int = 20):
        logger.debug(f"stop_task_worker: {task_ident.id}")
        stop_task_worker(self.docker, task_id=task_ident.id, timeout=timeout)

    def start_task(self, requested_task: dict[str, Any], webapi_uri: str):
        task_ident = TaskIdent(webapi_uri, requested_task["id"])
        logger.debug(f"start_task: {task_ident}")

        response = self.query_api(
            method="POST",
            path=f"/tasks/{task_ident.id}",
            payload={"worker_name": self.worker_name},
            webapi_uri=task_ident.api_uri,
        )
        if response.success and response.status_code == HTTPStatus.CREATED:
            self.update_task_data(task_ident)
            self.start_task_worker(requested_task, webapi_uri)
        elif response.status_code == HTTPStatus.LOCKED:
            logger.warning(f"task {task_ident.id} belongs to another worker. skipping")
        else:
            logger.warning(f"couldn't request task: {task_ident.id}")
            logger.warning(f"HTTP {response.status_code}: {response.json}")

    def start_task_worker(self, requested_task: dict[str, Any], webapi_uri: str):
        """launch docker task-worker container for task"""
        logger.debug(f"start_task_worker: {requested_task['id']}")
        start_task_worker(
            self.docker,
            task=requested_task,
            webapi_uri=webapi_uri,
            workdir=self.workdir,
            worker_name=self.worker_name,
        )

    def free_disk_space(self):
        """Get the available disk space on the host machine"""
        workir_fs_stats = os.statvfs(self.workdir)
        disk_free = workir_fs_stats.f_bavail * workir_fs_stats.f_frsize
        return disk_free

    def exit_gracefully(self, signum: int, _: Any):
        signame = signal.strsignal(signum)
        self.should_stop = True
        if signum == signal.SIGQUIT:
            logger.info(f"received exit signal ({signame}). stopping all task workers…")
            for task_ident in self.tasks.keys():
                self.stop_task_worker(task_ident)
        else:
            logger.info(f"received exit signal ({signame}).")
        logger.info("clean-up successful")

    def run(self):
        if self.should_stop:  # early exit
            return 1

        while not self.should_stop:
            if self.should_poll:
                self.sync_tasks_and_containers()
                self.cleanup_leftovers()
                self.poll()
            else:
                self.sleep()
