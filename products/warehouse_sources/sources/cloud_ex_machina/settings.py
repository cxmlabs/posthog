from products.warehouse_sources.sources.sdk import IncrementalField, incremental_field

PAGE_SIZE = 200
EPOCH = "1970-01-01T00:00:00Z"

# One flat row per published cloud cost opportunity, sorted ascending on `updated_at`.
OPPORTUNITIES = "opportunities"
# One row per published opportunity and measured billing day, sorted ascending on `updated_at`.
OPPORTUNITY_ASSESSMENTS = "opportunity_assessments"

# Table name to export path, primary keys and date partition key.
# `opportunities` has no date that stays the same: an opportunity that is published again gets a new `published_at`.
# The merge matches on the primary key and the partition, so a changed date would leave two rows for one opportunity.
CLOUD_EX_MACHINA_ENDPOINTS: dict[str, tuple[str, list[str], str | None]] = {
    OPPORTUNITIES: ("/opportunities/export", ["id"], None),
    OPPORTUNITY_ASSESSMENTS: (
        "/opportunity-assessments/export",
        ["opportunity_id", "assessment_date"],
        "assessment_date",
    ),
}

ENDPOINTS = tuple(CLOUD_EX_MACHINA_ENDPOINTS)

INCREMENTAL_FIELDS: dict[str, list[IncrementalField]] = dict.fromkeys(ENDPOINTS, [incremental_field("updated_at")])
