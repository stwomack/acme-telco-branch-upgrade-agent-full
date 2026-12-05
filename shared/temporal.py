"""Temporal Client for processes that start and signal Workflows (web app, scripts, tests).

The OpenAIAgentsPlugin is attached so payloads convert the same way as in the
Worker. It gets no model provider: only the Worker runs models.
"""

from __future__ import annotations

from temporalio.client import Client
from temporalio.openai_agents import OpenAIAgentsPlugin

from shared.config import Settings


async def connect_app_client(settings: Settings) -> Client:
    return await Client.connect(
        settings.temporal_address,
        namespace=settings.temporal_namespace,
        plugins=[OpenAIAgentsPlugin()],
    )
