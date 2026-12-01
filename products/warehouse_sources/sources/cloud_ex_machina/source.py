from datetime import UTC, date, datetime
from typing import Any, Optional, cast

from products.warehouse_sources.sources.cloud_ex_machina._config import CloudExMachinaSourceConfig
from products.warehouse_sources.sources.sdk import (
    NOT_DETECTABLE,
    CanonicalDescriptions,
    DataWarehouseSourceCategory,
    FieldType,
    IncrementalField,
    IncrementalFieldType,
    JSONResponseCursorPaginator,
    ReleaseStatus,
    RESTAPIConfig,
    ResumableSource,
    ResumableSourceManager,
    SourceConfig,
    SourceFieldInputConfig,
    SourceFieldInputConfigType,
    SourceInputs,
    SourceKey,
    SourceRegistry,
    SourceResponse,
    SourceSchema,
    build_endpoint_schemas,
    frozen,
    make_tracked_session,
    rest_api_resource,
    source_key,
    validate_via_probe,
)

SOURCE_KEY = "CloudExMachina"

CLOUD_EX_MACHINA_API_URL = "https://api.cloudexmachina.io/v1"
PAGE_SIZE = 200
EPOCH = "1970-01-01T00:00:00Z"

# One flat row per published cloud cost opportunity. The export sorts ascending on `updated_at`.
OPPORTUNITIES = "opportunities"
INCREMENTAL_FIELDS: dict[str, list[IncrementalField]] = {
    OPPORTUNITIES: [
        {
            "label": "updated_at",
            "type": IncrementalFieldType.DateTime,
            "field": "updated_at",
            "field_type": IncrementalFieldType.DateTime,
        }
    ]
}


CANONICAL_DESCRIPTIONS: CanonicalDescriptions = {
    OPPORTUNITIES: {
        "description": "A cloud cost opportunity that Cloud Ex Machina found and published: one resource, one change, one saving.",
        "docs_url": "https://docs.cloudexmachina.io/api",
        "columns": {
            "id": "The unique ID of the opportunity.",
            "title": "A short statement of the change that saves cost.",
            "description": "Why the resource costs more than it should, and what to change.",
            "lifecycle_stage": "The stage of the opportunity. Only a `qualified` opportunity is ready to act on.",
            "has_code_lever": "True when a repository and file paths that drive the cost are known.",
            "code_lever": "JSON array of `{repository, paths}`: the code that drives the cost.",
            "repository_url": "The URL of the main repository of the code lever.",
            "remediation_human": "The remediation plan for an engineer.",
            "remediation_agent": "The remediation plan for a coding agent.",
            "remediation_locus": "Where the fix goes, for example `code`, `console` or `contract`.",
            "action_category": "The kind of change, for example `rightsize` or `storage_class`.",
            "asset_type": "The type of the cloud resource.",
            "region": "The cloud region of the resource.",
            "cost_savings_annual": "The estimated saving per year, in `cost_currency_code`.",
            "cost_savings_monthly": "The estimated saving per month, in `cost_currency_code`.",
            "cost_current_monthly": "The current cost of the resource per month, in `cost_currency_code`.",
            "cost_currency_code": "The ISO 4217 currency code of the cost columns.",
            "effort_level": "The estimated effort of the change: `low`, `medium` or `high`.",
            "html_url": "The page of the opportunity in Cloud Ex Machina.",
            "pull_request_url": "The pull request that applies the change, when one exists.",
            "pull_request_state": "The state of that pull request, for example `open` or `merged`.",
            "updated_at": "When the opportunity last changed materially.",
        },
    }
}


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


def validate_api_key(api_key: str) -> tuple[bool, str | None]:
    _ok, status = validate_via_probe(
        lambda: make_tracked_session(redact_values=(api_key,), allow_redirects=False),
        f"{CLOUD_EX_MACHINA_API_URL}/{OPPORTUNITIES}?limit=1",
        headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
        allow_redirects=False,
    )
    if status == 200:
        return True, None
    if status in (401, 403):
        return (
            False,
            "Cloud Ex Machina didn't accept this API key. Create a new key in Cloud Ex Machina, then try again.",
        )
    if status is None:
        return False, "Couldn't reach the Cloud Ex Machina API. Try again in a few minutes."
    return False, f"The Cloud Ex Machina API returned an unexpected status code ({status}). Try again in a few minutes."


@SourceRegistry.register
class CloudExMachinaSource(ResumableSource[CloudExMachinaSourceConfig, CloudExMachinaResumeConfig]):
    codebase_detection = NOT_DETECTABLE
    api_docs_url = "https://docs.cloudexmachina.io/api"
    lists_tables_without_credentials = True

    @property
    def source_type(self) -> SourceKey:
        return source_key(SOURCE_KEY)

    @property
    def get_source_config(self) -> SourceConfig:
        return SourceConfig(
            name=self.source_type,
            category=DataWarehouseSourceCategory.FINANCE___ACCOUNTING,
            keywords=["cxm", "finops", "cloud cost"],
            label="Cloud Ex Machina",
            releaseStatus=ReleaseStatus.BETA,
            caption="""Enter your Cloud Ex Machina API key to pull your published cloud cost opportunities into the PostHog Data warehouse.

Each row is one opportunity: the resource, the savings, the effort and, when known, the code that drives the cost.""",
            iconPath="/static/warehouse-sources/cloud_ex_machina/icon.png",
            docsUrl="https://posthog.com/docs/cdp/sources/cloud-ex-machina",
            fields=cast(
                list[FieldType],
                [
                    SourceFieldInputConfig(
                        name="api_key",
                        label="API key",
                        type=SourceFieldInputConfigType.PASSWORD,
                        required=True,
                        placeholder="cxm_...",
                        secret=True,
                    ),
                ],
            ),
        )

    def get_schemas(
        self,
        config: CloudExMachinaSourceConfig,
        team_id: int,
        with_counts: bool = False,
        names: list[str] | None = None,
        force_refresh: bool = False,
        api_version: str | None = None,
    ) -> list[SourceSchema]:
        return build_endpoint_schemas([OPPORTUNITIES], INCREMENTAL_FIELDS, names)

    def get_canonical_descriptions(self) -> CanonicalDescriptions:
        return CANONICAL_DESCRIPTIONS

    def validate_credentials(
        self,
        config: CloudExMachinaSourceConfig,
        team_id: int,
        schema_name: Optional[str] = None,
        api_version: str | None = None,
    ) -> tuple[bool, str | None]:
        return validate_api_key(config.api_key)

    def get_non_retryable_errors(self) -> dict[str, str | None]:
        return {
            "401 Client Error: Unauthorized": "Cloud Ex Machina didn't accept your API key. Create a new key in Cloud Ex Machina, then reconnect the source.",
            "403 Client Error: Forbidden": "Your Cloud Ex Machina API key can't read opportunities. Create a key with read access in Cloud Ex Machina, then reconnect the source.",
        }

    def get_resumable_source_manager(self, inputs: SourceInputs) -> ResumableSourceManager[CloudExMachinaResumeConfig]:
        return ResumableSourceManager[CloudExMachinaResumeConfig](inputs, CloudExMachinaResumeConfig)

    def source_for_pipeline(
        self,
        config: CloudExMachinaSourceConfig,
        resumable_source_manager: ResumableSourceManager[CloudExMachinaResumeConfig],
        inputs: SourceInputs,
    ) -> SourceResponse:
        if inputs.schema_name != OPPORTUNITIES:
            raise ValueError(f"Unknown Cloud Ex Machina schema '{inputs.schema_name}'")

        incremental = inputs.should_use_incremental_field
        rest_config: RESTAPIConfig = {
            "client": {
                "base_url": CLOUD_EX_MACHINA_API_URL,
                "headers": {"Accept": "application/json"},
                "auth": {"type": "bearer", "token": config.api_key},
                "paginator": JSONResponseCursorPaginator(cursor_path="next_cursor", cursor_param="cursor"),
                "allow_redirects": False,
                "request_timeout": 60,
            },
            "resources": [
                {
                    "name": OPPORTUNITIES,
                    "endpoint": {
                        "path": f"/{OPPORTUNITIES}",
                        "params": {"limit": PAGE_SIZE},
                        "data_selector": "results",
                        "data_selector_required": True,
                        **(
                            {
                                "incremental": {
                                    "cursor_path": "updated_at",
                                    "start_param": "updated_after",
                                    "initial_value": EPOCH,
                                    "convert": _iso,
                                }
                            }
                            if incremental
                            else {}
                        ),
                    },
                }
            ],
        }
        resume = resumable_source_manager.load_state() if resumable_source_manager.can_resume() else None

        def save_checkpoint(state: Optional[dict[str, Any]]) -> None:
            if state and state.get("cursor"):
                resumable_source_manager.save_state(CloudExMachinaResumeConfig(cursor=state["cursor"]))

        resource = rest_api_resource(
            rest_config,
            inputs.team_id,
            inputs.job_id,
            inputs.db_incremental_field_last_value if incremental else None,
            resume_hook=save_checkpoint,
            initial_paginator_state={"cursor": resume.cursor} if resume else None,
        )
        return SourceResponse(
            name=OPPORTUNITIES,
            items=lambda: resource,
            primary_keys=["id"],
            sort_mode="asc",
        )
