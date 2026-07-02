from __future__ import annotations

import unittest

import yaml

from frank1q22.dispatcher.graph_context import build_focused_graph_yaml
from frank1q22.server.models import Fact, Hint, Intent, ProjectDetail, ProjectMeta


def _project(facts, intents, hints=None) -> ProjectDetail:
    return ProjectDetail(
        project=ProjectMeta(
            id="proj_001",
            title="demo",
            status="active",
            created_at="2026-01-01T00:00:00Z",
        ),
        facts=facts,
        intents=intents,
        hints=hints or [],
    )


def _fact(fid: str, desc: str | None = None) -> Fact:
    return Fact(id=fid, description=desc or f"fact {fid}")


def _intent(iid, sources, to, *, worker=None) -> Intent:
    return Intent(
        id=iid,
        from_=sources,
        to=to,
        description=f"intent {iid}",
        creator="agent",
        worker=worker,
        created_at="2026-01-01T00:00:00Z",
        concluded_at="2026-01-01T00:01:00Z" if to is not None else None,
    )


class GraphContextTests(unittest.TestCase):
    def test_small_graph_keeps_everything_without_note(self) -> None:
        facts = [_fact("origin"), _fact("goal"), _fact("f001"), _fact("f002")]
        intents = [_intent("i1", ["origin"], "f001"), _intent("i2", ["f001"], None)]
        project = _project(facts, intents)

        text = build_focused_graph_yaml(
            project, focus_intent=intents[1], max_facts=80, recent_facts=12
        )
        data = yaml.safe_load(text)

        fact_ids = {fact["id"] for fact in data["facts"]}
        self.assertEqual(fact_ids, {"origin", "goal", "f001", "f002"})
        self.assertNotIn("note", data)

    def test_large_graph_keeps_lineage_and_frontier_drops_unrelated(self) -> None:
        facts = [_fact(fid) for fid in ("origin", "goal", "f001", "f002", "f003", "f004", "f005")]
        focus = _intent("iF", ["f003"], None)
        intents = [
            _intent("i1", ["origin"], "f001"),
            _intent("i2", ["f001"], "f002"),
            _intent("i3", ["f002"], "f003"),
            _intent("i4", ["origin"], "f004"),  # unrelated branch
            _intent("i5", ["f004"], "f005"),
            focus,
            _intent("iO", ["f005"], None),  # other open frontier
        ]
        project = _project(facts, intents)

        text = build_focused_graph_yaml(
            project, focus_intent=focus, max_facts=3, recent_facts=0
        )
        data = yaml.safe_load(text)
        fact_ids = {fact["id"] for fact in data["facts"]}

        # lineage of focus + frontier sources + origin/goal are mandatory
        self.assertEqual(fact_ids, {"origin", "goal", "f001", "f002", "f003", "f005"})
        self.assertNotIn("f004", fact_ids)
        self.assertIn("note", data)
        self.assertIn("2 earlier concluded", data["note"])

        # concluded edges into dropped facts are omitted; open frontier intents kept
        rendered = {(tuple(i["from"]), i["to"]) for i in data["intents"]}
        self.assertIn((("f003",), None), rendered)
        self.assertIn((("f005",), None), rendered)
        self.assertNotIn((("origin",), "f004"), rendered)

    def test_recent_facts_fill_remaining_budget(self) -> None:
        facts = [_fact("origin"), _fact("goal")] + [_fact(f"f{n:03d}") for n in range(1, 11)]
        project = _project(facts, [])

        text = build_focused_graph_yaml(
            project, focus_intent=None, max_facts=4, recent_facts=10
        )
        data = yaml.safe_load(text)
        fact_ids = {fact["id"] for fact in data["facts"]}

        self.assertEqual(fact_ids, {"origin", "goal", "f010", "f009"})
        self.assertIn("note", data)

    def test_hints_are_preserved(self) -> None:
        facts = [_fact("origin"), _fact("goal")]
        hints = [Hint(id="h001", content="look at web", creator="op", created_at="2026-01-01T00:00:00Z")]
        project = _project(facts, [], hints)

        text = build_focused_graph_yaml(
            project, focus_intent=None, max_facts=80, recent_facts=12
        )
        data = yaml.safe_load(text)
        self.assertEqual(data["hints"][0]["content"], "look at web")


if __name__ == "__main__":
    unittest.main()
