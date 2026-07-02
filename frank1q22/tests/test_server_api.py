"""Integration tests for the server protocol via FastAPI TestClient.

These exercise the graph lifecycle end to end (create -> intent -> heartbeat ->
conclude -> complete -> reopen) plus the claim/timeout 403/409 semantics, the
ETag/304 conditional GET, the optional API-token middleware, and /health. The
protocol is the core contract of the whole system and previously had no
endpoint-level coverage.
"""

import importlib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from frank1q22.server import db


def _fresh_app(tmpdir: str):
    # Point the module-global DB at a fresh file, then reload app so its
    # lifespan/routers bind to the reconfigured database.
    db._db_path = None  # noqa: SLF001 - test reset of module singleton
    db.configure(Path(tmpdir) / "api.db")
    from frank1q22.server import app as app_module
    importlib.reload(app_module)
    return app_module.app


class ServerApiTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.app = _fresh_app(self._tmp.name)
        self.client = TestClient(self.app)

    def _create_project(self, title="t", origin="http://x/?id=1", goal="get flag"):
        r = self.client.post("/projects", json={"title": title, "origin": origin, "goal": goal})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["project"]["id"]


class TestLifecycle(ServerApiTestBase):
    def test_full_solve_lifecycle(self):
        pid = self._create_project()

        # declare + claim an intent (creation returns 201)
        r = self.client.post(f"/projects/{pid}/intents", json={
            "from": ["origin"], "description": "probe", "creator": "w1", "worker": "w1"})
        self.assertEqual(r.status_code, 201, r.text)
        iid = r.json()["id"]

        # heartbeat keeps the claim
        r = self.client.post(f"/projects/{pid}/intents/{iid}/heartbeat", json={"worker": "w1"})
        self.assertEqual(r.status_code, 200, r.text)

        # conclude produces a fact
        r = self.client.post(f"/projects/{pid}/intents/{iid}/conclude", json={
            "worker": "w1", "description": "found sqli", "verified": True, "type": "flag"})
        self.assertEqual(r.status_code, 200, r.text)
        fid = r.json()["fact"]["id"]

        # complete against that fact -> project completed
        r = self.client.post(f"/projects/{pid}/complete", json={
            "from": [fid], "description": "satisfies goal", "worker": "w1"})
        self.assertEqual(r.status_code, 200, r.text)

        detail = self.client.get(f"/projects/{pid}").json()
        self.assertEqual(detail["project"]["status"], "completed")

        # writes are rejected on a completed project
        r = self.client.post(f"/projects/{pid}/intents", json={
            "from": ["origin"], "description": "late", "creator": "w1"})
        self.assertEqual(r.status_code, 403)

        # reopen reactivates and records external_feedback
        r = self.client.post(f"/projects/{pid}/reopen", json={
            "description": "flag was wrong", "creator": "judge"})
        self.assertEqual(r.status_code, 200, r.text)
        detail = self.client.get(f"/projects/{pid}").json()
        self.assertEqual(detail["project"]["status"], "active")
        self.assertTrue(any(i["description"] == "external_feedback" for i in detail["intents"]))

    def test_claim_conflict_returns_409(self):
        pid = self._create_project()
        r = self.client.post(f"/projects/{pid}/intents", json={
            "from": ["origin"], "description": "probe", "creator": "w1", "worker": "w1"})
        iid = r.json()["id"]
        # a different worker cannot steal a live claim
        r = self.client.post(f"/projects/{pid}/intents/{iid}/heartbeat", json={"worker": "w2"})
        self.assertEqual(r.status_code, 409)

    def test_stopped_project_blocks_writes(self):
        pid = self._create_project()
        r = self.client.put(f"/projects/{pid}/status", json={"status": "stopped"})
        self.assertEqual(r.status_code, 200, r.text)
        r = self.client.post(f"/projects/{pid}/intents", json={
            "from": ["origin"], "description": "x", "creator": "w1"})
        self.assertEqual(r.status_code, 403)

    def test_goal_cannot_be_intent_source(self):
        pid = self._create_project()
        r = self.client.post(f"/projects/{pid}/intents", json={
            "from": ["goal"], "description": "bad", "creator": "w1"})
        self.assertEqual(r.status_code, 400)


class TestConditionalGet(ServerApiTestBase):
    def test_etag_304_roundtrip(self):
        pid = self._create_project()
        r = self.client.get(f"/projects/{pid}")
        self.assertEqual(r.status_code, 200)
        etag = r.headers.get("ETag")
        self.assertTrue(etag)

        # unchanged -> 304
        r2 = self.client.get(f"/projects/{pid}", headers={"If-None-Match": etag})
        self.assertEqual(r2.status_code, 304)

        # a write changes the graph -> new etag, 200
        self.client.post(f"/projects/{pid}/intents", json={
            "from": ["origin"], "description": "probe", "creator": "w1"})
        r3 = self.client.get(f"/projects/{pid}", headers={"If-None-Match": etag})
        self.assertEqual(r3.status_code, 200)
        self.assertNotEqual(r3.headers.get("ETag"), etag)


class TestHealth(ServerApiTestBase):
    def test_health_ok(self):
        r = self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "ok")


class TestEvents(ServerApiTestBase):
    """Drives the SSE async generator directly with a fake Request instead of
    the TestClient stream: the sync client serves the infinite stream on a
    single anyio portal, so iterating/closing it from the same thread can
    deadlock. Pulling frames from the generator and flipping is_disconnected
    exercises the same code deterministically."""

    def _collect(self, project_id, *, max_frames, mutate_after=None):
        import asyncio
        from frank1q22.server.routers import events as events_module

        original = events_module._POLL_INTERVAL_SECONDS
        events_module._POLL_INTERVAL_SECONDS = 0.0
        self.addCleanup(lambda: setattr(events_module, "_POLL_INTERVAL_SECONDS", original))

        state = {"frames": 0, "disconnect": False}

        class FakeRequest:
            async def is_disconnected(self_inner):
                return state["disconnect"]

        async def run():
            frames = []
            # Call the route function directly to get the StreamingResponse, then
            # iterate its body generator.
            response = await events_module.project_events(project_id, FakeRequest())
            agen = response.body_iterator
            async for chunk in agen:
                frames.append(chunk)
                state["frames"] += 1
                if mutate_after is not None and state["frames"] == mutate_after:
                    mutate_after_cb()
                if state["frames"] >= max_frames:
                    state["disconnect"] = True
                    break
            await agen.aclose()
            return frames

        def mutate_after_cb():
            self.client.post(f"/projects/{project_id}/intents", json={
                "from": ["origin"], "description": "probe", "creator": "w1"})

        return asyncio.run(run())

    def test_stream_first_frame_is_change(self):
        pid = self._create_project()
        frames = self._collect(pid, max_frames=1)
        self.assertTrue(frames)
        self.assertIn("event: change", frames[0])

    def test_stream_emits_change_after_mutation(self):
        pid = self._create_project()
        frames = self._collect(pid, max_frames=6, mutate_after=2)
        joined = "".join(frames)
        # first change (baseline) + a later change once the intent is added
        self.assertGreaterEqual(joined.count("event: change"), 2)

    def test_version_none_for_missing_project(self):
        from frank1q22.server.routers.events import _current_version
        self.assertIsNone(_current_version("proj_does_not_exist"))


class TestApiToken(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def _client_with_token(self, token: str | None):
        import os
        if token is None:
            os.environ.pop("FRANK1Q22_API_TOKEN", None)
        else:
            os.environ["FRANK1Q22_API_TOKEN"] = token
        self.addCleanup(lambda: os.environ.pop("FRANK1Q22_API_TOKEN", None))
        app = _fresh_app(self._tmp.name)
        return TestClient(app)

    def test_token_required_when_configured(self):
        client = self._client_with_token("s3cret")
        # API route without token -> 401
        self.assertEqual(client.get("/projects").status_code, 401)
        # health stays open so the UI can load and probes work
        self.assertEqual(client.get("/health").status_code, 200)
        # correct token passes
        self.assertEqual(
            client.get("/projects", headers={"Authorization": "Bearer s3cret"}).status_code,
            200,
        )
        # wrong token rejected
        self.assertEqual(
            client.get("/projects", headers={"X-API-Token": "nope"}).status_code,
            401,
        )

    def test_no_token_is_open(self):
        client = self._client_with_token(None)
        self.assertEqual(client.get("/projects").status_code, 200)


if __name__ == "__main__":
    unittest.main()
