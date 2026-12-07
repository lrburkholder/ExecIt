import asyncio
from pathlib import Path
import sys
import tempfile
import unittest

from acp import PROTOCOL_VERSION, Client, spawn_agent_process
from acp.exceptions import RequestError
from acp.schema import AllowedOutcome, DeniedOutcome, RequestPermissionResponse, TextContentBlock


AGENT = Path(__file__).with_name("agent_double.py")
WIRE_AGENT = Path(__file__).with_name("wire_agent.py")
DESCENDANT = Path(__file__).with_name("descendant.py")


async def wait_for_file(path, timeout=10):
    async def poll():
        while not path.exists():
            await asyncio.sleep(0.05)
    await asyncio.wait_for(poll(), timeout)


class RecordingClient(Client):
    def __init__(self):
        self.updates = []
        self.updated = asyncio.Event()
        self.permissions = []

    async def session_update(self, session_id, update, **kwargs):
        self.updates.append((session_id, update))
        self.updated.set()

    async def request_permission(self, session_id, tool_call, options, **kwargs):
        self.permissions.append((session_id, tool_call, options))
        return RequestPermissionResponse(outcome=DeniedOutcome())


class AllowingClient(RecordingClient):
    async def request_permission(self, session_id, tool_call, options, **kwargs):
        self.permissions.append((session_id, tool_call, options))
        return RequestPermissionResponse(outcome=AllowedOutcome(option_id="allow"))


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_descendant_survives_sdk_direct_child_shutdown(self):
        self.assertTrue(DESCENDANT.is_file(), "controlled descendant fixture is required")
        with tempfile.TemporaryDirectory() as directory:
            fixture_dir = Path(directory)
            release = fixture_dir / "release"
            done = fixture_dir / "done"
            client = RecordingClient()
            try:
                async with spawn_agent_process(client, sys.executable, str(AGENT), "--descendant", directory) as (conn, proc):
                    await asyncio.wait_for(conn.initialize(protocol_version=PROTOCOL_VERSION), 10)
                    await wait_for_file(fixture_dir / "ready")
                    self.assertIsNone(proc.returncode)
                self.assertIsNotNone(proc.returncode)
                # Only release the descendant after the SDK has reaped the agent.
                release.touch()
                await wait_for_file(done)
                self.assertEqual(done.read_text(), "released")
            finally:
                release.touch(exist_ok=True)
                if (fixture_dir / "ready").exists() and not done.exists():
                    await wait_for_file(done)
    async def test_independent_wire_agent_lifecycle(self):
        self.assertTrue(WIRE_AGENT.is_file(), "independent wire agent is required")
        client = RecordingClient()
        async with spawn_agent_process(client, sys.executable, str(WIRE_AGENT)) as (conn, proc):
            init = await asyncio.wait_for(conn.initialize(protocol_version=PROTOCOL_VERSION), 10)
            self.assertEqual(init.protocol_version, PROTOCOL_VERSION)
            session = await asyncio.wait_for(conn.new_session(cwd=str(AGENT.parent), mcp_servers=[]), 10)
            result = await asyncio.wait_for(conn.prompt(session_id=session.session_id, prompt=[TextContentBlock(text="wire hello")]), 10)
            self.assertEqual(result.stop_reason, "end_turn")
            self.assertEqual(client.updates[0][1].content.text, "wire hello")
        self.assertIsNotNone(proc.returncode)

    async def test_incompatible_wire_version_is_exposed(self):
        async with spawn_agent_process(RecordingClient(), sys.executable, str(WIRE_AGENT), "mismatch") as (conn, proc):
            init = await asyncio.wait_for(conn.initialize(protocol_version=PROTOCOL_VERSION), 10)
            self.assertEqual(init.protocol_version, 999)
            self.assertNotEqual(init.protocol_version, PROTOCOL_VERSION)
        self.assertIsNotNone(proc.returncode)

    async def test_malformed_response_does_not_complete_request(self):
        async with spawn_agent_process(RecordingClient(), sys.executable, str(WIRE_AGENT), "malformed") as (conn, proc):
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(conn.initialize(protocol_version=PROTOCOL_VERSION), 0.5)
        self.assertIsNotNone(proc.returncode)

    async def test_wire_authentication_and_session_load(self):
        async with spawn_agent_process(RecordingClient(), sys.executable, str(WIRE_AGENT), "auth") as (conn, proc):
            init = await asyncio.wait_for(conn.initialize(protocol_version=PROTOCOL_VERSION), 10)
            self.assertTrue(init.agent_capabilities.load_session)
            with self.assertRaises(RequestError) as error:
                await asyncio.wait_for(conn.new_session(cwd=str(AGENT.parent), mcp_servers=[]), 10)
            self.assertEqual(error.exception.code, -32000)
            await asyncio.wait_for(conn.authenticate(method_id="synthetic"), 10)
            session = await asyncio.wait_for(conn.new_session(cwd=str(AGENT.parent), mcp_servers=[]), 10)
            await asyncio.wait_for(conn.load_session(cwd=str(AGENT.parent), session_id=session.session_id, mcp_servers=[]), 10)
            result = await asyncio.wait_for(conn.prompt(session_id=session.session_id, prompt=[TextContentBlock(text="after load")]), 10)
            self.assertEqual(result.stop_reason, "end_turn")
        self.assertIsNotNone(proc.returncode)

    async def test_prompt_streams_and_process_is_reaped(self):
        self.assertTrue(AGENT.is_file(), "synthetic agent is required")
        client = RecordingClient()
        async with spawn_agent_process(client, sys.executable, str(AGENT)) as (conn, proc):
            init = await asyncio.wait_for(conn.initialize(protocol_version=PROTOCOL_VERSION), 10)
            self.assertEqual(init.protocol_version, PROTOCOL_VERSION)
            session = await asyncio.wait_for(conn.new_session(cwd=str(AGENT.parent), mcp_servers=[]), 10)
            result = await asyncio.wait_for(conn.prompt(session_id=session.session_id, prompt=[TextContentBlock(text="hello")]), 10)
            self.assertEqual(result.stop_reason, "end_turn")
            self.assertEqual([(sid, u.content.text) for sid, u in client.updates], [(session.session_id, "hello")])
        self.assertIsNotNone(proc.returncode)

    async def test_error_and_cancellation_are_observable(self):
        client = RecordingClient()
        async with spawn_agent_process(client, sys.executable, str(AGENT)) as (conn, proc):
            init = await asyncio.wait_for(conn.initialize(protocol_version=PROTOCOL_VERSION), 10)
            self.assertFalse(init.agent_capabilities.load_session)
            session = await asyncio.wait_for(conn.new_session(cwd=str(AGENT.parent), mcp_servers=[]), 10)
            with self.assertRaises(RequestError) as error:
                await asyncio.wait_for(conn.prompt(session_id=session.session_id, prompt=[TextContentBlock(text="error")]), 10)
            self.assertEqual(error.exception.code, -32602)
            pending = asyncio.create_task(conn.prompt(session_id=session.session_id, prompt=[TextContentBlock(text="wait")]))
            await asyncio.wait_for(client.updated.wait(), 10)
            await conn.cancel(session_id=session.session_id)
            result = await asyncio.wait_for(pending, 10)
            self.assertEqual(result.stop_reason, "cancelled")
        self.assertIsNotNone(proc.returncode)

    async def test_request_cancellation_reaches_agent(self):
        client = RecordingClient()
        async with spawn_agent_process(client, sys.executable, str(AGENT)) as (conn, proc):
            await asyncio.wait_for(conn.initialize(protocol_version=PROTOCOL_VERSION), 10)
            session = await asyncio.wait_for(conn.new_session(cwd=str(AGENT.parent), mcp_servers=[]), 10)
            pending = asyncio.create_task(conn.prompt(session_id=session.session_id, prompt=[TextContentBlock(text="request-wait")]))
            await asyncio.wait_for(client.updated.wait(), 10)
            client.updated.clear()
            pending.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await pending
            await asyncio.wait_for(client.updated.wait(), 10)
            self.assertEqual(client.updates[-1][1].content.text, "request-cancelled")
        self.assertIsNotNone(proc.returncode)

    async def test_unsupported_session_load_is_explicit(self):
        async with spawn_agent_process(RecordingClient(), sys.executable, str(AGENT)) as (conn, proc):
            init = await asyncio.wait_for(conn.initialize(protocol_version=PROTOCOL_VERSION), 10)
            self.assertFalse(init.agent_capabilities.load_session)
            with self.assertRaises(RequestError) as error:
                await asyncio.wait_for(conn.load_session(cwd=str(AGENT.parent), session_id="missing", mcp_servers=[]), 10)
            self.assertEqual(error.exception.code, -32601)
        self.assertIsNotNone(proc.returncode)

    async def test_inherited_load_stub_does_not_reject_unsupported_call(self):
        async with spawn_agent_process(RecordingClient(), sys.executable, str(AGENT), "--inherited-load") as (conn, proc):
            init = await asyncio.wait_for(conn.initialize(protocol_version=PROTOCOL_VERSION), 10)
            self.assertFalse(init.agent_capabilities.load_session)
            response = await asyncio.wait_for(conn.load_session(cwd=str(AGENT.parent), session_id="missing", mcp_servers=[]), 10)
            self.assertIsNotNone(response)
        self.assertIsNotNone(proc.returncode)

    async def test_permission_denial_is_returned_to_agent(self):
        client = RecordingClient()
        async with spawn_agent_process(client, sys.executable, str(AGENT)) as (conn, proc):
            await asyncio.wait_for(conn.initialize(protocol_version=PROTOCOL_VERSION), 10)
            session = await asyncio.wait_for(conn.new_session(cwd=str(AGENT.parent), mcp_servers=[]), 10)
            result = await asyncio.wait_for(conn.prompt(session_id=session.session_id, prompt=[TextContentBlock(text="permission")]), 10)
            self.assertEqual(result.stop_reason, "end_turn")
            self.assertEqual(client.permissions[0][0], session.session_id)
            self.assertEqual(client.permissions[0][1].tool_call_id, "synthetic-tool")
            self.assertEqual(client.updates[-1][1].content.text, "permission-cancelled")
        self.assertIsNotNone(proc.returncode)

    async def test_selected_permission_option_reaches_agent(self):
        client = AllowingClient()
        async with spawn_agent_process(client, sys.executable, str(AGENT)) as (conn, proc):
            await asyncio.wait_for(conn.initialize(protocol_version=PROTOCOL_VERSION), 10)
            session = await asyncio.wait_for(conn.new_session(cwd=str(AGENT.parent), mcp_servers=[]), 10)
            await asyncio.wait_for(conn.prompt(session_id=session.session_id, prompt=[TextContentBlock(text="permission")]), 10)
            self.assertEqual(client.updates[-1][1].content.text, "permission-selected-allow")
        self.assertIsNotNone(proc.returncode)

    async def test_abrupt_agent_exit_fails_pending_prompt(self):
        client = RecordingClient()
        async with spawn_agent_process(client, sys.executable, str(AGENT)) as (conn, proc):
            await asyncio.wait_for(conn.initialize(protocol_version=PROTOCOL_VERSION), 10)
            session = await asyncio.wait_for(conn.new_session(cwd=str(AGENT.parent), mcp_servers=[]), 10)
            with self.assertRaises(ConnectionError):
                await asyncio.wait_for(conn.prompt(session_id=session.session_id, prompt=[TextContentBlock(text="crash")]), 10)
            self.assertEqual(await asyncio.wait_for(proc.wait(), 10), 17)
        self.assertEqual(proc.returncode, 17)

    async def test_timeout_reaps_unresponsive_child(self):
        async with spawn_agent_process(
            RecordingClient(), sys.executable, "-c", "import time; time.sleep(60)",
            transport_kwargs={"shutdown_timeout": 0.2},
        ) as (conn, proc):
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(conn.initialize(protocol_version=PROTOCOL_VERSION), 0.5)
            self.assertIsNone(proc.returncode)
        self.assertIsNotNone(proc.returncode)
