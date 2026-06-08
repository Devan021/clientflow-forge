from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from clientflow_forge import agent, dashboard


class DashboardBackendTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.original_agent_paths = {
            "INBOX": agent.INBOX,
            "PROCESSING": agent.PROCESSING,
            "COMPLETED": agent.COMPLETED,
            "FAILED": agent.FAILED,
            "OUTBOX": agent.OUTBOX,
            "LOGS": agent.LOGS,
            "REPORTS": agent.REPORTS,
            "EXPORTS": agent.EXPORTS,
        }
        self.original_dashboard_run_dirs = dashboard.RUN_DIRS
        self.original_dashboard_runtime_dirs = dashboard.RUNTIME_DIRS

        for name in self.original_agent_paths:
            setattr(agent, name, self.root / name.lower())
        dashboard.RUN_DIRS = {
            "processing": agent.PROCESSING,
            "completed": agent.COMPLETED,
            "failed": agent.FAILED,
        }
        dashboard.RUNTIME_DIRS = [
            agent.INBOX,
            agent.PROCESSING,
            agent.COMPLETED,
            agent.FAILED,
            agent.OUTBOX,
            agent.REPORTS,
            agent.LOGS,
            agent.EXPORTS,
        ]
        agent.ensure_runtime_dirs()

    def tearDown(self) -> None:
        for name, path in self.original_agent_paths.items():
            setattr(agent, name, path)
        dashboard.RUN_DIRS = self.original_dashboard_run_dirs
        dashboard.RUNTIME_DIRS = self.original_dashboard_runtime_dirs
        self.temp_dir.cleanup()

    def test_queue_document_writes_unique_files(self) -> None:
        first = dashboard.queue_document({"filename": "client.md", "content": "# TRD"})
        second = dashboard.queue_document({"filename": "client.md", "content": "# TRD again"})

        self.assertEqual(first["queued"], "client.md")
        self.assertEqual(second["queued"], "client-2.md")
        self.assertTrue((agent.INBOX / "client.md").exists())
        self.assertTrue((agent.INBOX / "client-2.md").exists())

    def test_artifacts_and_export_include_run_files(self) -> None:
        run_id = "20260609-client-abc123"
        run_dir = agent.COMPLETED / run_id
        stages = run_dir / "stages"
        stages.mkdir(parents=True)
        (run_dir / "run-manifest.json").write_text(json.dumps({"state": "completed"}), encoding="utf-8")
        (run_dir / "events.jsonl").write_text(json.dumps({"event": "completed"}) + "\n", encoding="utf-8")
        (stages / "01-result.json").write_text("{}", encoding="utf-8")
        (agent.REPORTS / f"{run_id}.report.md").write_text("# Report", encoding="utf-8")
        (agent.OUTBOX / f"{run_id}.workflow.json").write_text("{}", encoding="utf-8")

        artifacts = dashboard.run_artifacts(run_id)
        keys = {item["key"] for item in artifacts["artifacts"]}
        exported = dashboard.export_run(run_id)

        self.assertTrue(artifacts["ok"])
        self.assertIn("run/stages/01-result.json", keys)
        self.assertIn("report", keys)
        self.assertIn("workflow", keys)
        self.assertTrue(exported["ok"])
        with zipfile.ZipFile(agent.EXPORTS / exported["archive"]) as zf:
            names = set(zf.namelist())
        self.assertIn(f"{run_id}/run/stages/01-result.json", names)
        self.assertIn(f"{run_id}/reports/{run_id}.report.md", names)
        self.assertIn(f"{run_id}/outbox/{run_id}.workflow.json", names)

    def test_artifact_path_blocks_traversal(self) -> None:
        run_id = "20260609-client-abc123"
        (agent.COMPLETED / run_id).mkdir(parents=True)

        self.assertIsNone(dashboard.resolve_artifact(run_id, "run/../secret.txt"))


if __name__ == "__main__":
    unittest.main()
