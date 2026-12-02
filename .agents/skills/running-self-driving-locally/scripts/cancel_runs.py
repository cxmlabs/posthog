# ruff: noqa: T201
# Runs in the Django shell through `sd cancel`. A stop of the sandbox container alone leaves the run open.
import os

from asgiref.sync import async_to_sync
from temporalio.service import RPCError, RPCStatusCode

from posthog.temporal.common.client import sync_connect

from products.signals.backend.models import SignalReport
from products.signals.backend.temporal.summary import SignalReportSummaryWorkflow, revert_report_to_candidate
from products.tasks.backend.facade.cancellation import cancel_task_run
from products.tasks.backend.models import TaskRun

report_id = os.environ["SD_REPORT"]
reports = SignalReport.objects.filter(team_id=1, status=SignalReport.Status.IN_PROGRESS)
final = [TaskRun.Status.COMPLETED, TaskRun.Status.FAILED, TaskRun.Status.CANCELLED]
runs = TaskRun.objects.filter(team_id=1, environment=TaskRun.Environment.CLOUD).exclude(status__in=final)
if report_id:
    reports = reports.filter(id=report_id)
    runs = runs.filter(task__signal_report_id=report_id)

# The workflow of the report goes first: it starts a new run when one is cancelled.
for report in reports:
    handle = sync_connect().get_workflow_handle(SignalReportSummaryWorkflow.workflow_id_for(1, str(report.id)))
    try:
        async_to_sync(handle.terminate)(reason="Stopped by sd")
    except RPCError as error:
        if error.status != RPCStatusCode.NOT_FOUND:
            raise
    revert_report_to_candidate(1, str(report.id))
    print("SD report", report.id, "back to candidate")

for run in runs:
    outcome, _ = cancel_task_run(run.id, run.task_id, 1, reason="Stopped by sd", source="sd")
    print("SD run", run.id, outcome)
