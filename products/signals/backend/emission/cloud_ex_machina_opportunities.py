"""Signal emitter for Cloud ex Machina `opportunities` (record kind: scanner_finding).

One row is one published cloud cost opportunity. Only a qualified opportunity with a named code lever
emits: without a repository, research cannot reach the code. A row with `deleted_at` set is a tombstone
of an opportunity that Cloud ex Machina withdrew, and never emits.

The description is the title and the body, word for word and never summarized. Savings, the code lever
and links go to `extra`. The remediation plan goes to `remediation`, word for word, and the agent guidance
always ends with the verification rule: one follow-up check reads the Cloud ex Machina verdict of the
opportunity after the merge of the fix. An open pull request on the vendor side is named in the description, so
research sees that a fix is in flight.

The version part of the idempotency key is a hash of the emitted material, so a changed opportunity
returns to its report, and the daily move of `updated_at` alone does not.
"""

import json
import hashlib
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
)

CLOUD_EX_MACHINA_FIELDS = ("id", "title", "description", "code_lever", "remediation_plan", *_EXTRA_TEXT_FIELDS)

# Research copies this text into the instructions of an `agent` check and sets its soak from it. The check
# runs with `execute-sql` (HogQL), and the Monitoring window starts at the merge of the fix pull request.
VERIFICATION_RULE = (
    "Verification: after the fix merges, schedule one `agent` check. Set `soak_hours` to 240 and set no "
    "`run_interval_minutes`: the check evaluates once, 240 hours after the merge, because the reading needs "
    "the fix day, 7 read days and a 2-day read lag. "
    "Its instructions name `opportunity_id` = '{opportunity_id}' and state this rule. "
    "With `execute-sql` (HogQL), read the row of the warehouse table `cloudexmachina.opportunities` "
    "(`cloudexmachina.<prefix>.opportunities` when the source has a prefix) whose `id` is that `opportunity_id`. "
    "The merge day is the UTC day of the merge. "
    "1. If `final_window_verdict` is `saving_supported` or `cost_rose` and `final_window_started_on` is after "
    "the merge day, use `final_window_verdict`. "
    "2. Else, if `assessment_first_compared_day` is after the merge day and `assessment_compared_days` is 7 or "
    "more, use `assessment_reading_verdict`. "
    "3. Else the result is inconclusive. "
    "The verdict used decides the result: `saving_supported` means passed, `cost_rose` means failed, any other "
    "value means inconclusive. No row also means inconclusive."
)


def _code_lever(raw_code_lever: Any) -> list[dict[str, Any]]:
    """The `{repository, paths}` locations of the code lever, with the repository lowercased as `owner/name`."""
    lever: list[dict[str, Any]] = []
    for location in parse_json_list(raw_code_lever):
        if isinstance(location, dict) and (repository := text_or_none(location.get("repository"))):
            lever.append(
                {"repository": repository.lower(), "paths": [str(path) for path in location.get("paths") or [] if path]}
            )
    return lever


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
        "code_lever": _code_lever(record.get("code_lever")),
    }
    description = f"{title}\n{body}" if (body := text_or_none(record.get("description"))) else str(title)
    if extra["pull_request_url"] and extra["pull_request_state"] == "open":
        description += f"\n\nAn open pull request already addresses this opportunity: {extra['pull_request_url']}"

    plan = text_or_none(record.get("remediation_plan"))
    verification = VERIFICATION_RULE.format(opportunity_id=opportunity_id)
    remediation = SignalRemediation(human=plan or "", agent="\n\n".join(part for part in (plan, verification) if part))

    material_version = hashlib.sha256(
        json.dumps(
            {
                "title": title,
                "description": record.get("description"),
                "remediation_plan": plan,
                "code_lever": extra["code_lever"],
                "pull_request_url": extra["pull_request_url"],
                "pull_request_state": extra["pull_request_state"],
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()

    return SignalEmitterOutput(
        source_product="cloud_ex_machina",
        source_type="scanner_finding",
        source_id=str(opportunity_id),
        description=description,
        weight=1.0,
        extra=extra,
        remediation=remediation,
        idempotency_key=f"{opportunity_id}:{material_version}",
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
    max_records=200,
    actionability_prompt=COST_ACTIONABILITY_PROMPT,
)
