import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from aiohttp.test_utils import TestClient, TestServer

from pybench.web.agentx_archive import ARTIFACTS, RECORD
from server import CloudBench


RUN_ID = "c9cd587e-43ac-4208-96ce-f62930711533"


def make_record():
    return dict(
        id=RUN_ID, status="completed", profile="standard", dataset="full", model="Test/AgentX",
        target_id="source-only", target_name="合成 AgentX 记录", concurrency=256, duration_s=3600,
        started_at="2026-12-07T09:20:00Z", finished_at="2026-12-07T10:20:40Z", submission_valid=True,
        metrics={"request_count": 4, "output_token_throughput": 1200.5},
        latency={"time_to_first_token": {"unit": "ms", "p90": 125, "p95": 160, "p99": 190, "count": 4}},
        cache_phases={"profiling": {"kv_cache_usage_pct": 9, "kv_cache_rank_peak_pct": 20, "scrapes": 4}},
    )


def zip_record(run, artifacts=None):
    target = io.BytesIO()
    with ZipFile(target, "w") as archive:
        archive.writestr(RECORD, json.dumps(run, ensure_ascii=False))
        for name, data in (artifacts or {}).items():
            archive.writestr(name, data)
    return target.getvalue()


class AgentXArchiveTest(unittest.IsolatedAsyncioTestCase):
    async def new_instance(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        owner = CloudBench(Path(folder.name))
        owner.agentx.executable = "missing-agentx-test-binary"
        client = TestClient(TestServer(owner.app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return owner, client

    async def asyncSetUp(self):
        self.owner, self.client = await self.new_instance()
        self.detail_url = "/api/agentx/" + RUN_ID

    async def upload(self, data, client=None):
        return await (client or self.client).post("/api/agentx/import", data=data,
                                                  headers={"Content-Type": "application/zip"})

    async def assert_empty(self):
        runs = await (await self.client.get("/api/agentx")).json()
        self.assertEqual(runs["runs"], [])
        self.assertEqual(list(self.owner.agentx.directory.glob("*")), [])

    async def test_import_export_and_open_same_run_on_another_instance(self):
        run = make_record()
        artifacts = {name: b"{}\n" for name in ARTIFACTS.values()}
        artifacts["harness.log"] = b"synthetic log\n" * 90000
        bundle = zip_record({**run, "artifacts": ["forged"], "log_tail": "forged", "target_key": "discard"}, artifacts)
        self.assertGreater(len(bundle), 1 << 20)
        response = await self.upload(io.BytesIO(bundle))
        self.assertEqual(response.status, 201, await response.text())
        self.assertEqual(await response.json(), {"id": RUN_ID, "imported": True})
        self.assertIsNone(self.owner.slot.task)
        catalog = await (await self.client.get("/api/agentx")).json()
        self.assertFalse(catalog["ready"])
        self.assertEqual(catalog["runs"], [run])
        self.assertEqual((await (await self.client.get("/api/state")).json())["runs"], [])

        response = await self.client.get(self.detail_url + "/archive")
        payload = await response.read()
        self.assertEqual(response.status, 200, payload[:300])
        self.assertIn(".zip", response.headers["Content-Disposition"])
        with ZipFile(io.BytesIO(payload)) as zipped:
            self.assertEqual(set(zipped.namelist()), {RECORD, *ARTIFACTS.values()})
            self.assertEqual(json.loads(zipped.read(RECORD)), run)
        second, client = await self.new_instance()
        response = await self.upload(payload, client)
        self.assertEqual(response.status, 201, await response.text())
        detail = await (await client.get(self.detail_url)).json()
        self.assertEqual({key: detail[key] for key in run}, run)
        self.assertEqual(set(detail["artifacts"]), set(ARTIFACTS))
        self.assertNotIn("forged", detail["log_tail"])
        for kind, name in ARTIFACTS.items():
            downloaded = await client.get(self.detail_url + "/artifacts/" + kind)
            self.assertEqual(downloaded.status, 200)
            self.assertEqual(await downloaded.read(), artifacts[name])
        self.assertIsNone(second.agentx.active)

    async def test_same_id_does_not_replace_metadata_or_files(self):
        record = make_record()
        self.assertEqual((await self.upload(zip_record(record, {"harness.log": b"first"}))).status, 201)
        duplicate = await self.upload(zip_record({**record, "target_name": "Changed"}, {"harness.log": b"second"}))
        self.assertEqual(duplicate.status, 200)
        self.assertEqual(await duplicate.json(), {"id": RUN_ID, "imported": False})
        detail = await (await self.client.get(self.detail_url)).json()
        self.assertEqual(detail["target_name"], record["target_name"])
        self.assertEqual(detail["log_tail"], "first")
        self.assertEqual(len((await (await self.client.get("/api/agentx")).json())["runs"]), 1)
        self.assertEqual([p.name for p in self.owner.agentx.directory.iterdir()], [RUN_ID])

    async def test_invalid_archive_leaves_no_record_or_artifacts(self):
        for data in (b"not a zip", zip_record({**make_record(), "status": "running"}),
                     zip_record({**make_record(), "id": "unknown"}),
                     zip_record(make_record(), {"unexpected.txt": b"not an AgentX artifact"})):
            self.assertEqual((await self.upload(data)).status, 400)
            await self.assert_empty()
        self.owner.agentx.save({**make_record(), "status": "cancelled"})
        self.assertEqual((await self.client.get(self.detail_url + "/archive")).status, 409)

    async def test_upload_and_expanded_limits_leave_no_partial_import(self):
        archive = zip_record(make_record(), {"harness.log": b"test log"})
        with patch("pybench.web.agentx.MAX_UPLOAD", len(archive) - 1):
            self.assertEqual((await self.upload(archive)).status, 413)

            async def chunked():
                yield archive[:100]
                yield archive[100:]

            self.assertEqual((await self.upload(chunked())).status, 413)
        with patch("pybench.web.agentx_archive.MAX_EXPANDED", 16):
            self.assertEqual((await self.upload(archive)).status, 413)
        await self.assert_empty()

    async def test_store_failure_rolls_back_published_artifacts(self):
        self.owner.db.execute("CREATE TRIGGER reject_import BEFORE INSERT ON agentx_harness_runs "
                              "BEGIN SELECT RAISE(ABORT,'fixture write error'); END")
        with self.assertLogs(level="ERROR"):
            response = await self.upload(zip_record(make_record(), {"harness.log": b"test log"}))
        self.assertEqual(response.status, 500)
        await self.assert_empty()
