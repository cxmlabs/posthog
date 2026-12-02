"""Signal emitter for CloudExMachina `opportunities` (record kind: scanner_finding).

One row is one published cloud cost opportunity. Only a qualified opportunity with a named code lever
emits: without a repository, research cannot reach the code and stops at pending input. A row with
`deleted_at` set is a tombstone of an opportunity that Cloud Ex Machina withdrew, and never emits.

The description is the title and the body, word for word and never summarized. Savings, the
code location and links go to `extra`. The remediation plan of the opportunity goes to `remediation`,
which research reads as authoritative guidance. The agent guidance ends with a rule for the follow-up
check: the daily assessments of the opportunity tell whether the shipped fix held. An open pull request
on the vendor side is named in the description, so research sees that a fix is in flight.

`updated_at` moves when the opportunity, its pull request or its plan changes, so it is the version part
of the idempotency key, and a changed opportunity returns to its report.
"""

from typing import Any

from structlog import get_logger

from products.signals.backend.contracts import SignalRemediation
from products.signals.backend.emission._common import parse_json_list
from products.signals.backend.emission._scanner import extra_from, text_or_none
from products.signals.backend.emission.fetchers.data_warehouse import data_warehouse_record_fetcher
from products.signals.backend.emission.registry import SignalEmitterOutput, SignalSourceTableConfig

logger = get_logger(__name__)

SOURCE_KEY = "CloudExMachina"
SCHEMA_NAME = "opportunities"

COST_ACTIONABILITY_PROMPT = """You are a cloud cost engineer triaging cost opportunities. Given an opportunity, determine if it is actionable — a change to code, infrastructure or configuration that an engineer could make to lower the cloud cost.

An opportunity is ACTIONABLE if it describes:
- A resource to remove, stop, downsize, reconfigure or move to a cheaper option
- Infrastructure code, deployment settings or application code that causes avoidable cost
- and similar waste with a fix path

An opportunity is NOT_ACTIONABLE if it is:
- Explicitly rejected or accepted as intended cost
- Informational only, with no change to make

When in doubt, classify as ACTIONABLE.

<opportunity>
{description}
</opportunity>

Respond with exactly one word: ACTIONABLE or NOT_ACTIONABLE"""

_EXTRA_TEXT_FIELDS = (
    "repository_url",
    "html_url",
    "pull_request_url",
    "pull_request_state",
    "remediation_locus",
    "action_category",
    "asset_type",
    "region",
    "cost_savings_annual",
    "cost_savings_monthly",
    "cost_current_monthly",
    "cost_currency_code",
    "effort_level",
    "updated_at",
)

CLOUD_EX_MACHINA_FIELDS = (
    "id",
    "title",
    "description",
    "code_lever",
    "remediation_plan",
    *_EXTRA_TEXT_FIELDS,
)


# `get_data_warehouse_table_name` serves the `cloudexmachina_opportunity_assessments` table under this HogQL key.
VERIFICATION_RULE = (
    "Verification: after the fix ships, schedule one `agent` check. It reads the rows of the warehouse table "
    "`cloudexmachina.opportunity_assessments` (`cloudexmachina.<prefix>.opportunity_assessments` when the source "
    "has a prefix) where `opportunity_id` = '{opportunity_id}', latest `assessment_date` first. "
    "`verdict` = `saving_supported` means the fix held (passed). `cost_rose` means it did not hold (failed). "
    "`not_yet` or `cannot_tell` means not yet known (inconclusive)."
)


def _code_paths(raw_code_lever: Any) -> list[str]:
    """File paths of the code lever, which the warehouse stores as a JSON array of `{repository, paths}`."""
    paths: list[str] = []
    for location in parse_json_list(raw_code_lever):
        if isinstance(location, dict):
            paths.extend(str(path) for path in location.get("paths") or [] if path)
    return paths


def cloud_ex_machina_opportunity_emitter(team_id: int, record: dict[str, Any]) -> SignalEmitterOutput | None:
    try:
        opportunity_id = record["id"]
        title = record["title"]
    except KeyError as e:
        msg = f"cloud_ex_machina record missing required field {e}"
        logger.exception(msg, team_id=team_id, signals_type="data-import-signals")
        raise ValueError(msg) from e
    if not opportunity_id or not title:
        return None

    extra: dict[str, Any] = {
        **extra_from(record, _EXTRA_TEXT_FIELDS),
        "code_paths": _code_paths(record.get("code_lever")),
    }
    description = f"{title}\n{body}" if (body := text_or_none(record.get("description"))) else str(title)
    if extra["pull_request_url"] and extra["pull_request_state"] == "open":
        description += f"\n\nAn open pull request already addresses this opportunity: {extra['pull_request_url']}"

    plan = text_or_none(record.get("remediation_plan"))
    remediation: SignalRemediation | None = None
    if plan:
        agent_guidance = f"{plan}\n\n{VERIFICATION_RULE.format(opportunity_id=opportunity_id)}"
        remediation = SignalRemediation(human=plan, agent=agent_guidance)

    return SignalEmitterOutput(
        source_product="cloud_ex_machina",
        source_type="scanner_finding",
        source_id=str(opportunity_id),
        description=description,
        weight=1.0,
        extra=extra,
        remediation=remediation,
        idempotency_key=f"{opportunity_id}:{extra['updated_at']}",
    )


CLOUD_EX_MACHINA_CONFIG = SignalSourceTableConfig(
    source_product="cloud_ex_machina",
    source_type="scanner_finding",
    emitter=cloud_ex_machina_opportunity_emitter,
    record_fetcher=data_warehouse_record_fetcher,
    sync_with_source=True,
    partition_field="updated_at",
    partition_field_is_datetime_string=True,
    fields=CLOUD_EX_MACHINA_FIELDS,
    where_clause="lifecycle_stage = 'qualified' AND JSONLength(code_lever) > 0 AND deleted_at IS NULL",
    order_by="toFloat(cost_savings_annual) DESC",
    cursor_id_field="id",
    max_records=100,
    first_sync_lookback_days=30,
    actionability_prompt=COST_ACTIONABILITY_PROMPT,
)
