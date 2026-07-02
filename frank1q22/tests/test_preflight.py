from __future__ import annotations

import unittest

from frank1q22.dispatcher.ctf.classify import CLASSIFY_MARKER
from frank1q22.dispatcher.ctf.preflight import (
    ClassifyPlugin,
    WebProbePlugin,
    default_preflight_plugins,
)
from frank1q22.dispatcher.tasks.common import INTENT_WORKSPACE_ROOT, intent_workspace_dir
from frank1q22.server.models import Fact, Hint, Intent, ProjectDetail, ProjectMeta


def _project(facts, intents=None, hints=None) -> ProjectDetail:
    return ProjectDetail(
        project=ProjectMeta(
            id="proj_001",
            title="demo",
            status="active",
            created_at="2026-01-01T00:00:00Z",
        ),
        facts=facts,
        intents=intents or [],
        hints=hints or [],
    )


class PreflightRegistryTests(unittest.TestCase):
    def test_default_registry_order(self) -> None:
        names = [plugin.name for plugin in default_preflight_plugins()]
        self.assertEqual(names, ["classify", "web_probe"])

    def test_classify_emits_marked_hint_for_binary_origin(self) -> None:
        project = _project([Fact(id="origin", description="/home/kali/vuln.elf"), Fact(id="goal", description="读取 flag")])
        result = ClassifyPlugin().produce(project, config=None)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(len(result.hints), 1)
        self.assertTrue(result.hints[0].startswith(CLASSIFY_MARKER))
        self.assertEqual(result.category, "pwn")

    def test_classify_defers_web_origin_without_hint(self) -> None:
        project = _project([Fact(id="origin", description="http://target.local/"), Fact(id="goal", description="拿 flag")])
        result = ClassifyPlugin().produce(project, config=None)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.hints, [])
        self.assertEqual(result.category, "web")

    def test_classify_already_recorded_when_marker_present(self) -> None:
        project = _project(
            [Fact(id="origin", description="x.elf"), Fact(id="goal", description="g")],
            hints=[Hint(id="h1", content=f"{CLASSIFY_MARKER} prior", creator="dispatcher.classify", created_at="2026-01-01T00:00:00Z")],
        )
        self.assertTrue(ClassifyPlugin().already_recorded(project))

    def test_web_probe_already_recorded_by_creator(self) -> None:
        project = _project(
            [Fact(id="origin", description="http://x/"), Fact(id="goal", description="g")],
            intents=[
                Intent(
                    id="i1",
                    from_=["origin"],
                    to=None,
                    description="dispatcher web autoprobe",
                    creator="dispatcher.autoprobe",
                    worker=None,
                    created_at="2026-01-01T00:00:00Z",
                    concluded_at=None,
                )
            ],
        )
        self.assertTrue(WebProbePlugin().already_recorded(project))


class IntentWorkspaceTests(unittest.TestCase):
    def test_sanitizes_intent_id(self) -> None:
        path = intent_workspace_dir("i001")
        self.assertEqual(path, f"{INTENT_WORKSPACE_ROOT}/intent-i001")

    def test_strips_unsafe_characters(self) -> None:
        path = intent_workspace_dir("proj/../weird id")
        self.assertTrue(path.startswith(f"{INTENT_WORKSPACE_ROOT}/intent-"))
        self.assertNotIn("/../", path)
        self.assertNotIn(" ", path)


if __name__ == "__main__":
    unittest.main()
