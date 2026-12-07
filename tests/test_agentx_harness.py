import asyncio
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from pybench.web.agentx import KEY_ENV, command
from server import CloudBench


class AgentXHarnessTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.owner = CloudBench(Path(tmp.name))
        self.owner.agentx.executable = sys.executable
        self.owner.db.execute(
            "INSERT INTO targets (id,name,base_url,model,created_at,protocol,endpoint_url) VALUES (?,?,?,?,?,?,?)",
            ("target", "Local", "http://127.0.0.1:8000", "Qwen/Test", "2026-12-07",
             "openai", "http://127.0.0.1:8000/v1/chat/completions"))
        self.owner.credentials["target"] = "test-secret-not-for-output"
        self.client = TestClient(TestServer(self.owner.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.body = dict(target_id="target", profile="smoke", dataset="256k", tokenizer="Qwen/Test",
                         concurrency=2, duration_s=30, max_context_length=32768)

    async def test_run_shared_slot_separate_history_and_result(self):
        script = r"""
import json, os, sys
from pathlib import Path
folder = Path(sys.argv[1])
print(os.environ[sys.argv[2]], flush=True)
(folder / 'profile_export_aiperf.json').write_text(json.dumps({
    'request_count': {'avg': 4}, 'time_to_first_token': {'p50': 80},
    'metadata': {'submission_valid': False, 'submission_invalid_reasons': ['unsafe_override']}}))
(folder / 'profile_export.jsonl').write_text('{}\n')
"""
        def fake_launch(executable, run, endpoint, folder, key):
            args = command(executable, run, endpoint, folder, key)
            self.assertNotIn(key, args)
            self.assertIn("${" + KEY_ENV + "}", args)
            self.assertIn("--unsafe-override", args)
            self.assertIn("--max-context-length", args)
            self.assertNotIn("--request-rate", args)
            return [sys.executable, "-c", script, str(folder), KEY_ENV]

        with patch("pybench.web.agentx.command", fake_launch):
            response = await self.client.post("/api/agentx", json=self.body)
            self.assertEqual(response.status, 202)
            ident = (await response.json())["id"]
            await self.owner.slot.task
        detail = await (await self.client.get(f"/api/agentx/{ident}")).json()
        self.assertEqual(detail["status"], "completed", detail)
        self.assertEqual(detail["metrics"], {"request_count": 4, "time_to_first_token": 80})
        self.assertFalse(detail["submission_valid"])
        self.assertEqual(set(detail["artifacts"]), {"summary", "requests", "log"})
        self.assertIn("[REDACTED]", detail["log_tail"])
        log = await self.client.get(f"/api/agentx/{ident}/artifacts/log")
        self.assertNotIn("test-secret", await log.text())
        self.assertEqual((await (await self.client.get("/api/state")).json())["runs"], [])

    async def test_scope_validation_and_shared_slot(self):
        bad = await self.client.post("/api/agentx", json={**self.body, "profile": "standard"})
        self.assertEqual(bad.status, 400)
        self.owner.slot.launch(asyncio.sleep(20))
        reply = await self.client.post("/api/agentx", json=self.body)
        self.assertEqual(reply.status, 409)
        self.owner.slot.task.cancel()
        await asyncio.gather(self.owner.slot.task, return_exceptions=True)
        self.assertEqual((await (await self.client.get("/api/agentx")).json())["runs"], [])

    async def test_stop_during_start_does_not_become_completed(self):
        async def controlled(owner, job, *args):
            await job.stop.wait()
            job.run.update(status="cancelled", submission_valid=False)
            owner.save(job.run)
            owner.active = None

        with patch("pybench.web.agentx.AgentX.execute", controlled):
            reply = await self.client.post("/api/agentx", json=self.body)
            self.assertEqual(reply.status, 202)
            ident = (await reply.json())["id"]
            self.assertEqual((await self.client.post("/api/runs", json={})).status, 409)
            self.assertEqual((await self.client.post(f"/api/agentx/{ident}/stop")).status, 202)
            await self.owner.slot.task
        detail = await (await self.client.get(f"/api/agentx/{ident}")).json()
        self.assertEqual(detail["status"], "cancelled")
        self.assertFalse(detail["submission_valid"])
