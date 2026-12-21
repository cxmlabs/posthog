from products.warehouse_sources.sources.sdk import CanonicalDescriptions

_DOCS = "https://docs.cloudexmachina.io"

CANONICAL_DESCRIPTIONS: CanonicalDescriptions = {
    "opportunities": {
        "description": "A cloud cost opportunity that Cloud ex Machina found and published: one resource, one change, one saving.",
        "docs_url": _DOCS,
        "columns": {
            "id": "The unique ID of the opportunity.",
            "title": "A short statement of the change that saves cost.",
            "description": "Why the resource costs more than it should, and what to change.",
            "lifecycle_stage": "The stage of the opportunity. Only a `qualified` opportunity is ready to act on.",
            "code_lever": "JSON array of `{repository, paths}`: the code that drives the cost.",
            "repository_url": "The URL of the main repository of the code lever.",
            "remediation_plan": "The remediation plan, in Markdown.",
            "remediation_locus": "Where the change lands: `cloud_config`, `application_code` or `infrastructure_code`.",
            "action_category": "The kind of change, for example `RIGHTSIZE`, `DELETE` or `SCHEDULE`.",
            "asset_type": "The type of the cloud resource.",
            "region": "The cloud region of the resource.",
            "cost_savings_annual": "The estimated saving per year, in `cost_currency_code`.",
            "cost_savings_monthly": "The estimated saving per month, in `cost_currency_code`.",
            "cost_current_monthly": "The current cost of the resource per month, in `cost_currency_code`.",
            "cost_currency_code": "The ISO 4217 currency code of the cost columns.",
            "effort_level": "The estimated effort of the change.",
            "html_url": "The page of the opportunity in Cloud ex Machina.",
            "pull_request_url": "The pull request that applies the change, when one exists.",
            "pull_request_state": "The state of that pull request, for example `open` or `merged`.",
            "final_window_verdict": (
                "The verdict of the latest completed window of final billing days after the change: "
                "`saving_supported`, `cost_rose`, `not_yet` or `cannot_tell`."
            ),
            "final_window_started_on": "The first billing day of that window, empty until a window completes.",
            "assessment_reading_verdict": (
                "The verdict of the current reading over the latest billing days, final or not: "
                "`saving_supported`, `cost_rose`, `not_yet` or `cannot_tell`."
            ),
            "assessment_first_compared_day": "The first billing day that the current reading compares, empty before any day compares.",
            "assessment_compared_days": "The number of billing days that the current reading compares, empty before any day compares.",
            "updated_at": (
                "When the opportunity, its assets, its pull request, its plan or its daily assessments last changed. "
                "Each new daily assessment changes it."
            ),
            "deleted_at": "When Cloud ex Machina withdrew the opportunity. Ignore a row that has this value.",
        },
    },
}
