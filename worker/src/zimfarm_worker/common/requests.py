from dataclasses import dataclass
from http import HTTPStatus
from json import JSONDecodeError
from typing import Any, cast

import requests

from zimfarm_worker.common import logger
from zimfarm_worker.common.constants import REQUESTS_TIMEOUT


@dataclass
class Response:
    """A response from the webapi"""

    status_code: int
    success: bool
    json: dict[str, Any]


def query_api(
    url: str,
    method: str = "get",
    *,
    headers: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    timeout: int = REQUESTS_TIMEOUT,
) -> Response:
    req_headers: dict[str, Any] = {}

    req_headers.update(  # pyright: ignore[reportUnknownMemberType]
        headers if headers else {}
    )
    func = {
        "GET": requests.get,
        "POST": requests.post,
        "PATCH": requests.patch,
        "DELETE": requests.delete,
        "PUT": requests.put,
    }.get(method.upper(), requests.get)

    try:
        resp = func(
            url, headers=req_headers, json=payload, params=params, timeout=timeout
        )
    except Exception as exc:
        logger.exception(f"unexpected error while making request to {url} : {exc}")
        return Response(
            status_code=-1,
            success=False,
            json={},
        )

    # Skip JSON decoding on 204 No Content and empty/whitespace bodies
    # (used by /auth/test and PATCH /tasks/{id}).
    if resp.status_code == HTTPStatus.NO_CONTENT:
        return Response(status_code=resp.status_code, success=resp.ok, json={})

    try:
        body = resp.text
    except Exception as exc:
        logger.exception(f"unexpected error while reading response from {url} : {exc}")
        return Response(
            status_code=resp.status_code,
            success=False,
            json={},
        )

    if not body or not body.strip():
        return Response(status_code=resp.status_code, success=resp.ok, json={})

    try:
        json_data: Any = resp.json()
    except (JSONDecodeError, ValueError):
        logger.exception(
            f"invalid JSON response while making request to {url} : {body}"
        )
        return Response(
            status_code=resp.status_code,
            success=False,
            json={},
        )

    if not isinstance(json_data, dict):
        logger.warning(
            f"expected JSON object from {url}, got {type(json_data).__name__}: {body}"
        )
        return Response(
            status_code=resp.status_code,
            success=False,
            json={},
        )

    return Response(
        status_code=resp.status_code,
        success=resp.ok,
        json=cast(dict[str, Any], json_data),
    )
