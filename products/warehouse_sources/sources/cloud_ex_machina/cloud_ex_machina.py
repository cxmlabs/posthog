from collections.abc import Callable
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
    format_datetime,
    frozen,
    make_tracked_session,
    probe_status_message,
    rest_api_resource,
    schema_for_resource,
    unreachable_vendor_message,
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
    path, primary_keys, partition_key = schema_for_resource(CLOUD_EX_MACHINA_ENDPOINTS, endpoint)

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
            "convert": format_datetime,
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
    resume = None
    if should_use_incremental_field and resumable_source_manager.can_resume():
        resume = resumable_source_manager.load_state()

    def save_checkpoint(state: Optional[dict[str, Any]]) -> None:
        if state and state.get("cursor"):
            resumable_source_manager.save_state(CloudExMachinaResumeConfig(cursor=state["cursor"]))

    resource = rest_api_resource(
        rest_config,
        team_id,
        job_id,
        db_incremental_field_last_value if should_use_incremental_field else None,
        resume_hook=save_checkpoint if should_use_incremental_field else None,
        initial_paginator_state={"cursor": resume.cursor} if resume else None,
    )
    if not should_use_incremental_field:
        # A row that changes during the walk moves past the cursor, so a later page returns it again.
        # Only incremental writes merge on the primary key, so a full refresh would store both rows.
        # A resumed run would not know the rows it already read, so a full refresh always starts over.
        seen: set[tuple[Any, ...]] = set()

        def first_sighting(row: dict[str, Any]) -> bool:
            key = tuple(row[column] for column in primary_keys)
            if key in seen:
                return False
            seen.add(key)
            return True

        resource.add_filter(first_sighting)
    return SourceResponse(
        name=endpoint,
        items=lambda: resource,
        primary_keys=primary_keys,
        sort_mode="asc" if should_use_incremental_field else None,
        partition_count=1,
        partition_size=1,
        partition_mode="datetime" if partition_key else None,
        partition_format="month" if partition_key else None,
        partition_keys=[partition_key] if partition_key else None,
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
        return False, unreachable_vendor_message("Cloud ex Machina")
    return False, probe_status_message("Cloud ex Machina", status) or (
        f"The Cloud ex Machina API returned an unexpected status code ({status}). Try again in a few minutes."
    )
