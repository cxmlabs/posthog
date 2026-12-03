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
the follow-up check: the `cxm-assessment-verdict` scout reads the settled verdict of the export, else its provisional
reading, after the merge of the fix and says whether the fix held. An open pull request on the vendor side is named in the
description, so research sees that a fix is in flight.

`updated_at` also moves when a new final assessment day lands, so the version part of the idempotency key is a
hash of the emitted content: a changed opportunity returns to its report, and a new assessment day alone does not.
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
from products.signals.backend.emission._scanner import extra_from, hashed_source_id, text_or_none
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


# The one statement of how the verdict closes the check; the research guidance and the scout skill both embed it.
ASSESSMENT_VERDICT_RULE = (
    "Read the row of the warehouse table `cloudexmachina.opportunities` "
    "(`cloudexmachina.<prefix>.opportunities` when the source has a prefix) whose `id` is the `opportunity_id` "
    "of the check. The fix day is the UTC day of `window_start`; it still carries the cost before the fix. "
    "1. Settled: `final_assessment_started_on` after the fix day and `final_assessment_verdict` other than `undecided` or `unbookable`: "
    "`saving_supported` means the fix held (passed); `cost_rose` or `no_saving` means it did not hold (failed). "
    "2. Else provisional: `assessment_reading_started_on` after the fix day and `assessment_read_days` of 7 or more: "
    "`assessment_reading_verdict` `saving_supported` means passed; `cost_rose` or `no_saving` means failed; `undecided` or `unbookable` means inconclusive. "
    "Say \"provisional\" in the explanation and name `assessment_confidence` and `is_assessment_final`. "
    "3. Else inconclusive: `undecided`, `unbookable`, too few read days, no row, or no `window_start` in the brief."
)

VERIFICATION_RULE = (
    "Verification: after the fix ships, schedule one `agent` check with `skill_name` = "
    f"`{ASSESSMENT_VERDICT_SCOUT}` and `soak_hours` of {ASSESSMENT_VERDICT_MIN_SOAK_HOURS} or more, because the provisional reading needs the fix day, 7 read days and the measured read lag. "
    "Its instructions name `opportunity_id` = '{opportunity_id}' and state "
    "this rule: " + ASSESSMENT_VERDICT_RULE.replace("{", "{{").replace("}", "}}")
)

ASSESSMENT_VERDICT_SKILL_DESCRIPTION = (
    "Answers a Monitoring check on a Cloud Ex Machina opportunity: reads the settled verdict, else the provisional "
    "reading, of the opportunity export and submits passed, failed or inconclusive."
)

# `sd configure` creates the scout in project 1 from this text (`configure_project.py`).
ASSESSMENT_VERDICT_SKILL_BODY = f"""# Cloud Ex Machina assessment verdict

You answer one authored Monitoring check on a report that came from a Cloud Ex Machina cost opportunity.
You run only when PostHog dispatches a check. A scheduled run has no check: finish it at once with no output.

## Procedure

1. Read the Monitoring brief. Take the `opportunity_id` from the check instructions or probe hints, and
   take `window_start`.
2. Apply this rule:

   {ASSESSMENT_VERDICT_RULE}

3. Query with `execute-sql`. Example, with the values of the brief:

   ```sql
   SELECT final_assessment_verdict, final_assessment_started_on, final_assessment_ended_on, final_assessment_savings_monthly, assessment_reading_verdict,
          assessment_reading_started_on, assessment_read_days, assessment_confidence, is_assessment_final,
          assessment_reading_savings_monthly, resolved_at
   FROM cloudexmachina.opportunities
   WHERE id = '<opportunity_id>'
     AND deleted_at IS NULL
   LIMIT 1
   ```

4. Submit the result with `scout-monitoring-result-submit`:
   - passed: `evidence_status` = `sufficient`, `expectation_matches` = true.
   - failed: `evidence_status` = `sufficient`, `expectation_matches` = false.
   - inconclusive: `evidence_status` = `insufficient`, `expectation_matches` = null.
   - The table is missing or the query fails: `evidence_status` = `errored`, `expectation_matches` = null.
   - `evidence_refs`: one entry, as `opportunities:<opportunity_id>:<final_assessment_started_on or assessment_reading_started_on>:<verdict used>`.
   - `evidence_reason`: never blank. Name the verdict and the first day you read, or say that no row exists.
   - `explanation`: the verdict, its window or read days, the merge day, and for a provisional verdict the word "provisional" with `assessment_confidence` and `is_assessment_final`.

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
        idempotency_key=hashed_source_id(
            str(opportunity_id),
            description,
            json.dumps({key: value for key, value in extra.items() if key != "updated_at"}, sort_keys=True),
            remediation.agent if remediation else None,
        ),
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
