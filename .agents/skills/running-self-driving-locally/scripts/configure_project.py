# ruff: noqa: T201
# Runs in the Django shell through `sd configure`. A second run changes nothing, and it keeps what a person changed.
import os
import json

from posthog.models import Organization

from products.feature_flags.backend.models.feature_flag import FeatureFlag
from products.signals.backend.models import SignalScoutConfig, SignalSourceConfig, SignalTeamConfig

VALIDATION_SCOUT = "signals-scout-inbox-validation"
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
                    "withheld_skills": ["signals-scout-dreaming"],
                }
            },
            # The free pre-check skips a run that has nothing to validate.
            "precheck_default_rollout": {VALIDATION_SCOUT: 100},
        },
        overwrite=True,
    )
    # A merged report stays in "monitoring" until its checks ran.
    put("signals-report-monitoring", {}, overwrite=True)
    SignalScoutConfig.objects.for_team(1).exclude(skill_name__in=["cxm-assessment-verdict", VALIDATION_SCOUT]).update(
        enabled=False, status=SignalScoutConfig.Status.PAUSED_BY_USER, pause_reason=None
    )
else:
    put("signals-scout", {"guaranteed_team_ids": []}, overwrite=scouts == "off")

# PostHog drops a signal without an error when its source has no enabled row.
for product in ("github", "linear"):
    SignalSourceConfig.objects.get_or_create(
        team_id=1, source_product=product, source_type="issue", defaults={"enabled": True}
    )

# A person starts each pull request.
team_config, _ = SignalTeamConfig.objects.get_or_create(team_id=1)
if team_config.autostart_enabled is None:
    team_config.autostart_enabled = False
    team_config.save()

flag = FeatureFlag.objects.get(team_id=1, key="signals-scout")
payload = json.loads((flag.filters.get("payloads") or {}).get("true") or "{}")
print("SD scheduled scouts:", "ON" if flag.active and payload.get("guaranteed_team_ids") else "off")
print("SD automatic pull requests:", "ON" if team_config.autostart_enabled else "off")
for source in SignalSourceConfig.objects.filter(team_id=1):
    print("SD source", source.source_product, source.source_type, "on" if source.enabled else "OFF")
