# ruff: noqa: T201
# Runs in the Django shell through `sd watch`. Prints `status|pull request URL|report ID|details`.
import os
from datetime import datetime, timedelta

from django.db.models import Q

from products.signals.backend.models import SignalReport
from products.tasks.backend.models import TaskRun

report_id = os.environ["SD_REPORT"]
since = datetime.fromisoformat(os.environ["SD_SINCE"])
if report_id:
    # An older finished run is the research of this report, not its implementation.
    final = [TaskRun.Status.COMPLETED, TaskRun.Status.FAILED, TaskRun.Status.CANCELLED]
    current = Q(created_at__gt=since - timedelta(minutes=2)) | ~Q(status__in=final)
    run = TaskRun.objects.filter(current, task__signal_report_id=report_id).order_by("-created_at").first()
    if run:
        pr_url = (run.output or {}).get("pr_url") or ""
        print(f"SD {run.status}|{pr_url}|{report_id}|{(run.error_message or 'no error')[:200]}")
    else:
        print(f"SD none||{report_id}|no implementation run yet")
else:
    report = SignalReport.objects.filter(team_id=1, created_at__gt=since).order_by("-created_at").first()
    if report:
        error = (report.error or "no error")[:200]
        print(f"SD {report.status}||{report.id}|{report.signal_count} signal(s), {error}, {report.title}")
    else:
        print("SD none|||no new report yet")
