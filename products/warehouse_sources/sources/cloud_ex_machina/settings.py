from products.warehouse_sources.sources.sdk import IncrementalField, incremental_field

PAGE_SIZE = 200
EPOCH = "1970-01-01T00:00:00Z"

# One flat row per published cloud cost opportunity, sorted ascending on `updated_at`.
OPPORTUNITIES = "opportunities"

# Table name to export path and primary keys.
# No partition key: no date of an opportunity stays the same, and the merge matches on the partition too,
# so a changed date would leave two rows for one opportunity.
CLOUD_EX_MACHINA_ENDPOINTS: dict[str, tuple[str, list[str]]] = {
    OPPORTUNITIES: ("/opportunities/export", ["id"]),
}

ENDPOINTS = tuple(CLOUD_EX_MACHINA_ENDPOINTS)

INCREMENTAL_FIELDS: dict[str, list[IncrementalField]] = dict.fromkeys(ENDPOINTS, [incremental_field("updated_at")])

# The columns the sync keeps. The export sends more; a column joins this list when a reader needs it.
OPPORTUNITY_COLUMNS = (
    "id",
    "title",
    "description",
    "lifecycle_stage",
    "code_lever",
    "repository_url",
    "remediation_plan",
    "remediation_locus",
    "action_category",
    "asset_type",
    "region",
    "cost_savings_annual",
    "cost_savings_monthly",
    "cost_current_monthly",
    "cost_currency_code",
    "effort_level",
    "html_url",
    "pull_request_url",
    "pull_request_state",
    "final_window_verdict",
    "final_window_started_on",
    "assessment_reading_verdict",
    "assessment_first_compared_day",
    "assessment_compared_days",
    "updated_at",
    "deleted_at",
)
