# ruff: noqa: T201
# Runs in the Django shell through `sd cancel`. A stop of the sandbox container alone leaves the run open.
import os

from products.tasks.backend.facade.cancellation import cancel_task_run
from products.tasks.backend.models import TaskRun

final = [TaskRun.Status.COMPLETED, TaskRun.Status.FAILED, TaskRun.Status.CANCELLED]
runs = TaskRun.objects.filter(team_id=1, environment=TaskRun.Environment.CLOUD).exclude(status__in=final)
if os.environ["SD_REPORT"]:
    runs = runs.filter(task__signal_report_id=os.environ["SD_REPORT"])
for run in runs:
    outcome, _ = cancel_task_run(run.id, run.task_id, 1, reason="Stopped by sd", source="sd")
    print("SD run", run.id, outcome)
