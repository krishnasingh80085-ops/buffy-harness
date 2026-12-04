"""Local A2A agent for the harness `a2a` adapter.

Serves a real agent card at `/.well-known/agent-card.json` and a JSON-RPC echo
skill, built on the official `a2a-sdk`. Start it with:

    python scripts/a2a_echo_agent.py --port 9999

The harness adapter only needs the card to be reachable; the echo skill is here so
the card describes something the server actually does.
"""

from __future__ import annotations

import argparse

import uvicorn
from a2a.helpers import (
    get_message_text,
    new_task_from_user_message,
    new_text_message,
    new_text_part,
)
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    TaskState,
)
from starlette.applications import Starlette


class EchoAgent:
    """The one skill this agent actually implements."""

    async def invoke(self, text: str) -> str:
        return f"harness echo: {text}".strip()


class EchoAgentExecutor(AgentExecutor):
    def __init__(self) -> None:
        self.agent = EchoAgent()

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        if context.current_task:
            task = context.current_task
        else:
            task = new_task_from_user_message(context.message)
            await event_queue.enqueue_event(task)
        updater = TaskUpdater(
            event_queue=event_queue, task_id=task.id, context_id=task.context_id
        )
        await updater.update_status(
            state=TaskState.TASK_STATE_WORKING,
            message=new_text_message("Processing request..."),
        )
        answer = await self.agent.invoke(get_message_text(context.message) or "")
        await updater.add_artifact(parts=[new_text_part(answer)], name="response")
        await updater.complete()

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise NotImplementedError("cancel is not supported by the echo agent")


def build_app(port: int) -> Starlette:
    skill = AgentSkill(
        id="echo",
        name="Echo",
        description="Echoes the request text back.",
        input_modes=["text/plain"],
        output_modes=["text/plain"],
        tags=["a2a", "echo"],
        examples=["hello"],
    )
    card = AgentCard(
        name="Harness Echo Agent",
        description="Local A2A echo agent for the proactive harness",
        version="0.1.0",
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        capabilities=AgentCapabilities(streaming=False),
        supported_interfaces=[
            AgentInterface(
                protocol_binding="JSONRPC",
                url=f"http://127.0.0.1:{port}",
                protocol_version="1.0",
            )
        ],
        skills=[skill],
    )
    handler = DefaultRequestHandler(
        agent_executor=EchoAgentExecutor(),
        task_store=InMemoryTaskStore(),
        agent_card=card,
    )
    routes = []
    routes.extend(create_agent_card_routes(card))
    routes.extend(create_jsonrpc_routes(handler, "/"))
    return Starlette(routes=routes)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=9999)
    args = parser.parse_args()
    uvicorn.run(build_app(args.port), host="127.0.0.1", port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
