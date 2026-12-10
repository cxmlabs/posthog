import re
from datetime import UTC, date, datetime
from typing import Any, Optional

from products.warehouse_sources.sources.cloud_ex_machina._config import CloudExMachinaSourceConfig
from products.warehouse_sources.sources.cloud_ex_machina.settings import CLOUD_EX_MACHINA_ENDPOINTS, EPOCH, PAGE_SIZE
from products.warehouse_sources.sources.sdk import (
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

TENANT = re.compile(r"^[a-z0-9-]+$")
ORGANIZATION_ID = re.compile(r"^[A-Za-z0-9_-]+$")
API_KEY_HEADER = "X-API-Key"
REQUEST_TIMEOUT_SECONDS = 60


@frozen
class CloudExMachinaResumeConfig:
    cursor: str


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        value = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        return value.strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, date):
        return f"{value.isoformat()}T00:00:00Z"
    return str(value)


def api_url(config: CloudExMachinaSourceConfig) -> str:
    tenant, organization_id = config.tenant.strip().lower(), config.organization_id.strip()
    # The tenant becomes a host name, so it must not leave the Cloud Ex Machina domain.
    if not TENANT.match(tenant) or not ORGANIZATION_ID.match(organization_id):
        raise ValueError("The Cloud Ex Machina tenant or organization ID is not valid")
    return f"https://api.{tenant}.cloudexmachina.io/v1/{organization_id}/acxm"


def cloud_ex_machina_source(
    config: CloudExMachinaSourceConfig,
    endpoint: str,
    team_id: int,
    job_id: str,
    resumable_source_manager: ResumableSourceManager[CloudExMachinaResumeConfig],
    db_incremental_field_last_value: Optional[Any],
    should_use_incremental_field: bool,
) -> SourceResponse:
    if endpoint not in CLOUD_EX_MACHINA_ENDPOINTS:
        raise ValueError(f"Unknown Cloud Ex Machina schema '{endpoint}'")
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
            "base_url": api_url(config),
            "headers": {"Accept": "application/json"},
            "auth": {"type": "api_key", "name": API_KEY_HEADER, "api_key": config.api_key, "location": "header"},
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


def validate_credentials(config: CloudExMachinaSourceConfig) -> tuple[bool, str | None]:
    try:
        base_url = api_url(config)
    except ValueError:
        return False, "Enter the tenant and the organization ID from your Cloud Ex Machina page address."
    _ok, status = validate_via_probe(
        lambda: make_tracked_session(redact_values=(config.api_key,), allow_redirects=False, capture=False),
        f"{base_url}/opportunities/export?limit=1",
        headers={API_KEY_HEADER: config.api_key, "Accept": "application/json"},
        # The key rides in a custom header, which requests does not strip on a redirect.
        allow_redirects=False,
    )
    if status == 200:
        return True, None
    if status in (401, 403):
        return (
            False,
            "Cloud Ex Machina didn't accept this API key. Create a new key in Cloud Ex Machina, then try again.",
        )
    if status == 404:
        return False, "Cloud Ex Machina doesn't know this tenant or organization ID. Check both, then try again."
    if status is None:
        return False, "Couldn't reach the Cloud Ex Machina API. Check the tenant, then try again in a few minutes."
    return False, f"The Cloud Ex Machina API returned an unexpected status code ({status}). Try again in a few minutes."
