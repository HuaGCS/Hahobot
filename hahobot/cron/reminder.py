"""Run one user-scheduled instruction and deliver its visible result."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hahobot.agent.loop import AgentLoop
    from hahobot.bus.queue import MessageBus
    from hahobot.cron.types import CronJob
    from hahobot.providers.base import LLMProvider
    from hahobot.session.origin import TurnOrigin


async def run_reminder(
    job: CronJob,
    agent: AgentLoop,
    bus: MessageBus,
    provider: LLMProvider,
    validate_origin: Callable[[TurnOrigin], None],
) -> str:
    from hahobot.agent.tools.cron import CronTool
    from hahobot.utils.evaluator import evaluate_response

    reminder_note = (
        "[Scheduled Task] Timer finished.\n\n"
        f"Task '{job.name}' has been triggered.\n"
        f"Scheduled instruction: {job.payload.message}"
    )

    # Prevent the agent from scheduling new cron jobs during execution
    cron_tool = agent.tools.get("cron")
    cron_token = None
    if isinstance(cron_tool, CronTool):
        cron_token = cron_tool.set_cron_context(True)
    origin = job.payload.origin
    try:
        if origin is not None:
            validate_origin(origin)
        resp = await agent.process_direct(
            reminder_note,
            session_key=f"cron:{job.id}",
            channel=job.payload.channel or "cli",
            chat_id=job.payload.to or "direct",
            **({"origin": origin} if origin else {}),
        )
    finally:
        if isinstance(cron_tool, CronTool) and cron_token is not None:
            cron_tool.reset_cron_context(cron_token)

    response = resp.content if resp else ""

    if job.payload.deliver and job.payload.to and resp and (response or resp.media):
        should_notify = not response.strip() or await evaluate_response(
            response,
            reminder_note,
            provider,
            agent.model,
        )
        if should_notify:
            if origin is not None:
                validate_origin(origin)
                outbound = origin.outbound(resp)
            else:
                # Legacy stores contain only a physical destination.
                outbound = replace(
                    resp, channel=job.payload.channel or "cli", chat_id=job.payload.to
                )
            await bus.publish_outbound(outbound)
            if origin is None:
                await agent._record_proactive_delivery(outbound)
            else:
                await agent._record_proactive_delivery(outbound, session_key=origin.session_key)
    return response
