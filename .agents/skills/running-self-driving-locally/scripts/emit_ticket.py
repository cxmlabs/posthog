# ruff: noqa: T201
# Runs in the Django shell through `sd emit-ticket`. Sends one real ticket to the signals pipeline, as a Linear issue.
import os
import json
import uuid
from datetime import UTC, datetime

from asgiref.sync import async_to_sync

from posthog.models import Team

from products.signals.backend.emission.pipeline import run_signal_pipeline
from products.signals.backend.emission.registry import get_signal_config

with open(os.environ["SD_TICKET"]) as f:
    ticket = json.load(f)
missing = [key for key in ("identifier", "title", "description", "url") if not ticket.get(key)]
if missing:
    raise SystemExit(f"The ticket file does not define: {', '.join(missing)}")

identifier = ticket["identifier"]
team_key, number = identifier.rsplit("-", 1)
now = datetime.now(UTC).isoformat()
record = {
    "id": str(uuid.uuid5(uuid.NAMESPACE_URL, ticket["url"])),
    "identifier": identifier,
    "number": int(number),
    "title": ticket["title"],
    # The implementation agent does not receive the ticket number in another way, and it can invent one.
    "description": f"{ticket['description']}\n\nUse the ticket {identifier} in the branch name, the commit and "
    "the pull request title. Do not invent a ticket.",
    "url": ticket["url"],
    "priority": 2,
    "priority_label": "High",
    "labels": json.dumps({"nodes": [{"name": "Bug"}]}),
    "state": json.dumps({"name": "Backlog", "type": "backlog"}),
    "team": json.dumps({"name": team_key, "key": team_key}),
    "created_at": now,
    "updated_at": now,
}
result = async_to_sync(run_signal_pipeline)(
    team=Team.objects.get(id=1),
    config=get_signal_config("Linear", "issues"),
    records=[record],
    extra={"command": "sd"},
)
print("SD", result)
