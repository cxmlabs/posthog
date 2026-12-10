from products.warehouse_sources.sources.sdk import IncrementalField, IncrementalFieldType

PAGE_SIZE = 200
EPOCH = "1970-01-01T00:00:00Z"

# One flat row per published cloud cost opportunity, sorted ascending on `updated_at`.
OPPORTUNITIES = "opportunities"
# One row per published opportunity and measured billing day, sorted ascending on `updated_at`.
OPPORTUNITY_ASSESSMENTS = "opportunity_assessments"

# Table name to export path, primary keys and a partition key that never changes once the row exists.
CLOUD_EX_MACHINA_ENDPOINTS: dict[str, tuple[str, list[str], str]] = {
    OPPORTUNITIES: ("/opportunities/export", ["id"], "published_at"),
    OPPORTUNITY_ASSESSMENTS: (
        "/opportunity-assessments/export",
        ["opportunity_id", "assessment_date"],
        "assessment_date",
    ),
}

ENDPOINTS = tuple(CLOUD_EX_MACHINA_ENDPOINTS)

UPDATED_AT_FIELD: list[IncrementalField] = [
    {
        "label": "updated_at",
        "type": IncrementalFieldType.DateTime,
        "field": "updated_at",
        "field_type": IncrementalFieldType.DateTime,
    }
]

INCREMENTAL_FIELDS: dict[str, list[IncrementalField]] = dict.fromkeys(ENDPOINTS, UPDATED_AT_FIELD)
