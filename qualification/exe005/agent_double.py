"""Small synthetic ACP agent for qualification, not a production adapter."""
import asyncio
import os
from pathlib import Path
import subprocess
import sys

from acp import Agent, InitializeResponse, NewSessionResponse, PromptResponse, PROTOCOL_VERSION, run_agent
from acp.exceptions import RequestError
from acp.schema import AgentMessageChunk, PermissionOption, TextContentBlock, ToolCallUpdate


class EchoAgent(Agent):
    def __init__(self):
        self.cancelled = asyncio.Event()

    def on_connect(self, conn):
        self.conn = conn

    async def initialize(self, protocol_version, **kwargs):
        return InitializeResponse(protocol_version=PROTOCOL_VERSION)

    async def new_session(self, cwd, **kwargs):
        return NewSessionResponse(session_id="synthetic-session")

    async def load_session(self, **kwargs):
        raise RequestError.method_not_found("session/load")

    async def prompt(self, session_id, prompt, **kwargs):
        if prompt[0].text == "error":
            raise RequestError.invalid_params({"reason": "synthetic error"})
        if prompt[0].text == "crash":
            os._exit(17)
        if prompt[0].text == "permission":
            response = await self.conn.request_permission(
                session_id=session_id,
                tool_call=ToolCallUpdate(tool_call_id="synthetic-tool", kind="execute"),
                options=[PermissionOption(option_id="allow", name="Allow", kind="allow_once")],
            )
            outcome = response.outcome.outcome
            if outcome == "selected":
                outcome += f"-{response.outcome.option_id}"
            await self.conn.session_update(
                session_id=session_id,
                update=AgentMessageChunk(content=TextContentBlock(text=f"permission-{outcome}")),
            )
            return PromptResponse(stop_reason="end_turn")
        await self.conn.session_update(session_id=session_id, update=AgentMessageChunk(content=TextContentBlock(text=prompt[0].text)))
        if prompt[0].text == "wait":
            await self.cancelled.wait()
            return PromptResponse(stop_reason="cancelled")
        if prompt[0].text == "request-wait":
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await self.conn.session_update(
                    session_id=session_id,
                    update=AgentMessageChunk(content=TextContentBlock(text="request-cancelled")),
                )
                raise
        return PromptResponse(stop_reason="end_turn")

    async def cancel(self, session_id, **kwargs):
        self.cancelled.set()


class InheritedLoadAgent(EchoAgent):
    # Exercise the SDK's inherited stub separately from the rejecting fixture.
    load_session = Agent.load_session


class DescendantAgent(EchoAgent):
    async def initialize(self, protocol_version, **kwargs):
        directory = Path(sys.argv[sys.argv.index("--descendant") + 1])
        subprocess.Popen(
            [sys.executable, str(Path(__file__).with_name("descendant.py")), str(directory)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return await super().initialize(protocol_version, **kwargs)


if __name__ == "__main__":
    if "--descendant" in sys.argv:
        agent = DescendantAgent()
    elif "--inherited-load" in sys.argv:
        agent = InheritedLoadAgent()
    else:
        agent = EchoAgent()
    asyncio.run(run_agent(agent))
