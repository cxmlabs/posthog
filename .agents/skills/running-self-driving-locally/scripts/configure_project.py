# ruff: noqa: T201
# Runs in the Django shell through `sd configure`. A second run changes nothing, and it keeps what a person changed.
import os
import json

from posthog.models import Organization, Team, User

from products.feature_flags.backend.models.feature_flag import FeatureFlag
from products.signals.backend.contracts import CLOUD_EX_MACHINA_VERDICT_SCOUT
from products.signals.backend.emission.cloud_ex_machina_opportunities import SOURCE_KEY as CLOUD_EX_MACHINA_SOURCE_KEY
from products.signals.backend.models import SignalScoutConfig, SignalSourceConfig, SignalTeamConfig
from products.signals.backend.scout_harness.config_registry import ensure_scout_category
from products.skills.backend.api.skill_services import create_skill, publish_skill_version
from products.skills.backend.models.skills import LLMSkill
from products.warehouse_sources.backend.facade.models import ExternalDataSource

CLOUD_EX_MACHINA_VERDICT_SKILL_DESCRIPTION = (
    "Answers a Monitoring check on a Cloud Ex Machina opportunity: reads its `lifecycle_stage` and submits "
    "passed or inconclusive."
)
CLOUD_EX_MACHINA_VERDICT_SKILL_BODY = """# Cloud Ex Machina opportunity verdict

You answer one authored Monitoring check on a report that came from a Cloud Ex Machina cost opportunity.
You run only when PostHog dispatches a check. A scheduled run has no check: finish it at once with no output.

## Procedure

1. Take the `opportunity_id` from the check instructions or probe hints.
2. Query with `execute-sql`:

   ```sql
   SELECT lifecycle_stage FROM cloudexmachina.opportunities WHERE id = '<opportunity_id>' LIMIT 1
   ```

3. `lifecycle_stage` = `done` or `partially_done` means passed. Any other stage, or no row, means inconclusive.
   A cost saving shows only on the final bill, so `done` comes some weeks after the merge.
4. Submit the result with `scout-monitoring-result-submit`:
   - passed: `evidence_status` = `sufficient`, `expectation_matches` = true.
   - inconclusive: `evidence_status` = `insufficient`, `expectation_matches` = null.
   - The table is missing or the query fails: `evidence_status` = `errored`, `expectation_matches` = null.
   - `evidence_refs`: `opportunities:<opportunity_id>:<lifecycle_stage>`, or nothing when no row exists.
   - `evidence_reason` and `explanation`: never blank. Name the stage you read, or say that no row exists.

Do not emit a report or a signal. Do not change the report.
"""

VALIDATION_SCOUT = "signals-scout-inbox-validation"
DREAMING_SCOUT = "signals-scout-dreaming"
scouts = os.environ["SD_SCOUTS"]


def put(key: str, payload: dict, overwrite: bool = False) -> None:
    flag, created = FeatureFlag.objects.get_or_create(team_id=1, key=key, defaults={"name": key, "created_by_id": 1})
    if not created and not overwrite:
        return
    flag.active, flag.deleted = True, False
    flag.filters = {
        "groups": [{"properties": [], "rollout_percentage": 100}],
        "payloads": {"true": json.dumps(payload)},
    }
    flag.save()


# AI features need this consent.
Organization.objects.update(is_ai_data_processing_approved=True)

# The commercial limits of self-driving have no use on a local instance.
FeatureFlag.objects.filter(key__in=["self-driving-free-trial", "self-driving-quota-enforcement"]).update(active=False)

# One model name for each step: the gateway maps it to Gemini.
put(
    "signals-pipeline-models",
    {"team_configs": {"*": {"steps": {"*": {"runtime_adapter": "claude", "model": "claude-opus-5-5"}}}}},
)


def scout_flag_payload() -> dict:
    flag = FeatureFlag.objects.filter(team_id=1, key="signals-scout").first()
    if flag is None or not flag.active:
        return {}
    return json.loads((flag.filters.get("payloads") or {}).get("true") or "{}")


def scout_flag_turned_off() -> bool:
    return FeatureFlag.objects.filter(team_id=1, key="signals-scout", active=False).exists()


def pause_scouts_except(*skill_names: str) -> None:
    SignalScoutConfig.objects.for_team(1).exclude(skill_name__in=skill_names).update(
        enabled=False, status=SignalScoutConfig.Status.PAUSED_BY_USER, pause_reason=None
    )


# The scout that answers the Monitoring check of a Cloud Ex Machina report. The repository holds its text.
team, user = Team.objects.get(id=1), User.objects.get(id=1)
skill = LLMSkill.objects.filter(team_id=1, name=CLOUD_EX_MACHINA_VERDICT_SCOUT, is_latest=True, deleted=False).first()
if skill is None:
    create_skill(
        team,
        user=user,
        name=CLOUD_EX_MACHINA_VERDICT_SCOUT,
        description=CLOUD_EX_MACHINA_VERDICT_SKILL_DESCRIPTION,
        body=CLOUD_EX_MACHINA_VERDICT_SKILL_BODY,
    )
elif (skill.body, skill.description) != (
    CLOUD_EX_MACHINA_VERDICT_SKILL_BODY,
    CLOUD_EX_MACHINA_VERDICT_SKILL_DESCRIPTION,
):
    publish_skill_version(
        team,
        user=user,
        skill_name=CLOUD_EX_MACHINA_VERDICT_SCOUT,
        body=CLOUD_EX_MACHINA_VERDICT_SKILL_BODY,
        description=CLOUD_EX_MACHINA_VERDICT_SKILL_DESCRIPTION,
        base_version=skill.version,
    )
# A Monitoring check needs an enabled lane. A scheduled run evaluates the pre-check first, and `SELECT 0` skips it,
# so the scout runs only for a check. It emits nothing, so the inactivity sweep must not pause it.
verdict_config, verdict_created = SignalScoutConfig.objects.for_team(1).get_or_create(
    team_id=1,
    skill_name=CLOUD_EX_MACHINA_VERDICT_SCOUT,
    defaults={"precheck_query": "SELECT 0", "auto_pause_exempt": True},
)
if not verdict_created and scouts != "keep":
    verdict_config.enabled, verdict_config.status, verdict_config.pause_reason = (
        True,
        SignalScoutConfig.Status.ACTIVE,
        None,
    )
    verdict_config.precheck_query, verdict_config.precheck_disabled = "SELECT 0", False
    verdict_config.auto_pause_exempt = True
    verdict_config.save()
ensure_scout_category(1, skill_name=CLOUD_EX_MACHINA_VERDICT_SCOUT)

# A merged report stays in "monitoring" until its checks ran. Without this flag, a merge resolves it with no check.
put("signals-report-monitoring", {}, overwrite=scouts != "keep")

if scouts == "on":
    put(
        "signals-scout",
        {
            "guaranteed_team_ids": [1],
            "team_configs": {
                "1": {
                    "max_runs_per_tick": 1,
                    "max_runs_per_day": 6,
                    "enabled_skills": [],
                    "withheld_skills": [DREAMING_SCOUT],
                }
            },
            # The free pre-check skips a run that has nothing to validate.
            "precheck_default_rollout": {VALIDATION_SCOUT: 100},
        },
        overwrite=True,
    )
    pause_scouts_except(CLOUD_EX_MACHINA_VERDICT_SCOUT, VALIDATION_SCOUT)
    # `--no-scouts` paused it, and nothing else resumes it.
    SignalScoutConfig.objects.for_team(1).filter(skill_name=VALIDATION_SCOUT).update(
        enabled=True, status=SignalScoutConfig.Status.ACTIVE, pause_reason=None
    )
# A person turned the flag off: without a scouts option, it stays off.
elif scouts == "off" or (
    not scout_flag_turned_off() and 1 not in (scout_flag_payload().get("guaranteed_team_ids") or [])
):
    # A Monitoring check runs only in a project enrolled in scouts (`check_fleet_gates`). The enrollment starts
    # no scheduled run: the canonical scouts seed disabled, the two operational ones that would seed enabled
    # are withheld, and every other scout is paused. The daily budget also bounds the check runs.
    put(
        "signals-scout",
        {
            "guaranteed_team_ids": [1],
            "team_configs": {
                "1": {
                    "max_runs_per_tick": 1,
                    "max_runs_per_day": 6,
                    "enabled_skills": [],
                    "withheld_skills": [DREAMING_SCOUT, VALIDATION_SCOUT],
                }
            },
        },
        overwrite=True,
    )
    pause_scouts_except(CLOUD_EX_MACHINA_VERDICT_SCOUT)

# PostHog drops a signal without an error when its source has no enabled row.
for product in ("github", "linear"):
    SignalSourceConfig.objects.get_or_create(
        team_id=1, source_product=product, source_type="issue", defaults={"enabled": True}
    )
# The row needs a connected source: run `sd configure` again after you connect Cloud Ex Machina.
if ExternalDataSource.objects.filter(team_id=1, source_type=CLOUD_EX_MACHINA_SOURCE_KEY).exclude(deleted=True).exists():
    SignalSourceConfig.objects.get_or_create(
        team_id=1, source_product="cloud_ex_machina", source_type="scanner_finding", defaults={"enabled": True}
    )

# A person starts each pull request.
team_config, _ = SignalTeamConfig.objects.get_or_create(team_id=1)
if team_config.autostart_enabled is None:
    team_config.autostart_enabled = False
    team_config.save()

scheduled = (
    SignalScoutConfig.objects.for_team(1).filter(enabled=True).exclude(skill_name=CLOUD_EX_MACHINA_VERDICT_SCOUT)
)
print("SD scheduled scouts:", "ON" if scout_flag_payload().get("guaranteed_team_ids") and scheduled.exists() else "off")
monitoring = FeatureFlag.objects.filter(team_id=1, key="signals-report-monitoring", active=True, deleted=False).exists()
print("SD monitoring checks:", f"on, scout {CLOUD_EX_MACHINA_VERDICT_SCOUT}" if monitoring else "OFF")
print("SD automatic pull requests:", "ON" if team_config.autostart_enabled else "off")
for source in SignalSourceConfig.objects.filter(team_id=1):
    print("SD source", source.source_product, source.source_type, "on" if source.enabled else "OFF")
