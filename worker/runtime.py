"""Worker construction: plugin, model Activity parameters, registered Activities."""

from __future__ import annotations

from datetime import timedelta

from agents import set_tracing_disabled
from temporalio.client import Client
from temporalio.common import RetryPolicy
from temporalio.openai_agents import ModelActivityParameters, OpenAIAgentsPlugin
from temporalio.worker import Worker

from shared.config import Settings
from worker import activities as acts
from worker.contract import MODE_LIVE, MODE_REHEARSAL
from worker.workflow import BranchUpgradeCase

# Model Activity: explicit timeouts and a bounded retry policy.
# Delays between attempts: 1, 2, 4 seconds; four attempts in all.
MODEL_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=8),
    maximum_attempts=4,
)
MODEL_PARAMS = ModelActivityParameters(
    start_to_close_timeout=timedelta(seconds=45),
    schedule_to_close_timeout=timedelta(seconds=180),
    heartbeat_timeout=timedelta(seconds=10),
    retry_policy=MODEL_RETRY,
)

WORKER_ACTIVITIES = [*acts.INVENTORY_ACTIVITIES, acts.register_case, acts.submit_order, acts.publish_case_state]


def build_plugin(mode: str) -> OpenAIAgentsPlugin:
    if mode == MODE_REHEARSAL:
        from worker.rehearsal import scripted_model_provider

        set_tracing_disabled(True)
        return OpenAIAgentsPlugin(model_params=MODEL_PARAMS, model_provider=scripted_model_provider())
    if mode == MODE_LIVE:
        return OpenAIAgentsPlugin(model_params=MODEL_PARAMS)
    raise ValueError(f"unknown mode {mode!r}")


async def connect_worker_client(settings: Settings, mode: str) -> Client:
    return await Client.connect(settings.temporal_address, namespace=settings.temporal_namespace, plugins=[build_plugin(mode)])


# After a hard kill, the next Workflow task waits on the dead Worker's sticky queue
# until this timeout moves it to the normal queue (SDK default 10 s). Case
# histories are small, so a short timeout costs little and the restarted Worker
# resumes the case within a couple of seconds.
STICKY_SCHEDULE_TO_START = timedelta(seconds=2)


def build_worker(client: Client, task_queue: str) -> Worker:
    """The Worker picks the OpenAIAgentsPlugin up from the Client."""
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[BranchUpgradeCase],
        activities=WORKER_ACTIVITIES,
        sticky_queue_schedule_to_start_timeout=STICKY_SCHEDULE_TO_START,
    )
