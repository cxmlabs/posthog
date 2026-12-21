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
            "lifecycle_stage": (
                "The stage of the opportunity. `qualified`: ready to act on. `done` or `partially_done`: the saving held "
                "on the final bill, or a person closed it. `rejected` or `superseded`: closed with no saving. "
                "`candidate`: not reviewed yet. A cost saving shows only on the final bill, and a month of bill is final "
                "about 10 days after the month closes: `done` comes some weeks after the change. Only a `qualified` "
                "opportunity with a code lever emits a signal."
            ),
            "code_lever": "JSON array of `{repository, paths}`: the code that drives the cost.",
            "repository_url": "The URL of the main repository of the code lever.",
            "remediation_plan": "The remediation plan, in Markdown.",
            "remediation_locus": (
                "Where the change lands: `cloud_config`, `application_code` or `infrastructure_code`. Only "
                "`application_code` and `infrastructure_code` emit a signal: a `cloud_config` change lives outside "
                "the codebase."
            ),
            "cost_savings_annual": "The estimated saving per year, in `cost_currency_code`.",
            "cost_currency_code": "The ISO 4217 currency code of `cost_savings_annual`.",
            "html_url": "The page of the opportunity in Cloud ex Machina.",
            "pull_request_url": "The pull request that applies the change, when one exists.",
            "pull_request_state": "The state of that pull request, for example `open` or `merged`.",
            "updated_at": "When the opportunity last changed.",
            "deleted_at": "When Cloud ex Machina withdrew the opportunity. Ignore a row that has this value.",
        },
    },
}
