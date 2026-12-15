from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any, Optional

from requests import PreparedRequest

from products.warehouse_sources.sources.cloud_ex_machina.settings import CLOUD_EX_MACHINA_ENDPOINTS, EPOCH, PAGE_SIZE
from products.warehouse_sources.sources.sdk import (
    BearerTokenAuth,
    Endpoint,
    EndpointResource,
    JSONResponseCursorPaginator,
    RESTAPIConfig,
    ResumableSourceManager,
    SourceResponse,
    frozen,
    make_tracked_session,
    rest_api_resource,
    validate_via_probe,
)

REQUEST_TIMEOUT_SECONDS = 60


@frozen
class CloudExMachinaResumeConfig:
    cursor: str


class RefreshedBearerAuth(BearerTokenAuth):
    """Asks for the token before each request, because a long sync can outlive one access token."""

    def __init__(self, access_token: str, get_access_token: Callable[[], str]) -> None:
        super().__init__(access_token)
        self.get_access_token = get_access_token

    def __call__(self, request: PreparedRequest) -> PreparedRequest:
        self.token = self.get_access_token()
        return super().__call__(request)


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        value = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        return value.strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, date):
        return f"{value.isoformat()}T00:00:00Z"
    return str(value)


def cloud_ex_machina_source(
    access_token: str,
    get_access_token: Callable[[], str],
    api_url: str,
    endpoint: str,
    team_id: int,
    job_id: str,
    resumable_source_manager: ResumableSourceManager[CloudExMachinaResumeConfig],
    db_incremental_field_last_value: Optional[Any],
    should_use_incremental_field: bool,
) -> SourceResponse:
    if endpoint not in CLOUD_EX_MACHINA_ENDPOINTS:
        raise ValueError(f"Unknown Cloud ex Machina schema '{endpoint}'")
    path, primary_keys, partition_key = CLOUD_EX_MACHINA_ENDPOINTS[endpoint]

    endpoint_config: Endpoint = {
        "path": path,
        "params": {"limit": PAGE_SIZE},
        "data_selector": "results",
        "data_selector_required": True,
    }
    if should_use_incremental_field:
        endpoint_config["incremental"] = {
            "cursor_path": "updated_at",
            "start_param": "updated_after",
            "initial_value": EPOCH,
            "convert": _iso,
        }
    resource_config: EndpointResource = {"name": endpoint, "endpoint": endpoint_config}
    rest_config: RESTAPIConfig = {
        "client": {
            "base_url": f"{api_url}/acxm",
            "headers": {"Accept": "application/json"},
            "auth": RefreshedBearerAuth(access_token, get_access_token),
            "paginator": JSONResponseCursorPaginator(
                cursor_path="next_cursor", cursor_param="cursor", raise_on_repeated_cursor=True
            ),
            "allow_redirects": False,
            "request_timeout": REQUEST_TIMEOUT_SECONDS,
            # Rows hold cost figures and free-text plans; keep them out of diagnostic samples.
            "capture": False,
        },
        "resources": [resource_config],
    }
    resume = resumable_source_manager.load_state() if resumable_source_manager.can_resume() else None

    def save_checkpoint(state: Optional[dict[str, Any]]) -> None:
        if state and state.get("cursor"):
            resumable_source_manager.save_state(CloudExMachinaResumeConfig(cursor=state["cursor"]))

    resource = rest_api_resource(
        rest_config,
        team_id,
        job_id,
        db_incremental_field_last_value if should_use_incremental_field else None,
        resume_hook=save_checkpoint,
        initial_paginator_state={"cursor": resume.cursor} if resume else None,
    )
    return SourceResponse(
        name=endpoint,
        items=lambda: resource,
        primary_keys=primary_keys,
        sort_mode="asc",
        partition_count=1,
        partition_size=1,
        partition_mode="datetime",
        partition_format="month",
        partition_keys=[partition_key],
    )


def validate_credentials(access_token: str, api_url: str) -> tuple[bool, str | None]:
    _ok, status = validate_via_probe(
        lambda: make_tracked_session(redact_values=(access_token,), allow_redirects=False, capture=False),
        f"{api_url}/acxm/opportunities/export?limit=1",
        headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        allow_redirects=False,
    )
    if status == 200:
        return True, None
    if status in (401, 403):
        return False, "Cloud ex Machina didn't accept this connection. Please reconnect your Cloud ex Machina account."
    if status == 404:
        return False, "Cloud ex Machina doesn't know this organization. Please reconnect your Cloud ex Machina account."
    if status is None:
        return False, "Couldn't reach the Cloud ex Machina API. Try again in a few minutes."
    return False, f"The Cloud ex Machina API returned an unexpected status code ({status}). Try again in a few minutes."
