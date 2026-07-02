import unittest

from frank1q22.server.routers.export import _order_timeline_events


def _event(event_id, kind, timestamp, *, intent_id=None, produced_fact_id=None, source_fact_ids=None):
    return {
        "id": event_id,
        "kind": kind,
        "timestamp": timestamp,
        "text": f"{kind}:{event_id}",
        "intent_id": intent_id,
        "produced_fact_id": produced_fact_id,
        "source_fact_ids": source_fact_ids or [],
    }


class TestTimelineCausalOrdering(unittest.TestCase):
    def test_same_timestamp_keeps_declare_before_conclude(self):
        # All four events share one timestamp (the second-granularity collision
        # this change guards against). Insertion order is intentionally scrambled
        # so a naive (timestamp, id) sort would place a conclusion first.
        ts = "2026-01-01T00:00:01.000Z"
        events = [
            _event(0, "intent_concluded", ts, intent_id="i001", produced_fact_id="f001", source_fact_ids=["origin"]),
            _event(1, "intent_declared", ts, intent_id="i001", source_fact_ids=["origin"]),
        ]
        ordered = [e["id"] for e in _order_timeline_events(events)]
        self.assertLess(ordered.index(1), ordered.index(0))

    def test_producer_before_consumer_within_bucket(self):
        ts = "2026-01-01T00:00:02.000Z"
        # i002 consumes f001, which is produced by i001's conclusion. Even when
        # the consuming declaration is inserted before the producer, the
        # producer must come first.
        events = [
            _event(0, "intent_declared", ts, intent_id="i002", source_fact_ids=["f001"]),
            _event(1, "intent_declared", ts, intent_id="i001", source_fact_ids=["origin"]),
            _event(2, "intent_concluded", ts, intent_id="i001", produced_fact_id="f001", source_fact_ids=["origin"]),
        ]
        ordered = [e["id"] for e in _order_timeline_events(events)]
        # producer conclusion (id 2) must precede consumer declaration (id 0)
        self.assertLess(ordered.index(2), ordered.index(0))
        # declaration of i001 (id 1) must precede its own conclusion (id 2)
        self.assertLess(ordered.index(1), ordered.index(2))

    def test_distinct_timestamps_sort_chronologically(self):
        events = [
            _event(0, "intent_concluded", "2026-01-01T00:00:03.500Z", intent_id="i001", produced_fact_id="f001"),
            _event(1, "project_created", "2026-01-01T00:00:01.000Z"),
            _event(2, "intent_declared", "2026-01-01T00:00:02.250Z", intent_id="i001"),
        ]
        ordered = [e["id"] for e in _order_timeline_events(events)]
        self.assertEqual(ordered, [1, 2, 0])

    def test_external_feedback_orders_after_its_declaration(self):
        ts = "2026-01-01T00:00:04.000Z"
        events = [
            _event(0, "external_feedback", ts, intent_id="i009", produced_fact_id="f008", source_fact_ids=["f005"]),
            _event(1, "intent_declared", ts, intent_id="i009", source_fact_ids=["f005"]),
        ]
        ordered = [e["id"] for e in _order_timeline_events(events)]
        self.assertLess(ordered.index(1), ordered.index(0))


if __name__ == "__main__":
    unittest.main()
