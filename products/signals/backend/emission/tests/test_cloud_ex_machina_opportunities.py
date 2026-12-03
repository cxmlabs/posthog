import json

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from products.signals.backend.contracts import ASSESSMENT_VERDICT_MIN_SOAK_HOURS, ASSESSMENT_VERDICT_SCOUT
from products.signals.backend.emission.cloud_ex_machina_opportunities import (
    ASSESSMENT_VERDICT_RULE,
    ASSESSMENT_VERDICT_SKILL_BODY,
    CLOUD_EX_MACHINA_CONFIG,
    cloud_ex_machina_opportunity_emitter,
)
from products.signals.backend.emission.pipeline import _emit_signals
from products.signals.backend.emission.registry import get_signal_config
from products.signals.backend.facade.api import validate_signal_input

OPPORTUNITY = {
    "id": "6f1c2a9e-0d4b-4c56-9a51-3b7e2f8d1c00",
    "title": "Move the nightly export bucket to Intelligent-Tiering",
    "description": "The bucket written by the export job keeps every object in Standard storage after the first read.",
    "code_lever": json.dumps(
        [{"repository": "Acme/Infra", "paths": ["terraform/s3.tf", "jobs/export.py"]}, {"paths": ["orphan.tf"]}]
    ),
    "remediation_plan": "In terraform/s3.tf, add an aws_s3_bucket_lifecycle_configuration for the export bucket.",
    "repository_url": "https://github.com/acme/infra",
    "html_url": "https://app.example.com/opportunities/6f1c2a9e",
    "pull_request_url": None,
    "pull_request_state": None,
    "remediation_locus": "infrastructure_code",
    "action_category": "RECONFIGURE",
    "asset_type": "s3_bucket",
    "region": "eu-west-1",
    "cost_savings_annual": 12000.5,
    "cost_savings_monthly": 1000.04,
    "cost_current_monthly": 2400,
    "cost_currency_code": "USD",
    "effort_level": "low",
    "updated_at": "2026-11-30T10:00:00Z",
}


def _validate(output) -> None:
    validate_signal_input(
        source_product=output.source_product,
        source_type=output.source_type,
        source_id=output.source_id,
        description=output.description,
        weight=output.weight,
        extra=output.extra,
        remediation=output.remediation,
    )


def test_registered_under_plugin_source_key():
    assert get_signal_config("CloudExMachina", "opportunities") is CLOUD_EX_MACHINA_CONFIG


def test_where_clause_keeps_live_opportunities_with_a_code_lever():
    assert CLOUD_EX_MACHINA_CONFIG.where_clause == (
        "lifecycle_stage = 'qualified' AND JSONLength(code_lever) > 0 AND deleted_at IS NULL"
    )


def test_window_parses_the_text_timestamp_of_the_export():
    assert CLOUD_EX_MACHINA_CONFIG.partition_expression == "parseDateTimeBestEffort(toString(updated_at))"


def test_long_description_is_never_rewritten():
    assert CLOUD_EX_MACHINA_CONFIG.summarization_prompt is None


def test_gate_judges_cost_not_security():
    prompt = CLOUD_EX_MACHINA_CONFIG.actionability_prompt
    assert prompt is not None
    assert "cost" in prompt.lower()
    assert "security" not in prompt.lower()


def test_emits_contract_valid_signal_with_remediation():
    output = cloud_ex_machina_opportunity_emitter(1, OPPORTUNITY)
    assert output is not None
    _validate(output)
    assert output.description == f"{OPPORTUNITY['title']}\n{OPPORTUNITY['description']}"
    assert output.extra["code_lever"] == [{"repository": "acme/infra", "paths": ["terraform/s3.tf", "jobs/export.py"]}]
    assert output.extra["cost_savings_annual"] == "12000.5"
    assert output.remediation is not None and output.remediation.agent.startswith(OPPORTUNITY["remediation_plan"])
    assert output.remediation.human == OPPORTUNITY["remediation_plan"]
    assert "`cloudexmachina.opportunities`" in output.remediation.agent
    assert f"'{OPPORTUNITY['id']}'" in output.remediation.agent
    assert output.idempotency_key.startswith(f"{OPPORTUNITY['id']}:")
    assert (
        cloud_ex_machina_opportunity_emitter(1, {**OPPORTUNITY, "updated_at": "2026-12-01T10:00:00Z"}).idempotency_key
        == output.idempotency_key
    )
    assert (
        cloud_ex_machina_opportunity_emitter(1, {**OPPORTUNITY, "title": "Other"}).idempotency_key
        != output.idempotency_key
    )


CHANGE_CONTRACT = {
    "members": [
        {
            "account_id": "123456789012",
            "region": "eu-west-1",
            "asset_type": "service",
            "name": "api-worker",
            "parent_name": "nonprod-cluster",
        }
    ],
    "unchanged_siblings": [
        {
            "account_id": "123456789012",
            "region": "eu-west-1",
            "asset_type": "service",
            "name": "api-worker",
            "parent_name": "prod-cluster",
        }
    ],
    "exclusions": [{"predicate": "environment", "reason": "production stays on-demand"}],
    "target_predicate": {"usage_type": "EUW1-SpotUsage-Fargate-vCPU-Hours:perCPU"},
    "expected_plan": {
        "member_action": "update_in_place",
        "sibling_action": "none",
        "destroy_count": 0,
        "replace_count": 0,
    },
}


def test_change_contract_rides_extra_and_sits_between_the_plan_and_the_verification_rule():
    output = cloud_ex_machina_opportunity_emitter(1, {**OPPORTUNITY, "change_contract": json.dumps(CHANGE_CONTRACT)})
    assert output is not None and output.remediation is not None
    _validate(output)
    assert output.extra["change_contract"] == CHANGE_CONTRACT
    agent = output.remediation.agent
    assert agent.index(OPPORTUNITY["remediation_plan"]) < agent.index("Change contract:") < agent.index("Verification:")
    assert "service `api-worker` in `nonprod-cluster`, account `123456789012`, region `eu-west-1`" in agent
    assert "service `api-worker` in `prod-cluster`" in agent.split("Keep these siblings unchanged")[1]
    assert "0 to destroy and 0 to replace" in agent


def test_check_rule_and_scout_skill_share_the_settled_verdict_rule():
    output = cloud_ex_machina_opportunity_emitter(1, OPPORTUNITY)
    assert output is not None and output.remediation is not None
    assert f"`{ASSESSMENT_VERDICT_SCOUT}`" in output.remediation.agent
    assert ASSESSMENT_VERDICT_RULE in output.remediation.agent
    assert ASSESSMENT_VERDICT_RULE in ASSESSMENT_VERDICT_SKILL_BODY
    assert "1. Settled: `final_assessment_started_on` after the fix day" in ASSESSMENT_VERDICT_RULE
    assert "`saving_supported` means the fix held (passed); `cost_rose` or `no_saving` means it did not hold (failed)" in ASSESSMENT_VERDICT_RULE
    assert "2. Else provisional: `assessment_reading_started_on` after the fix day and `assessment_read_days` of 7 or more" in ASSESSMENT_VERDICT_RULE
    assert "`saving_supported` means passed; `cost_rose` or `no_saving` means failed" in ASSESSMENT_VERDICT_RULE
    assert 'Say "provisional"' in ASSESSMENT_VERDICT_RULE and "`is_assessment_final`" in ASSESSMENT_VERDICT_RULE
    assert "3. Else inconclusive: `undecided`, `unbookable`, too few read days" in ASSESSMENT_VERDICT_RULE
    assert f"`soak_hours` of {ASSESSMENT_VERDICT_MIN_SOAK_HOURS} or more" in output.remediation.agent
    assert ASSESSMENT_VERDICT_MIN_SOAK_HOURS == 240
    assert "kept row" not in ASSESSMENT_VERDICT_SKILL_BODY
    assert "FROM cloudexmachina.opportunities" in ASSESSMENT_VERDICT_SKILL_BODY
    assert "opportunity_assessments" not in ASSESSMENT_VERDICT_RULE


def test_open_pull_request_is_named_in_description():
    record = {**OPPORTUNITY, "pull_request_url": "https://github.com/acme/infra/pull/7", "pull_request_state": "open"}
    output = cloud_ex_machina_opportunity_emitter(1, record)
    assert output is not None
    assert output.description.endswith("https://github.com/acme/infra/pull/7")


def test_sparse_row_emits_without_remediation():
    record = {
        "id": "x",
        "title": "Idle load balancer",
        **dict.fromkeys(("remediation_plan", "code_lever")),
    }
    output = cloud_ex_machina_opportunity_emitter(1, record)
    assert output is not None
    _validate(output)
    assert output.remediation is None
    assert output.extra["code_lever"] == []
    assert output.extra["change_contract"] is None


@pytest.mark.parametrize("field", ["id", "title"])
def test_empty_required_field_skips(field):
    assert cloud_ex_machina_opportunity_emitter(1, {**OPPORTUNITY, field: ""}) is None


async def test_pipeline_forwards_remediation_to_emit_signal():
    output = cloud_ex_machina_opportunity_emitter(1, OPPORTUNITY)
    emit = AsyncMock()
    with patch("products.signals.backend.emission.pipeline.emit_signal", emit):
        await _emit_signals(team=MagicMock(), organization=MagicMock(), outputs=[output], extra={})
    assert emit.call_args.kwargs["remediation"] == output.remediation
