from __future__ import annotations

import argparse
import json
import subprocess
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from clientflow_forge import agent


ROOT = agent.ROOT
RUN_DIRS = {
    "processing": agent.PROCESSING,
    "completed": agent.COMPLETED,
    "failed": agent.FAILED,
}


def read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def latest_log_lines(limit: int = 80) -> list[str]:
    path = agent.LOGS / "agent.log"
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    return lines[-limit:]


def run_summary(run_dir: Path, state: str) -> dict[str, Any]:
    config = agent.load_config()
    report_path = agent.REPORTS / f"{run_dir.name}.report.md"
    deployment_path = run_dir / "deployment.json"
    error_path = run_dir / "error.txt"
    brief_path = run_dir / "brief.json"
    stages_dir = run_dir / "stages"
    deployment = read_json(deployment_path)
    brief = read_json(brief_path)
    stage_files = []
    if stages_dir.exists():
        stage_files = [
            {"name": item.name, "size": item.stat().st_size}
            for item in sorted(stages_dir.iterdir())
            if item.is_file()
        ]
    report = report_path.read_text(encoding="utf-8", errors="ignore") if report_path.exists() else ""
    workflow_name = deployment.get("name")
    provider = ""
    if report:
        for line in report.splitlines():
            if line.startswith("- Provider:"):
                provider = line.split(":", 1)[1].strip()
            if line.startswith("- Workflow:") and not workflow_name:
                workflow_name = line.split(":", 1)[1].strip()
    source_files = [
        item.name
        for item in run_dir.iterdir()
        if item.is_file() and item.suffix.lower() in config.get("allowed_extensions", [])
    ]
    return {
        "id": run_dir.name,
        "state": state,
        "updated": run_dir.stat().st_mtime,
        "source_files": source_files,
        "client": brief.get("client_name", ""),
        "workflow_name": workflow_name or "",
        "provider": provider,
        "n8n_id": deployment.get("id", ""),
        "active": deployment.get("active", False),
        "stage_count": len(stage_files),
        "stages": stage_files,
        "has_report": report_path.exists(),
        "has_workflow": (agent.OUTBOX / f"{run_dir.name}.workflow.json").exists(),
        "error": error_path.read_text(encoding="utf-8", errors="ignore") if error_path.exists() else "",
    }


def collect_status() -> dict[str, Any]:
    for folder in [agent.INBOX, agent.PROCESSING, agent.COMPLETED, agent.FAILED, agent.OUTBOX, agent.REPORTS, agent.LOGS]:
        folder.mkdir(parents=True, exist_ok=True)
    runs: list[dict[str, Any]] = []
    for state, folder in RUN_DIRS.items():
        if folder.exists():
            runs.extend(
                run_summary(item, state)
                for item in folder.iterdir()
                if item.is_dir()
            )
    runs.sort(key=lambda item: item["updated"], reverse=True)
    return {
        "root": str(ROOT),
        "counts": {
            "inbox": len([item for item in agent.INBOX.iterdir() if item.is_file() and not item.name.startswith(".")]),
            "processing": len([item for item in agent.PROCESSING.iterdir() if item.is_dir()]),
            "completed": len([item for item in agent.COMPLETED.iterdir() if item.is_dir()]),
            "failed": len([item for item in agent.FAILED.iterdir() if item.is_dir()]),
            "outbox": len([item for item in agent.OUTBOX.iterdir() if item.suffix == ".json"]),
            "reports": len([item for item in agent.REPORTS.iterdir() if item.suffix == ".md"]),
        },
        "runs": runs[:30],
        "logs": latest_log_lines(),
    }


def safe_run_dir(run_id: str) -> tuple[str, Path] | None:
    clean = Path(run_id).name
    for state, folder in RUN_DIRS.items():
        candidate = folder / clean
        if candidate.exists() and candidate.is_dir():
            return state, candidate
    return None


def retry_failed_run(run_id: str) -> dict[str, Any]:
    found = safe_run_dir(run_id)
    if not found or found[0] != "failed":
        return {"ok": False, "error": "failed run not found"}
    _, run_dir = found
    config = agent.load_config()
    for item in run_dir.iterdir():
        if item.is_file() and item.suffix.lower() in config.get("allowed_extensions", []):
            destination = agent.INBOX / item.name
            counter = 2
            while destination.exists():
                destination = agent.INBOX / f"{item.stem}-retry-{counter}{item.suffix}"
                counter += 1
            destination.write_bytes(item.read_bytes())
            return {"ok": True, "queued": destination.name}
    return {"ok": False, "error": "no retryable source file found"}


def start_agent_once() -> dict[str, Any]:
    command = [sys.executable, str(Path(agent.__file__).resolve()), "once"]
    subprocess.Popen(command, cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"ok": True, "command": " ".join(command)}


def json_response(handler: BaseHTTPRequestHandler, status: int, payload: Any) -> None:
    body = json.dumps(payload, indent=2).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def text_response(handler: BaseHTTPRequestHandler, status: int, body: str, content_type: str = "text/plain") -> None:
    data = body.encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", f"{content_type}; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "ClientFlowForgeDashboard/0.2"

    def log_message(self, fmt: str, *args: object) -> None:
        agent.log(f"dashboard {self.address_string()} - {fmt % args}")

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        if parsed.path == "/":
            text_response(self, 200, DASHBOARD_HTML, "text/html")
            return
        if parsed.path == "/api/status":
            json_response(self, 200, collect_status())
            return
        if parsed.path == "/api/report":
            run_id = query.get("run_id", [""])[0]
            found = safe_run_dir(run_id)
            if not found:
                json_response(self, 404, {"error": "run not found"})
                return
            report = agent.REPORTS / f"{Path(run_id).name}.report.md"
            if not report.exists():
                json_response(self, 404, {"error": "report not found"})
                return
            text_response(self, 200, report.read_text(encoding="utf-8", errors="ignore"))
            return
        if parsed.path == "/api/workflow":
            run_id = Path(query.get("run_id", [""])[0]).name
            workflow = agent.OUTBOX / f"{run_id}.workflow.json"
            if not workflow.exists():
                json_response(self, 404, {"error": "workflow not found"})
                return
            text_response(self, 200, workflow.read_text(encoding="utf-8", errors="ignore"), "application/json")
            return
        json_response(self, 404, {"error": "not found"})

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0") or "0")
        body = {}
        if length:
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                body = {}
        if parsed.path == "/api/run-once":
            json_response(self, 200, start_agent_once())
            return
        if parsed.path == "/api/retry":
            json_response(self, 200, retry_failed_run(str(body.get("run_id", ""))))
            return
        json_response(self, 404, {"error": "not found"})


DASHBOARD_HTML = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>ClientFlow Forge</title>
  <style>
    :root {
      color-scheme: dark;
      --bg: #0f1217;
      --panel: #171d26;
      --panel-2: #111720;
      --line: #2b3542;
      --text: #edf2f7;
      --muted: #9aa8b7;
      --green: #58d68d;
      --amber: #f2c86b;
      --red: #ff6b6b;
      --blue: #64a8ff;
    }
    * { box-sizing: border-box; }
    body { margin: 0; font-family: Inter, ui-sans-serif, system-ui, Segoe UI, sans-serif; background: var(--bg); color: var(--text); letter-spacing: 0; }
    header { display: flex; align-items: center; justify-content: space-between; gap: 16px; padding: 18px 24px; border-bottom: 1px solid var(--line); background: #121821; }
    h1 { margin: 0; font-size: 20px; }
    main { padding: 18px 24px 32px; display: grid; gap: 16px; }
    section { display: grid; gap: 12px; }
    h2 { margin: 0; font-size: 15px; color: #d8e2ed; text-transform: uppercase; }
    .muted { color: var(--muted); }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; }
    .panel { background: var(--panel); border: 1px solid var(--line); border-radius: 8px; padding: 14px; min-width: 0; }
    .metric { font-size: 28px; font-weight: 800; margin-top: 6px; }
    button, a.button { border: 1px solid var(--line); background: #1d2632; color: var(--text); padding: 9px 12px; border-radius: 7px; text-decoration: none; cursor: pointer; }
    button:hover, a.button:hover { border-color: var(--blue); }
    .primary { background: #1f5fbf; border-color: #3b82f6; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th, td { text-align: left; padding: 10px 8px; border-bottom: 1px solid var(--line); vertical-align: top; }
    th { color: var(--muted); font-weight: 600; }
    .pill { border: 1px solid var(--line); border-radius: 999px; padding: 3px 8px; display: inline-flex; font-size: 12px; }
    .completed { color: var(--green); }
    .failed { color: var(--red); }
    .processing { color: var(--amber); }
    pre { background: #080b10; border: 1px solid var(--line); border-radius: 8px; padding: 12px; white-space: pre-wrap; overflow: auto; max-height: 360px; color: #c6d0da; }
    .layout { display: grid; grid-template-columns: minmax(0, 1.4fr) minmax(320px, .6fr); gap: 12px; }
    @media (max-width: 860px) { header { align-items: flex-start; flex-direction: column; } main { padding: 14px; } .layout { grid-template-columns: 1fr; } table { display: block; overflow-x: auto; } }
  </style>
</head>
<body>
  <header>
    <div>
      <h1>ClientFlow Forge</h1>
      <div class="muted" id="root"></div>
    </div>
    <div>
      <button class="primary" onclick="runOnce()">Run once</button>
      <button onclick="refresh()">Refresh</button>
    </div>
  </header>
  <main>
    <section>
      <h2>Queue</h2>
      <div class="grid" id="counts"></div>
    </section>
    <section class="layout">
      <div class="panel">
        <h2>Runs</h2>
        <table>
          <thead><tr><th>Status</th><th>Run</th><th>Workflow</th><th>Provider</th><th>n8n</th><th></th></tr></thead>
          <tbody id="runs"></tbody>
        </table>
      </div>
      <div class="panel">
        <h2>Latest Log</h2>
        <pre id="logs"></pre>
      </div>
    </section>
    <section class="layout">
      <div class="panel">
        <h2>Report</h2>
        <pre id="report">Select a run.</pre>
      </div>
      <div class="panel">
        <h2>Workflow JSON</h2>
        <pre id="workflow">Select a run.</pre>
      </div>
    </section>
  </main>
  <script>
    let state = {};
    const esc = (value) => String(value ?? "").replace(/[&<>"']/g, c => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", "\"":"&quot;", "'":"&#39;" }[c]));
    async function api(path, options) {
      const res = await fetch(path, options);
      const text = await res.text();
      try { return JSON.parse(text); } catch { return text; }
    }
    async function refresh() {
      state = await api("/api/status");
      document.getElementById("root").textContent = state.root || "";
      document.getElementById("counts").innerHTML = Object.entries(state.counts || {}).map(([key, value]) => `<div class="panel"><div class="muted">${esc(key)}</div><div class="metric">${esc(value)}</div></div>`).join("");
      document.getElementById("runs").innerHTML = (state.runs || []).map(run => `
        <tr>
          <td><span class="${esc(run.state)}">${esc(run.state)}</span></td>
          <td><code>${esc(run.id)}</code><div class="muted">${esc((run.source_files || []).join(", "))}</div></td>
          <td>${esc(run.workflow_name || run.client || "")}</td>
          <td>${esc(run.provider || "")}</td>
          <td>${run.n8n_id ? `<span class="pill">${esc(run.n8n_id)}</span>` : ""}</td>
          <td>
            ${run.has_report ? `<button onclick="showReport('${esc(run.id)}')">Report</button>` : ""}
            ${run.has_workflow ? `<button onclick="showWorkflow('${esc(run.id)}')">JSON</button>` : ""}
            ${run.state === "failed" ? `<button onclick="retryRun('${esc(run.id)}')">Retry</button>` : ""}
          </td>
        </tr>`).join("");
      document.getElementById("logs").textContent = (state.logs || []).join("\n");
    }
    async function showReport(runId) {
      document.getElementById("report").textContent = await api("/api/report?run_id=" + encodeURIComponent(runId));
    }
    async function showWorkflow(runId) {
      const value = await api("/api/workflow?run_id=" + encodeURIComponent(runId));
      document.getElementById("workflow").textContent = typeof value === "string" ? value : JSON.stringify(value, null, 2);
    }
    async function retryRun(runId) {
      await api("/api/retry", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({ run_id: runId }) });
      await refresh();
    }
    async function runOnce() {
      await api("/api/run-once", { method: "POST" });
      await refresh();
    }
    refresh();
    setInterval(refresh, 5000);
  </script>
</body>
</html>
"""


def run_server(host: str, port: int) -> None:
    server = ThreadingHTTPServer((host, port), DashboardHandler)
    print(f"ClientFlow Forge dashboard: http://{host}:{port}")
    server.serve_forever()


def main() -> int:
    parser = argparse.ArgumentParser(description="ClientFlow Forge dashboard")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8788)
    args = parser.parse_args()
    run_server(args.host, args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
