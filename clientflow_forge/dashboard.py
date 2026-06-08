from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import subprocess
import sys
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from shutil import which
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
RUNTIME_DIRS = [agent.INBOX, agent.PROCESSING, agent.COMPLETED, agent.FAILED, agent.OUTBOX, agent.REPORTS, agent.LOGS, agent.EXPORTS]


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


def sanitize_config(config: dict[str, Any]) -> dict[str, Any]:
    safe = dict(config)
    if safe.get("bridge_dir"):
        safe["bridge_dir"] = "configured"
    safe["n8n_api_key"] = "set" if bool(os.environ.get("N8N_API_KEY")) else "not set"
    return safe


def read_events(run_dir: Path, limit: int = 80) -> list[dict[str, Any]]:
    path = run_dir / "events.jsonl"
    if not path.exists():
        return []
    events = []
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines()[-limit:]:
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events


def run_summary(run_dir: Path, state: str) -> dict[str, Any]:
    config = agent.load_config()
    manifest = read_json(run_dir / "run-manifest.json")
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
        "state": manifest.get("state", state),
        "updated": run_dir.stat().st_mtime,
        "created_at": manifest.get("created_at", ""),
        "updated_at": manifest.get("updated_at", ""),
        "last_event": manifest.get("last_event", ""),
        "source_files": source_files,
        "client": manifest.get("client_name") or brief.get("client_name", ""),
        "workflow_name": manifest.get("workflow_name") or workflow_name or "",
        "provider": manifest.get("provider") or provider,
        "n8n_id": manifest.get("deployment_id") or deployment.get("id", ""),
        "active": manifest.get("active", deployment.get("active", False)),
        "stage_count": len(stage_files),
        "stages": stage_files,
        "has_report": report_path.exists(),
        "has_workflow": (agent.OUTBOX / f"{run_dir.name}.workflow.json").exists(),
        "error": manifest.get("error") or (error_path.read_text(encoding="utf-8", errors="ignore") if error_path.exists() else ""),
        "manifest": manifest,
    }


def collect_status() -> dict[str, Any]:
    for folder in RUNTIME_DIRS:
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


def health_status() -> dict[str, Any]:
    config = agent.load_config()
    codex_command = os.environ.get("N8N_AGENT_CODEX_COMMAND", config.get("codex_command", "codex"))
    return {
        "ok": True,
        "root": str(ROOT),
        "config_path": str(agent.CONFIG_PATH),
        "runtime_dirs": {folder.name: folder.exists() for folder in RUNTIME_DIRS},
        "codex_command": codex_command,
        "codex_available": which(codex_command) is not None,
        "n8n_api_key": bool(os.environ.get("N8N_API_KEY")),
        "deploy_to_n8n": bool(config.get("deploy_to_n8n", False)),
        "counts": collect_status()["counts"],
    }


def safe_run_dir(run_id: str) -> tuple[str, Path] | None:
    clean = Path(run_id).name
    for state, folder in RUN_DIRS.items():
        candidate = folder / clean
        if candidate.exists() and candidate.is_dir():
            return state, candidate
    return None


def run_artifacts(run_id: str) -> dict[str, Any]:
    found = safe_run_dir(run_id)
    if not found:
        return {"ok": False, "error": "run not found"}
    state, run_dir = found
    artifacts: list[dict[str, Any]] = []
    for item in sorted(run_dir.rglob("*")):
        if item.is_file():
            rel = item.relative_to(run_dir).as_posix()
            artifacts.append({"key": f"run/{rel}", "name": rel, "group": "run", "size": item.stat().st_size})
    report = agent.REPORTS / f"{run_dir.name}.report.md"
    if report.exists():
        artifacts.append({"key": "report", "name": report.name, "group": "reports", "size": report.stat().st_size})
    workflow = agent.OUTBOX / f"{run_dir.name}.workflow.json"
    if workflow.exists():
        artifacts.append({"key": "workflow", "name": workflow.name, "group": "outbox", "size": workflow.stat().st_size})
    return {"ok": True, "run_id": run_dir.name, "state": state, "artifacts": artifacts, "events": read_events(run_dir)}


def resolve_artifact(run_id: str, key: str) -> Path | None:
    found = safe_run_dir(run_id)
    if not found:
        return None
    _, run_dir = found
    if key == "report":
        candidate = agent.REPORTS / f"{run_dir.name}.report.md"
    elif key == "workflow":
        candidate = agent.OUTBOX / f"{run_dir.name}.workflow.json"
    elif key.startswith("run/"):
        relative = Path(key.removeprefix("run/"))
        if relative.is_absolute() or ".." in relative.parts:
            return None
        candidate = run_dir / relative
    else:
        return None
    if candidate.exists() and candidate.is_file():
        return candidate
    return None


def export_run(run_id: str) -> dict[str, Any]:
    artifacts = run_artifacts(run_id)
    if not artifacts.get("ok"):
        return artifacts
    agent.EXPORTS.mkdir(parents=True, exist_ok=True)
    clean = Path(run_id).name
    archive = agent.EXPORTS / f"{clean}.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for artifact in artifacts["artifacts"]:
            path = resolve_artifact(clean, artifact["key"])
            if path:
                zf.write(path, arcname=f"{clean}/{artifact['group']}/{artifact['name']}")
    return {"ok": True, "run_id": clean, "archive": archive.name, "size": archive.stat().st_size}


def queue_document(payload: dict[str, Any]) -> dict[str, Any]:
    config = agent.load_config()
    filename = Path(str(payload.get("filename", "client-brief.md"))).name
    suffix = Path(filename).suffix.lower()
    if suffix not in config.get("allowed_extensions", []):
        return {"ok": False, "error": f"unsupported file type: {suffix}"}
    if payload.get("content_base64"):
        data = base64.b64decode(str(payload["content_base64"]))
    else:
        data = str(payload.get("content", "")).encode("utf-8")
    if not data:
        return {"ok": False, "error": "empty document content"}
    agent.INBOX.mkdir(parents=True, exist_ok=True)
    destination = agent.INBOX / filename
    stem = destination.stem
    counter = 2
    while destination.exists():
        destination = agent.INBOX / f"{stem}-{counter}{suffix}"
        counter += 1
    destination.write_bytes(data)
    agent.log(f"dashboard queued {destination.name}")
    return {"ok": True, "queued": destination.name, "size": len(data)}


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


def file_response(handler: BaseHTTPRequestHandler, path: Path) -> None:
    content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    data = path.read_bytes()
    handler.send_response(200)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
    handler.end_headers()
    handler.wfile.write(data)


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "ClientFlowForgeDashboard/0.3"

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
        if parsed.path == "/api/health":
            json_response(self, 200, health_status())
            return
        if parsed.path == "/api/config":
            json_response(self, 200, sanitize_config(agent.load_config()))
            return
        if parsed.path == "/api/artifacts":
            json_response(self, 200, run_artifacts(query.get("run_id", [""])[0]))
            return
        if parsed.path == "/api/artifact":
            artifact = resolve_artifact(query.get("run_id", [""])[0], query.get("key", [""])[0])
            if not artifact:
                json_response(self, 404, {"error": "artifact not found"})
                return
            file_response(self, artifact)
            return
        if parsed.path == "/api/export":
            result = export_run(query.get("run_id", [""])[0])
            if not result.get("ok"):
                json_response(self, 404, result)
                return
            archive = agent.EXPORTS / result["archive"]
            file_response(self, archive)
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
        if parsed.path == "/api/queue":
            json_response(self, 200, queue_document(body))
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
        <h2>Backend Health</h2>
        <pre id="health">Loading.</pre>
      </div>
      <div class="panel">
        <h2>Artifacts</h2>
        <pre id="artifacts">Select a run.</pre>
      </div>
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
      const health = await api("/api/health");
      document.getElementById("root").textContent = state.root || "";
      document.getElementById("counts").innerHTML = Object.entries(state.counts || {}).map(([key, value]) => `<div class="panel"><div class="muted">${esc(key)}</div><div class="metric">${esc(value)}</div></div>`).join("");
      document.getElementById("health").textContent = JSON.stringify({
        ok: health.ok,
        codex_available: health.codex_available,
        deploy_to_n8n: health.deploy_to_n8n,
        n8n_api_key: health.n8n_api_key,
        config_path: health.config_path
      }, null, 2);
      document.getElementById("runs").innerHTML = (state.runs || []).map(run => `
        <tr>
          <td><span class="${esc(run.state)}">${esc(run.state)}</span></td>
          <td><code>${esc(run.id)}</code><div class="muted">${esc(run.last_event || (run.source_files || []).join(", "))}</div></td>
          <td>${esc(run.workflow_name || run.client || "")}</td>
          <td>${esc(run.provider || "")}</td>
          <td>${run.n8n_id ? `<span class="pill">${esc(run.n8n_id)}</span>` : ""}</td>
          <td>
            <button onclick="showArtifacts('${esc(run.id)}')">Artifacts</button>
            ${run.has_report ? `<button onclick="showReport('${esc(run.id)}')">Report</button>` : ""}
            ${run.has_workflow ? `<button onclick="showWorkflow('${esc(run.id)}')">JSON</button>` : ""}
            <a class="button" href="/api/export?run_id=${encodeURIComponent(run.id)}">Export</a>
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
    async function showArtifacts(runId) {
      const value = await api("/api/artifacts?run_id=" + encodeURIComponent(runId));
      document.getElementById("artifacts").textContent = JSON.stringify(value, null, 2);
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
