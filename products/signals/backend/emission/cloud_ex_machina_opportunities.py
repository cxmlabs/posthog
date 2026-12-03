"""Signal emitter for CloudExMachina `opportunities` (record kind: scanner_finding).

One row is one published cloud cost opportunity. Only a qualified opportunity with a named code lever
emits: without a repository, research cannot reach the code and stops at pending input. A row with
`deleted_at` set is a tombstone of an opportunity that Cloud Ex Machina withdrew, and never emits.

The description is the title and the body, word for word and never summarized. Savings, the
code lever and links go to `extra`. The code lever keeps each repository with its paths, so repository
selection can default to it (`source_repository.py`). The remediation plan of the opportunity goes to
`remediation`, which research reads as authoritative guidance. The change contract of the opportunity
(its Scope members, the unchanged siblings and the expected IaC plan) follows the plan in the agent guidance,
so the agent that edits the code changes only the members. The agent guidance ends with a rule for
the follow-up check: the `cxm-assessment-verdict` scout reads the daily assessments that follow the merge
of the fix and says whether the fix held. An open pull request on the vendor side is named in the
description, so research sees that a fix is in flight.

`updated_at` moves when the opportunity, its pull request or its plan changes, so it is the version part
of the idempotency key, and a changed opportunity returns to its report.
"""

import json
from typing import Any

from structlog import get_logger

from products.signals.backend.contracts import (
    ASSESSMENT_VERDICT_MIN_SOAK_HOURS,
    ASSESSMENT_VERDICT_SCOUT,
    CloudExMachinaChangeContract,
    CloudExMachinaContractAsset,
    SignalRemediation,
)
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
    "change_contract",
    *_EXTRA_TEXT_FIELDS,
)


# The one statement of how the assessments settle the check. The research guidance and the scout skill both
# embed it. `get_data_warehouse_table_name` serves the `cloudexmachina_opportunity_assessments` table under
# this HogQL key. `window_start` is the `monitoring_started_at` of the report: the latest `merged_at` of its
# merged implementation pull requests, or the start of Monitoring for a manual entry (`build_monitoring_run_note`).
ASSESSMENT_VERDICT_RULE = (
    "Read the rows of the warehouse table `cloudexmachina.opportunity_assessments` "
    "(`cloudexmachina.<prefix>.opportunity_assessments` when the source has a prefix) for the `opportunity_id` "
    "of the check. Keep only the rows whose `assessment_date` is after the UTC day of `window_start` and not after "
    "the UTC day of `window_end`. `window_start` is the merge time of the report's fix pull request in the Monitoring "
    "brief: an earlier row cannot show the effect of the fix, and a later row is outside the Monitoring window. "
    "Take the kept row with the latest `assessment_date`. "
    "`verdict` = `saving_supported` means the fix held (passed). `cost_rose` means it did not hold (failed). "
    "`not_yet` or `cannot_tell` means not yet known (inconclusive). "
    "No kept row, or no `window_start` in the brief, also means inconclusive."
)

VERIFICATION_RULE = (
    "Verification: after the fix ships, schedule one `agent` check with `skill_name` = "
    f"`{ASSESSMENT_VERDICT_SCOUT}` and `soak_hours` of {ASSESSMENT_VERDICT_MIN_SOAK_HOURS} or more, because the assessments are daily. "
    "Its instructions name `opportunity_id` = '{opportunity_id}' and state "
    "this rule: " + ASSESSMENT_VERDICT_RULE.replace("{", "{{").replace("}", "}}")
)

ASSESSMENT_VERDICT_SKILL_DESCRIPTION = (
    "Answers a Monitoring check on a Cloud Ex Machina opportunity: reads the daily assessments that follow the "
    "merge of the fix and submits passed, failed or inconclusive."
)

# `sd configure` creates the scout in project 1 from this text (`configure_project.py`).
ASSESSMENT_VERDICT_SKILL_BODY = f"""# Cloud Ex Machina assessment verdict

You answer one authored Monitoring check on a report that came from a Cloud Ex Machina cost opportunity.
You run only when PostHog dispatches a check. A scheduled run has no check: finish it at once with no output.

## Procedure

1. Read the Monitoring brief. Take the `opportunity_id` from the check instructions or probe hints, and
   take `window_start` and `window_end`.
2. Apply this rule:

   {ASSESSMENT_VERDICT_RULE}

3. Query with `execute-sql`. Example, with the values of the brief:

   ```sql
   SELECT assessment_date, verdict, cannot_tell_reason, measured_saving_amount, cost_currency_code,
          assessment_confidence, is_assessment_final
   FROM cloudexmachina.opportunity_assessments
   WHERE opportunity_id = '<opportunity_id>'
     AND toDate(assessment_date) > toDate(toTimeZone(parseDateTimeBestEffort('<window_start>'), 'UTC'))
     AND toDate(assessment_date) <= toDate(toTimeZone(parseDateTimeBestEffort('<window_end>'), 'UTC'))
   ORDER BY assessment_date DESC
   LIMIT 30
   ```

4. Submit the result with `scout-monitoring-result-submit`:
   - passed: `evidence_status` = `sufficient`, `expectation_matches` = true.
   - failed: `evidence_status` = `sufficient`, `expectation_matches` = false.
   - inconclusive: `evidence_status` = `insufficient`, `expectation_matches` = null.
   - The table is missing or the query fails: `evidence_status` = `errored`, `expectation_matches` = null.
   - `evidence_refs`: one entry per row you used, as `opportunity_assessments:<opportunity_id>:<assessment_date>:<verdict>`.
   - `evidence_reason`: never blank. Name the kept row and its verdict, or why no row was kept.
   - `explanation`: the verdict of the latest kept row, its date, the merge day, and the number of kept rows.

Do not emit a report or a signal. Do not change the report.
"""


def _code_lever(raw_code_lever: Any) -> list[dict[str, Any]]:
    """The `{repository, paths}` locations of the code lever, with the repository lowercased as `owner/name`."""
    lever: list[dict[str, Any]] = []
    for location in parse_json_list(raw_code_lever):
        if isinstance(location, dict) and (repository := text_or_none(location.get("repository"))):
            lever.append(
                {"repository": repository.lower(), "paths": [str(path) for path in location.get("paths") or [] if path]}
            )
    return lever


def _change_contract(raw_change_contract: Any) -> CloudExMachinaChangeContract | None:
    """The change contract of the row, or None when the opportunity has no population rule. A malformed value raises."""
    if isinstance(raw_change_contract, str):
        raw_change_contract = json.loads(raw_change_contract) if text_or_none(raw_change_contract) else None
    if raw_change_contract is None:
        return None
    return CloudExMachinaChangeContract.model_validate(raw_change_contract)


def _contract_asset_line(asset: CloudExMachinaContractAsset) -> str:
    parent = f" in `{asset.parent_name}`" if asset.parent_name else ""
    region = f", region `{asset.region}`" if asset.region else ""
    return f"  - {asset.asset_type} `{asset.name}`{parent}, account `{asset.account_id}`{region}"


def _render_change_contract(contract: CloudExMachinaChangeContract) -> str:
    expected = contract.expected_plan
    lines = ["Change contract:", "- Change only these members:"]
    lines += [_contract_asset_line(asset) for asset in contract.members] or ["  - none"]
    lines.append("- Keep these siblings unchanged. The change must not reach them, also not through a shared default:")
    lines += [_contract_asset_line(asset) for asset in contract.unchanged_siblings] or ["  - none"]
    if contract.exclusions:
        lines.append("- These exclusions stay out of the change:")
        lines += [
            f"  - `{exclusion.predicate}`" + (f": {exclusion.reason}" if exclusion.reason else "")
            for exclusion in contract.exclusions
        ]
    if contract.target_predicate:
        target = json.dumps(contract.target_predicate, sort_keys=True)
        lines.append(f"- The billing target state after the change: `{target}`")
    lines += [
        f"- The IaC plan must update each member in place (`member_action` = `{expected.member_action}`), "
        f"change no sibling (`sibling_action` = `{expected.sibling_action}`), "
        f"and show {expected.destroy_count} to destroy and {expected.replace_count} to replace.",
        "- Read the plan before you end the turn. A red plan, or a plan with empty output, is a problem to report, "
        "never a pass.",
    ]
    return "\n".join(lines)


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

    contract = _change_contract(record.get("change_contract"))
    extra: dict[str, Any] = {
        **extra_from(record, _EXTRA_TEXT_FIELDS),
        "code_lever": _code_lever(record.get("code_lever")),
        "change_contract": contract.model_dump() if contract else None,
    }
    description = f"{title}\n{body}" if (body := text_or_none(record.get("description"))) else str(title)
    if extra["pull_request_url"] and extra["pull_request_state"] == "open":
        description += f"\n\nAn open pull request already addresses this opportunity: {extra['pull_request_url']}"

    plan = text_or_none(record.get("remediation_plan"))
    remediation: SignalRemediation | None = None
    contract_block = _render_change_contract(contract) if contract else None
    if plan or contract_block:
        verification = VERIFICATION_RULE.format(opportunity_id=opportunity_id)
        agent_guidance = "\n\n".join(part for part in (plan, contract_block, verification) if part)
        remediation = SignalRemediation(human=plan or contract_block or "", agent=agent_guidance)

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
