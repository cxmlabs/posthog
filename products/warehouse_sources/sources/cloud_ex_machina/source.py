import re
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

DOCS_URL = "https://docs.cloudexmachina.io"
TENANT = re.compile(r"^[a-z0-9-]+$")
ORGANIZATION_ID = re.compile(r"^[A-Za-z0-9_-]+$")
PAGE_SIZE = 200
EPOCH = "1970-01-01T00:00:00Z"

# One flat row per published cloud cost opportunity, sorted ascending on `updated_at`.
OPPORTUNITIES = "opportunities"
# One row per published opportunity and measured billing day, sorted ascending on `updated_at`.
OPPORTUNITY_ASSESSMENTS = "opportunity_assessments"
ENDPOINTS: dict[str, tuple[str, list[str]]] = {
    OPPORTUNITIES: ("/opportunities/export", ["id"]),
    OPPORTUNITY_ASSESSMENTS: ("/opportunity-assessments/export", ["opportunity_id", "assessment_date"]),
}
UPDATED_AT_FIELD: list[IncrementalField] = [
    {
        "label": "updated_at",
        "type": IncrementalFieldType.DateTime,
        "field": "updated_at",
        "field_type": IncrementalFieldType.DateTime,
    }
]
INCREMENTAL_FIELDS: dict[str, list[IncrementalField]] = dict.fromkeys(ENDPOINTS, UPDATED_AT_FIELD)


CANONICAL_DESCRIPTIONS: CanonicalDescriptions = {
    OPPORTUNITIES: {
        "description": "A cloud cost opportunity that Cloud Ex Machina found and published: one resource, one change, one saving.",
        "docs_url": DOCS_URL,
        "columns": {
            "id": "The unique ID of the opportunity.",
            "title": "A short statement of the change that saves cost.",
            "description": "Why the resource costs more than it should, and what to change.",
            "lifecycle_stage": "The stage of the opportunity. Only a `qualified` opportunity is ready to act on.",
            "code_lever": "JSON array of `{repository, paths}`: the code that drives the cost.",
            "repository_url": "The URL of the main repository of the code lever.",
            "repository_namespace": "The owner and name of that repository.",
            "remediation_plan": "The remediation plan, in Markdown.",
            "change_contract": (
                "JSON object of `{members, unchanged_siblings, exclusions, target_predicate, expected_plan}`: the "
                "Scope members to change, the Assets of the same type to leave unchanged, and the IaC plan the change "
                "must produce. Empty when the opportunity has no population rule."
            ),
            "remediation_locus": "Where the change lands: `cloud_config`, `application_code` or `infrastructure_code`.",
            "action_category": "The kind of change, for example `RIGHTSIZE`, `DELETE` or `SCHEDULE`.",
            "asset_type": "The type of the cloud resource.",
            "region": "The cloud region of the resource.",
            "cloud_provider_id": "The cloud provider of the resource.",
            "cost_savings_annual": "The estimated saving per year, in `cost_currency_code`.",
            "cost_savings_monthly": "The estimated saving per month, in `cost_currency_code`.",
            "cost_current_monthly": "The current cost of the resource per month, in `cost_currency_code`.",
            "cost_currency_code": "The ISO 4217 currency code of the cost columns.",
            "effort_level": "The estimated effort of the change.",
            "priority_indicator": "The priority of the opportunity.",
            "html_url": "The page of the opportunity in Cloud Ex Machina.",
            "pull_request_url": "The pull request that applies the change, when one exists.",
            "pull_request_state": "The state of that pull request, for example `open` or `merged`.",
            "pull_request_merged_at": "When that pull request merged, empty until it merges.",
            "final_assessment_verdict": "The settled verdict of the latest completed window of final assessment days: `saving_supported`, `cost_rose`, `no_saving`, `undecided` or `unbookable`.",
            "final_assessment_started_on": "The first day of that window. Empty when the verdict is undecided for lack of a window.",
            "final_assessment_ended_on": "The last day of that window.",
            "assessment_reading_verdict": "The provisional verdict of the reading the ledger books: `saving_supported`, `cost_rose`, `no_saving`, `undecided` or `unbookable`.",
            "assessment_reading_started_on": "The first assessed day of the reading whose row decides: a figure day or a flat-bill day.",
            "assessment_read_days": "The count of deciding days of the reading. A flat bill from day one counts.",
            "assessment_confidence": "The weakest assessment confidence of the reading: `high`, `medium` or `low`.",
            "is_assessment_final": "True when every day of the reading is final.",
            "final_assessment_savings_monthly": "The mean monthly measured saving over the final window, in `cost_currency_code`.",
            "assessment_reading_savings_monthly": "The monthly figure of the reading, in `cost_currency_code` (the settled figure when one exists). Negative for `cost_rose`, 0 for `no_saving`, empty for `undecided`.",
            "resolved_at": "When Cloud Ex Machina counted the saving of the opportunity as captured. Empty until then.",
            "qualified_at": "When the opportunity became ready to act on.",
            "published_at": "When Cloud Ex Machina published the opportunity.",
            "updated_at": "When the opportunity, its code lever, its pull request, its plan or its final assessment days last changed.",
            "deleted_at": "When Cloud Ex Machina withdrew the opportunity. A row with this value is a tombstone: ignore it.",
        },
    },
    OPPORTUNITY_ASSESSMENTS: {
        "description": "The measured saving of one published Cloud Ex Machina opportunity on one billing day.",
        "docs_url": DOCS_URL,
        "columns": {
            "opportunity_id": "The UUID of the opportunity.",
            "assessment_date": "The date of the measured billing day.",
            "verdict": "The verdict of the day: `saving_supported`, `cost_rose`, `not_yet` or `cannot_tell`.",
            "cannot_tell_reason": "Why the verdict is `cannot_tell`, empty otherwise.",
            "baseline_cost_amount": "The cost of the resource before the change, in `cost_currency_code`.",
            "observed_cost_amount": "The cost of the resource on the billing day, in `cost_currency_code`.",
            "measured_saving_amount": "The baseline cost minus the observed cost, in `cost_currency_code`.",
            "cost_currency_code": "The ISO 4217 currency code of the cost columns.",
            "measurement_mode": "How Cloud Ex Machina measured the saving.",
            "assessment_confidence": "The confidence of the measurement.",
            "is_assessment_final": "True when later billing data cannot change the row.",
            "computed_at": "When Cloud Ex Machina computed the figures.",
            "updated_at": "The later of `computed_at` and the publication time of the opportunity. The export orders and pages on it.",
        },
    },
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


def api_url(config: CloudExMachinaSourceConfig) -> str:
    tenant, organization_id = config.tenant.strip().lower(), config.organization_id.strip()
    if not TENANT.match(tenant) or not ORGANIZATION_ID.match(organization_id):
        raise ValueError("The Cloud Ex Machina tenant or organization ID is not valid")
    return f"https://api.{tenant}.cloudexmachina.io/v1/{organization_id}/acxm"


def validate_api_key(config: CloudExMachinaSourceConfig) -> tuple[bool, str | None]:
    try:
        base_url = api_url(config)
    except ValueError:
        return False, "Enter the tenant and the organization ID from your Cloud Ex Machina page address."
    _ok, status = validate_via_probe(
        lambda: make_tracked_session(redact_values=(config.api_key,), allow_redirects=False),
        f"{base_url}/opportunities/export?limit=1",
        headers={"X-API-Key": config.api_key, "Accept": "application/json"},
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


@SourceRegistry.register
class CloudExMachinaSource(ResumableSource[CloudExMachinaSourceConfig, CloudExMachinaResumeConfig]):
    codebase_detection = NOT_DETECTABLE
    api_docs_url = DOCS_URL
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
            label="Cloud ex Machina",
            releaseStatus=ReleaseStatus.BETA,
            caption="""Enter your Cloud Ex Machina tenant, organization ID and API key to pull your published cloud cost opportunities into the PostHog Data warehouse.

Your Cloud Ex Machina page address holds the tenant and the organization ID: `https://<tenant>.cloudexmachina.io/<organization ID>/...`.

The `opportunities` table holds one row per opportunity: the resource, the savings, the effort and, when known, the code that drives the cost. The `opportunity_assessments` table holds one row per opportunity and billing day.""",
            iconPath="/static/warehouse-sources/cloud_ex_machina/icon.png",
            docsUrl="https://posthog.com/docs/cdp/sources/cloud-ex-machina",
            fields=cast(
                list[FieldType],
                [
                    SourceFieldInputConfig(
                        name="tenant",
                        label="Tenant",
                        type=SourceFieldInputConfigType.TEXT,
                        required=True,
                        placeholder="acme",
                        secret=False,
                    ),
                    SourceFieldInputConfig(
                        name="organization_id",
                        label="Organization ID",
                        type=SourceFieldInputConfigType.TEXT,
                        required=True,
                        placeholder="acme-prod",
                        secret=False,
                    ),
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
        return build_endpoint_schemas(list(ENDPOINTS), INCREMENTAL_FIELDS, names)

    def get_canonical_descriptions(self) -> CanonicalDescriptions:
        return CANONICAL_DESCRIPTIONS

    def validate_credentials(
        self,
        config: CloudExMachinaSourceConfig,
        team_id: int,
        schema_name: Optional[str] = None,
        api_version: str | None = None,
    ) -> tuple[bool, str | None]:
        return validate_api_key(config)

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
        if inputs.schema_name not in ENDPOINTS:
            raise ValueError(f"Unknown Cloud Ex Machina schema '{inputs.schema_name}'")
        path, primary_keys = ENDPOINTS[inputs.schema_name]

        incremental = inputs.should_use_incremental_field
        rest_config: RESTAPIConfig = {
            "client": {
                "base_url": api_url(config),
                "headers": {"Accept": "application/json"},
                "auth": {"type": "api_key", "name": "X-API-Key", "api_key": config.api_key, "location": "header"},
                "paginator": JSONResponseCursorPaginator(cursor_path="next_cursor", cursor_param="cursor"),
                "allow_redirects": False,
                "request_timeout": 60,
            },
            "resources": [
                {
                    "name": inputs.schema_name,
                    "endpoint": {
                        "path": path,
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
            name=inputs.schema_name,
            items=lambda: resource,
            primary_keys=primary_keys,
            sort_mode="asc",
        )
