"""Signal emitter for CloudExMachina `opportunities` (record kind: scanner_finding).

One row is one published cloud cost opportunity. Only a qualified opportunity with a named code lever
emits: without a repository, research cannot reach the code and stops at pending input.

The description is the title and the body, with no figures, because grouping embeds it. Savings, the
code location and links go to `extra`. The remediation plan of the opportunity goes to `remediation`,
which research reads as authoritative guidance. An open pull request on the vendor side is named in the
description, so research sees that a fix is in flight.

`updated_at` moves only on a material change of the opportunity, so it is the material version of the
idempotency key, and a changed opportunity returns to its report.
"""

from typing import Any

from structlog import get_logger

from products.signals.backend.contracts import SignalRemediation
from products.signals.backend.emission._common import parse_json_list
from products.signals.backend.emission._prompts import SCANNER_ACTIONABILITY_PROMPT, SCANNER_SUMMARIZATION_PROMPT
from products.signals.backend.emission._scanner import extra_from, text_or_none
from products.signals.backend.emission.fetchers.data_warehouse import data_warehouse_record_fetcher
from products.signals.backend.emission.registry import SignalEmitterOutput, SignalSourceTableConfig

logger = get_logger(__name__)

SOURCE_KEY = "CloudExMachina"
SCHEMA_NAME = "opportunities"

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
    "remediation_human",
    "remediation_agent",
    *_EXTRA_TEXT_FIELDS,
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

    human, agent = text_or_none(record.get("remediation_human")), text_or_none(record.get("remediation_agent"))
    remediation = SignalRemediation(human=human or agent, agent=agent or human) if human or agent else None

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
    fields=CLOUD_EX_MACHINA_FIELDS,
    where_clause="lifecycle_stage = 'qualified' AND has_code_lever",
    order_by="toFloat(cost_savings_annual) DESC",
    cursor_id_field="id",
    max_records=100,
    first_sync_lookback_days=30,
    actionability_prompt=SCANNER_ACTIONABILITY_PROMPT,
    summarization_prompt=SCANNER_SUMMARIZATION_PROMPT,
    description_summarization_threshold_chars=2000,
)
