from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from frank1q22.dispatcher.config import ContainerConfig
from frank1q22.dispatcher.runtime.containers import ContainerManager


def _local_config(tmp: str, *, per_task: bool) -> ContainerConfig:
    return ContainerConfig(
        mode="local",
        image="unused:latest",
        network_mode="host",
        completed_action="stop",
        local_workdir=tmp,
        per_task=per_task,
    )


class LocalContainerManagerTests(unittest.TestCase):
    def test_per_task_disabled_in_local_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = ContainerManager(_local_config(tmp, per_task=True))
            self.assertFalse(manager.per_task)

    def test_acquire_returns_project_container_and_release_is_noop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = ContainerManager(_local_config(tmp, per_task=True))
            name = manager.acquire_container("proj_001", "task123")
            self.assertEqual(name, manager.container_name("proj_001"))
            self.assertTrue((Path(tmp) / "proj_001").exists())
            manager.release_container(name)
            self.assertTrue((Path(tmp) / "proj_001").exists())

    def test_ensure_phase_container_returns_project_container(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = ContainerManager(_local_config(tmp, per_task=False))
            name = manager.acquire_container("proj_001", "task123")
            again = manager.ensure_phase_container("proj_001", name)
            self.assertEqual(again, name)

    def test_read_text_file_roundtrip_local(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = ContainerManager(_local_config(tmp, per_task=False))
            manager.acquire_container("proj_001", "t")
            manager.write_text_file("proj_001", "/tmp/result.json", '{"ok": true}')
            self.assertEqual(manager.read_text_file("proj_001", "/tmp/result.json"), '{"ok": true}')
            self.assertIsNone(manager.read_text_file("proj_001", "/tmp/missing.json"))


if __name__ == "__main__":
    unittest.main()
