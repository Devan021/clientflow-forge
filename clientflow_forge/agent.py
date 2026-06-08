from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from html import unescape
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]
ROOT = Path(os.environ.get("CLIENTFLOW_FORGE_HOME", REPO_ROOT)).resolve()
CONFIG_PATH = Path(
    os.environ.get(
        "CLIENTFLOW_FORGE_CONFIG",
        str(ROOT / "config" / "agent-config.json"),
    )
)
if not CONFIG_PATH.exists():
    CONFIG_PATH = ROOT / "config" / "agent-config.example.json"
INBOX = ROOT / "inbox"
PROCESSING = ROOT / "processing"
COMPLETED = ROOT / "completed"
FAILED = ROOT / "failed"
OUTBOX = ROOT / "outbox"
LOGS = ROOT / "logs"
REPORTS = ROOT / "reports"
EXPORTS = ROOT / "exports"

NODE_TYPE_ALIASES = {
    "manualtrigger": "n8n-nodes-base.manualTrigger",
    "webhook": "n8n-nodes-base.webhook",
    "scheduletrigger": "n8n-nodes-base.scheduleTrigger",
    "set": "n8n-nodes-base.set",
    "if": "n8n-nodes-base.if",
    "httprequest": "n8n-nodes-base.httpRequest",
    "gmail": "n8n-nodes-base.gmail",
    "slack": "n8n-nodes-base.slack",
    "googlesheets": "n8n-nodes-base.googleSheets",
    "hubspot": "n8n-nodes-base.hubspot",
    "stickynote": "n8n-nodes-base.stickyNote",
}


def ensure_runtime_dirs() -> None:
    for folder in [INBOX, PROCESSING, COMPLETED, FAILED, OUTBOX, LOGS, REPORTS, EXPORTS]:
        folder.mkdir(parents=True, exist_ok=True)


def now_stamp() -> str:
    return dt.datetime.now().strftime("%Y%m%d-%H%M%S")


def load_config() -> dict[str, Any]:
    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        return json.load(f)


def log(message: str) -> None:
    LOGS.mkdir(parents=True, exist_ok=True)
    line = f"[{dt.datetime.now().isoformat(timespec='seconds')}] {message}"
    print(line, flush=True)
    with (LOGS / "agent.log").open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def iso_now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def write_manifest(run_dir: Path, state: str, updates: dict[str, Any] | None = None) -> None:
    manifest_path = run_dir / "run-manifest.json"
    manifest = {}
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            manifest = {}
    manifest.setdefault("run_id", run_dir.name)
    manifest.setdefault("created_at", iso_now())
    manifest["state"] = state
    manifest["updated_at"] = iso_now()
    if updates:
        manifest.update(updates)
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def append_run_event(run_dir: Path, event: str, details: dict[str, Any] | None = None) -> None:
    events_path = run_dir / "events.jsonl"
    payload = {"at": iso_now(), "event": event, "details": details or {}}
    with events_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(payload) + "\n")


def slugify(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-")
    return value[:80] or "document"


def read_docx(path: Path) -> str:
    with zipfile.ZipFile(path) as zf:
        xml = zf.read("word/document.xml").decode("utf-8", errors="ignore")
    xml = re.sub(r"</w:p>", "\n", xml)
    xml = re.sub(r"<[^>]+>", "", xml)
    return unescape(xml)


def read_pdf(path: Path) -> str:
    try:
        from pypdf import PdfReader  # type: ignore
    except Exception:
        try:
            from PyPDF2 import PdfReader  # type: ignore
        except Exception as exc:
            raise RuntimeError("PDF support needs pypdf or PyPDF2 installed.") from exc

    reader = PdfReader(str(path))
    parts = []
    for page in reader.pages:
        parts.append(page.extract_text() or "")
    return "\n".join(parts)


def extract_text(path: Path, config: dict[str, Any]) -> str:
    suffix = path.suffix.lower()
    if suffix in {".md", ".txt", ".json", ".csv"}:
        text = path.read_text(encoding="utf-8", errors="ignore")
    elif suffix == ".docx":
        text = read_docx(path)
    elif suffix == ".pdf":
        text = read_pdf(path)
    else:
        raise ValueError(f"Unsupported file type: {suffix}")
    return text[: int(config["max_input_chars"])]


def infer_client_name(text: str, fallback: str) -> str:
    patterns = [
        r"(?im)^\s*(client|company|organization)\s*[:\-]\s*(.+)$",
        r"(?im)^\s*(project|workflow|automation)\s*[:\-]\s*(.+)$",
    ]
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return re.sub(r"\s+", " ", match.group(2)).strip()[:60]
    return fallback


def heuristic_brief(text: str, file_name: str) -> dict[str, Any]:
    lower = text.lower()
    app_keywords = {
        "gmail": ["gmail", "email", "inbox"],
        "slack": ["slack"],
        "google sheets": ["google sheet", "spreadsheet", "sheets"],
        "hubspot": ["hubspot", "crm"],
        "notion": ["notion"],
        "whatsapp": ["whatsapp", "twilio"],
        "airtable": ["airtable"],
        "calendar": ["calendar", "meeting"],
        "webhook": ["webhook", "form", "api"],
    }
    apps = [name for name, terms in app_keywords.items() if any(term in lower for term in terms)]
    triggers = []
    if any(term in lower for term in ["new email", "inbox", "gmail"]):
        triggers.append("New inbound email")
    if any(term in lower for term in ["form", "webhook", "lead", "submission"]):
        triggers.append("New form/webhook submission")
    if any(term in lower for term in ["daily", "every day", "schedule", "cron"]):
        triggers.append("Scheduled run")
    if not triggers:
        triggers.append("Manual trigger for draft testing")

    actions = []
    if any(term in lower for term in ["classify", "category", "triage"]):
        actions.append("Classify records with AI/business rules")
    if any(term in lower for term in ["reply", "response", "draft"]):
        actions.append("Draft or send a response")
    if any(term in lower for term in ["notify", "alert", "slack", "whatsapp"]):
        actions.append("Send alert to operator/client")
    if any(term in lower for term in ["sheet", "crm", "hubspot", "database", "save"]):
        actions.append("Store/update CRM or tracking table")
    if not actions:
        actions.append("Transform the input into structured automation output")

    return {
        "client_name": infer_client_name(text, Path(file_name).stem),
        "source_file": file_name,
        "detected_apps": apps,
        "likely_triggers": triggers,
        "likely_actions": actions,
        "summary": re.sub(r"\s+", " ", text).strip()[:900],
    }


def system_prompt(config: dict[str, Any]) -> str:
    return f"""
You are a senior n8n automation architect for ClientFlow Forge.
Create production-minded but inactive draft n8n workflows from client JDs/TRDs.

Return ONLY valid JSON with this shape:
{{
  "analysis": {{
    "client_need": "...",
    "recommended_automation": "...",
    "credentials_needed": ["..."],
    "testing_plan": ["..."],
    "security_notes": ["..."]
  }},
  "workflow": {{
    "name": "{config['workflow_name_prefix']} Client - Automation Name",
    "nodes": [],
    "connections": {{}},
    "settings": {{"executionOrder": "v1"}}
  }}
}}

Rules:
- The workflow must be valid n8n REST API workflow JSON.
- Do not set active true. Drafts must remain inactive.
- Prefer common n8n node types: manualTrigger, webhook, scheduleTrigger, set, if, httpRequest, gmail, slack, googleSheets, hubspot, stickyNote.
- Use Manual Trigger when credentials or exact external triggers are uncertain.
- Add Set nodes that preserve assumptions, client requirements, and next actions.
- Never put real secrets, tokens, passwords, or API keys in node parameters.
- Use clear node names and simple linear connections unless branching is necessary.
- If a credential is required, leave it unbound and list it in credentials_needed.
"""


def llm_prompt(config: dict[str, Any], brief: dict[str, Any], text: str) -> str:
    return (
        system_prompt(config)
        + "\n\nDetected brief:\n"
        + json.dumps(brief, indent=2)
        + "\n\nClient document:\n"
        + text
    )


def call_ollama(config: dict[str, Any], prompt: str) -> str:
    url = config["ollama_url"].rstrip("/") + "/api/generate"
    payload = {
        "model": config["ollama_model"],
        "prompt": prompt,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.2},
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=240) as response:
        result = json.loads(response.read().decode("utf-8"))
    return result.get("response", "")


def call_openai(config: dict[str, Any], prompt: str) -> str:
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is not set.")
    payload = {
        "model": config["openai_model"],
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
    }
    req = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=240) as response:
        result = json.loads(response.read().decode("utf-8"))
    return result["choices"][0]["message"]["content"]


def call_codex(config: dict[str, Any], prompt: str, run_dir: Path) -> str:
    prompt_file = run_dir / "codex-prompt.md"
    prompt_file.write_text(prompt, encoding="utf-8")
    command = os.environ.get("N8N_AGENT_CODEX_COMMAND", config.get("codex_command", "codex"))
    completed = subprocess.run(
        [command, "exec", "--json", "--skip-git-repo-check", "-"],
        input=prompt,
        text=True,
        capture_output=True,
        timeout=int(config.get("agent_timeout_seconds", 300)),
    )
    if completed.returncode != 0:
        raise RuntimeError((completed.stderr or completed.stdout or "Codex command failed.").strip())
    agent_messages = []
    for line in completed.stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        item = event.get("item", {})
        if item.get("type") == "agent_message" and item.get("text"):
            agent_messages.append(item["text"])
    if agent_messages:
        return agent_messages[-1]
    return completed.stdout


def parse_json_object(raw: str) -> dict[str, Any]:
    raw = raw.strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", raw, flags=re.S)
        if not match:
            raise
        return json.loads(match.group(0))


def write_stage(run_dir: Path, stage: str, payload: Any) -> None:
    stages_dir = run_dir / "stages"
    stages_dir.mkdir(exist_ok=True)
    if isinstance(payload, str):
        (stages_dir / f"{stage}.txt").write_text(payload, encoding="utf-8")
    else:
        (stages_dir / f"{stage}.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")


def agent_prompt(agent_name: str, task: str, output_contract: str, context: dict[str, Any]) -> str:
    return f"""
You are {agent_name}, one specialist in the ClientFlow Forge multi-agent n8n automation factory.

Task:
{task}

Output contract:
{output_contract}

Hard rules:
- Return ONLY valid JSON.
- Do not include Markdown fences.
- Do not invent real credentials, secrets, tokens, passwords, API keys, or bearer values.
- Keep production activation out of scope. All workflows are inactive drafts.
- Prefer testable n8n drafts with Manual Trigger when external credentials or client systems are uncertain.
- When you mention external tools, list the credential or configuration still needed.

Context:
{json.dumps(context, indent=2)}
"""


def run_agent_json(
    config: dict[str, Any],
    run_dir: Path,
    stage: str,
    agent_name: str,
    task: str,
    output_contract: str,
    context: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    prompt = agent_prompt(agent_name, task, output_contract, context)
    write_stage(run_dir, f"{stage}-prompt", prompt)
    provider, result, provider_errors = generate_with_provider(config, prompt, run_dir)
    if result is None:
        raise RuntimeError(f"{agent_name} failed. {provider_errors or ''}".strip())
    write_stage(run_dir, f"{stage}-result", result)
    return provider, result


def requirements_agent(config: dict[str, Any], run_dir: Path, brief: dict[str, Any], text: str) -> tuple[str, dict[str, Any]]:
    return run_agent_json(
        config,
        run_dir,
        "01-requirements",
        "the Requirements Analyst Agent",
        "Read the JD/TRD and convert it into an implementation-ready automation brief. Preserve uncertainty instead of guessing.",
        """{
  "client_name": "...",
  "objective": "...",
  "business_process": "...",
  "inputs": ["..."],
  "outputs": ["..."],
  "trigger_candidates": ["..."],
  "systems": ["..."],
  "credentials_needed": ["..."],
  "data_fields": [{"name": "...", "type": "string|number|boolean|date|object", "required": true}],
  "decision_rules": ["..."],
  "edge_cases": ["..."],
  "assumptions": ["..."],
  "acceptance_tests": ["..."]
}""",
        {"heuristic_brief": brief, "document_text": text},
    )


def architect_agent(config: dict[str, Any], run_dir: Path, requirements: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    return run_agent_json(
        config,
        run_dir,
        "02-architecture",
        "the n8n Solution Architect Agent",
        "Design the safest useful n8n workflow architecture for the requirements. Choose draft-safe placeholders where credentials are missing.",
        """{
  "workflow_name": "LAB - AI Built - ...",
  "architecture_summary": "...",
  "node_plan": [{"name": "...", "type": "n8n-nodes-base.set", "purpose": "...", "draft_safe": true}],
  "connection_plan": ["..."],
  "credential_plan": ["..."],
  "manual_test_plan": ["..."],
  "production_cutover_plan": ["..."],
  "security_controls": ["..."]
}""",
        {"requirements": requirements, "workflow_name_prefix": config["workflow_name_prefix"]},
    )


def workflow_builder_agent(
    config: dict[str, Any],
    run_dir: Path,
    requirements: dict[str, Any],
    architecture: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    return run_agent_json(
        config,
        run_dir,
        "03-workflow-builder",
        "the n8n Workflow Creation Agent",
        "Create the n8n REST API workflow JSON that implements the architecture as an inactive draft.",
        f"""{{
  "analysis": {{
    "client_need": "...",
    "recommended_automation": "...",
    "credentials_needed": ["..."],
    "testing_plan": ["..."],
    "security_notes": ["..."]
  }},
  "workflow": {{
    "name": "{config['workflow_name_prefix']} Client - Automation Name",
    "nodes": [],
    "connections": {{}},
    "settings": {{"executionOrder": "v1"}}
  }}
}}

Workflow JSON rules:
- Use canonical node type names such as n8n-nodes-base.manualTrigger, n8n-nodes-base.webhook, n8n-nodes-base.set, n8n-nodes-base.if, n8n-nodes-base.httpRequest, n8n-nodes-base.stickyNote.
- Each node must have id, name, type, typeVersion, position, and parameters.
- connections must be keyed by node NAME and use this n8n schema: {{"Node Name": {{"main": [[{{"node": "Next Node Name", "type": "main", "index": 0}}]]}}}}
- Do not include "active".
- Use placeholder Set nodes instead of real external sends/writes when credentials are not known.""",
        {"requirements": requirements, "architecture": architecture},
    )


def debugger_agent(
    config: dict[str, Any],
    run_dir: Path,
    requirements: dict[str, Any],
    architecture: dict[str, Any],
    result: dict[str, Any],
    findings: list[str],
    attempt: int,
) -> tuple[str, dict[str, Any]]:
    return run_agent_json(
        config,
        run_dir,
        f"04-debugger-attempt-{attempt}",
        "the Workflow Debugging Agent",
        "Repair the workflow JSON so it satisfies every validator finding while preserving the client requirements.",
        f"""{{
  "analysis": {{
    "client_need": "...",
    "recommended_automation": "...",
    "credentials_needed": ["..."],
    "testing_plan": ["..."],
    "security_notes": ["..."]
  }},
  "workflow": {{
    "name": "{config['workflow_name_prefix']} Client - Automation Name",
    "nodes": [],
    "connections": {{}},
    "settings": {{"executionOrder": "v1"}}
  }}
}}""",
        {
            "requirements": requirements,
            "architecture": architecture,
            "validator_findings": findings,
            "previous_result": result,
        },
    )


def build_fallback_workflow(config: dict[str, Any], brief: dict[str, Any]) -> dict[str, Any]:
    safe_name = re.sub(r"[^A-Za-z0-9 ._-]+", "", brief["client_name"]).strip() or "Client"
    workflow_name = f"{config['workflow_name_prefix']} {safe_name} - Draft Intake Automation"
    return {
        "analysis": {
            "client_need": brief["summary"],
            "recommended_automation": "Draft intake workflow generated from the document. Replace placeholders with exact integrations after credential mapping.",
            "credentials_needed": brief["detected_apps"],
            "testing_plan": [
                "Run manually with sample data.",
                "Confirm each external app credential in n8n.",
                "Check output records and notifications before activation.",
            ],
            "security_notes": [
                "Workflow is created inactive.",
                "No secrets are embedded in node parameters.",
            ],
        },
        "workflow": {
            "name": workflow_name,
            "nodes": [
                {
                    "parameters": {},
                    "id": "manual-trigger",
                    "name": "Manual Trigger",
                    "type": "n8n-nodes-base.manualTrigger",
                    "typeVersion": 1,
                    "position": [0, 0],
                },
                {
                    "parameters": {
                        "assignments": {
                            "assignments": [
                                {"id": "client", "name": "client", "value": brief["client_name"], "type": "string"},
                                {"id": "source_file", "name": "source_file", "value": brief["source_file"], "type": "string"},
                                {"id": "detected_apps", "name": "detected_apps", "value": ", ".join(brief["detected_apps"]), "type": "string"},
                                {"id": "likely_triggers", "name": "likely_triggers", "value": "; ".join(brief["likely_triggers"]), "type": "string"},
                                {"id": "likely_actions", "name": "likely_actions", "value": "; ".join(brief["likely_actions"]), "type": "string"},
                                {"id": "next_step", "name": "next_step", "value": "Map credentials, replace placeholder nodes, test manually, then activate.", "type": "string"},
                            ]
                        },
                        "options": {},
                    },
                    "id": "set-automation-brief",
                    "name": "Set Automation Brief",
                    "type": "n8n-nodes-base.set",
                    "typeVersion": 3.4,
                    "position": [300, 0],
                },
                {
                    "parameters": {
                        "conditions": {
                            "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict"},
                            "conditions": [
                                {
                                    "id": "budget-high-priority",
                                    "leftValue": "={{ $json.budget || 0 }}",
                                    "rightValue": 1000,
                                    "operator": {"type": "number", "operation": "gt"},
                                }
                            ],
                            "combinator": "and",
                        },
                        "options": {},
                    },
                    "id": "if-high-priority",
                    "name": "If High Priority Lead",
                    "type": "n8n-nodes-base.if",
                    "typeVersion": 2,
                    "position": [600, 0],
                },
                {
                    "parameters": {
                        "assignments": {
                            "assignments": [
                                {"id": "slack_message", "name": "slack_message", "value": "High priority lead detected. Replace this placeholder with a Slack node after credentials are mapped.", "type": "string"},
                                {"id": "target_channel", "name": "target_channel", "value": "#sales", "type": "string"},
                            ]
                        },
                        "options": {},
                    },
                    "id": "set-slack-alert-payload",
                    "name": "Prepare Slack Alert Payload",
                    "type": "n8n-nodes-base.set",
                    "typeVersion": 3.4,
                    "position": [900, -120],
                },
                {
                    "parameters": {
                        "assignments": {
                            "assignments": [
                                {"id": "crm_payload", "name": "crm_payload", "value": "Store lead/contact fields here. Replace with Google Sheets or HubSpot node after credentials are mapped.", "type": "string"},
                                {"id": "follow_up_subject", "name": "follow_up_subject", "value": "Thanks for reaching out", "type": "string"},
                                {"id": "follow_up_body", "name": "follow_up_body", "value": "Draft a client-specific follow-up email here before connecting Gmail sending.", "type": "string"},
                            ]
                        },
                        "options": {},
                    },
                    "id": "set-crm-and-email-payload",
                    "name": "Prepare CRM and Email Payload",
                    "type": "n8n-nodes-base.set",
                    "typeVersion": 3.4,
                    "position": [900, 120],
                },
            ],
            "connections": {
                "Manual Trigger": {"main": [[{"node": "Set Automation Brief", "type": "main", "index": 0}]]},
                "Set Automation Brief": {
                    "main": [[{"node": "If High Priority Lead", "type": "main", "index": 0}]]
                },
                "If High Priority Lead": {
                    "main": [
                        [{"node": "Prepare Slack Alert Payload", "type": "main", "index": 0}],
                        [{"node": "Prepare CRM and Email Payload", "type": "main", "index": 0}],
                    ]
                },
            },
            "settings": {"executionOrder": "v1"},
        },
    }


def is_valid_connections_schema(connections: Any) -> bool:
    if not isinstance(connections, dict):
        return False
    for value in connections.values():
        if not isinstance(value, dict) or "main" not in value:
            return False
        if not isinstance(value["main"], list):
            return False
        for output in value["main"]:
            if not isinstance(output, list):
                return False
            for link in output:
                if not isinstance(link, dict):
                    return False
                if not {"node", "type", "index"}.issubset(link):
                    return False
    return True


def validate_node_references(workflow: dict[str, Any]) -> list[str]:
    findings = []
    nodes = workflow.get("nodes", [])
    node_names = {node.get("name") for node in nodes if node.get("name")}
    node_ids = {node.get("id") for node in nodes if node.get("id")}
    if len(node_names) != len(nodes):
        findings.append("Every node must have a unique name.")
    if len(node_ids) != len(nodes):
        findings.append("Every node must have a unique id.")
    for source_name, source_connections in workflow.get("connections", {}).items():
        if source_name not in node_names:
            findings.append(f"Connection source does not match a node name: {source_name}")
        for output in source_connections.get("main", []):
            for link in output:
                target = link.get("node")
                if target not in node_names:
                    findings.append(f"Connection target does not match a node name: {target}")
    return findings


def validate_node_types(workflow: dict[str, Any]) -> list[str]:
    findings = []
    for node in workflow.get("nodes", []):
        node_type = str(node.get("type", "")).strip()
        if not node_type:
            findings.append(f"Node has no type: {node.get('name', node.get('id', 'unknown'))}")
        elif "." not in node_type:
            findings.append(f"Node type is not canonical: {node.get('name')} uses {node_type}")
        if not isinstance(node.get("parameters", {}), dict):
            findings.append(f"Node parameters must be an object: {node.get('name')}")
        position = node.get("position")
        if not isinstance(position, list) or len(position) != 2:
            findings.append(f"Node position must be [x, y]: {node.get('name')}")
    return findings


def security_review(result: dict[str, Any], config: dict[str, Any]) -> list[str]:
    findings = []
    workflow = result.get("workflow", {})
    serialized = json.dumps(
        {"nodes": workflow.get("nodes", []), "connections": workflow.get("connections", {})},
        ensure_ascii=False,
    ).lower()
    for term in config["blocked_secret_terms"]:
        if term in serialized:
            findings.append(f"Potential secret-like term found: {term}")
    if workflow.get("active") is True:
        findings.append("Workflow attempted to set active=true.")
    if not workflow.get("nodes"):
        findings.append("Workflow has no nodes.")
    if not is_valid_connections_schema(workflow.get("connections", {})):
        findings.append("Workflow connections do not use n8n main-output schema.")
    else:
        findings.extend(validate_node_references(workflow))
    findings.extend(validate_node_types(workflow))
    if not workflow.get("name", "").startswith(config["workflow_name_prefix"]):
        findings.append("Workflow name does not use the configured LAB prefix.")
    return findings


def canonicalize_nodes(workflow: dict[str, Any]) -> None:
    seen_names: set[str] = set()
    for index, node in enumerate(workflow.get("nodes", []), start=1):
        node_type = str(node.get("type", "")).strip()
        compact = re.sub(r"[^A-Za-z0-9]+", "", node_type).lower()
        if "." not in node_type and compact in NODE_TYPE_ALIASES:
            node["type"] = NODE_TYPE_ALIASES[compact]
        if "typeVersion" not in node:
            node["typeVersion"] = 1
        if "parameters" not in node:
            node["parameters"] = {}
        if "position" not in node:
            node["position"] = [index * 300, 0]
        if not node.get("name"):
            label = node["type"].split(".")[-1]
            label = re.sub(r"([a-z])([A-Z])", r"\1 \2", label).title()
            node["name"] = label
        base_name = str(node["name"])
        unique_name = base_name
        suffix = 2
        while unique_name in seen_names:
            unique_name = f"{base_name} {suffix}"
            suffix += 1
        node["name"] = unique_name
        seen_names.add(unique_name)


def normalize_workflow(result: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    workflow = result["workflow"]
    workflow.pop("id", None)
    # n8n creates workflows inactive by default. Its create endpoint can reject
    # the active field, so activation remains a separate intentional action.
    workflow.pop("active", None)
    workflow.setdefault("settings", {"executionOrder": "v1"})
    canonicalize_nodes(workflow)
    if not workflow.get("name", "").startswith(config["workflow_name_prefix"]):
        workflow["name"] = f"{config['workflow_name_prefix']} {workflow.get('name', 'Client Automation')}"
    return workflow


def validated_workflow_result(
    config: dict[str, Any],
    run_dir: Path,
    brief: dict[str, Any],
    result: dict[str, Any],
    requirements: dict[str, Any],
    architecture: dict[str, Any],
    provider: str,
) -> tuple[str, dict[str, Any], list[str]]:
    max_loops = int(config.get("max_agent_loops", 2))
    current = result
    current_provider = provider
    final_findings: list[str] = []

    for attempt in range(max_loops + 1):
        if "workflow" not in current:
            final_findings = ["Agent result did not include workflow."]
        else:
            normalize_workflow(current, config)
            final_findings = security_review(current, config)
        write_stage(
            run_dir,
            f"05-validation-attempt-{attempt}",
            {"provider": current_provider, "findings": final_findings, "result": current},
        )
        if not final_findings:
            return current_provider, current, []
        if attempt >= max_loops:
            break
        debug_provider, current = debugger_agent(
            config,
            run_dir,
            requirements,
            architecture,
            current,
            final_findings,
            attempt + 1,
        )
        current_provider = f"{current_provider}->{debug_provider}/debugger"

    fallback = build_fallback_workflow(config, brief)
    normalize_workflow(fallback, config)
    return f"{current_provider}+safe-fallback", fallback, final_findings


def multi_agent_orchestrate(
    config: dict[str, Any],
    run_dir: Path,
    brief: dict[str, Any],
    text: str,
) -> tuple[str, dict[str, Any], list[str], dict[str, Any], dict[str, Any]]:
    requirements_provider, requirements = requirements_agent(config, run_dir, brief, text)
    architecture_provider, architecture = architect_agent(config, run_dir, requirements)
    builder_provider, result = workflow_builder_agent(config, run_dir, requirements, architecture)
    provider = f"{requirements_provider}/requirements->{architecture_provider}/architect->{builder_provider}/builder"
    provider, result, findings = validated_workflow_result(
        config,
        run_dir,
        brief,
        result,
        requirements,
        architecture,
        provider,
    )
    return provider, result, findings, requirements, architecture


def get_n8n_key(config: dict[str, Any]) -> str:
    if os.environ.get("N8N_API_KEY"):
        return os.environ["N8N_API_KEY"]
    bridge_dir = config.get("bridge_dir")
    if not bridge_dir:
        raise RuntimeError("N8N_API_KEY is not set and no bridge_dir is configured.")
    script = Path(bridge_dir) / "get-n8n-key.ps1"
    if not script.exists():
        raise RuntimeError("N8N_API_KEY is not set and bridge_dir does not contain get-n8n-key.ps1.")
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        text=True,
        capture_output=True,
        timeout=30,
    )
    if completed.returncode != 0:
        raise RuntimeError("Could not load n8n API key from bridge.")
    return completed.stdout.strip()


def deploy_workflow(config: dict[str, Any], workflow: dict[str, Any]) -> dict[str, Any]:
    api_key = get_n8n_key(config)
    url = config["n8n_api_url"].rstrip("/") + "/workflows"
    body = json.dumps(workflow).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "X-N8N-API-KEY": api_key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"n8n create failed: HTTP {exc.code} {body}") from exc


def generate_with_provider(config: dict[str, Any], prompt: str, run_dir: Path) -> tuple[str, dict[str, Any] | None, str | None]:
    providers = []
    preferred = os.environ.get("N8N_AGENT_LLM", config.get("default_llm_provider", "ollama")).lower()
    for provider in [preferred, "openai", "ollama", "codex"]:
        if provider not in providers:
            providers.append(provider)

    errors = []
    for provider in providers:
        try:
            if provider == "openai":
                raw = call_openai(config, prompt)
            elif provider == "ollama":
                raw = call_ollama(config, prompt)
            elif provider == "codex":
                raw = call_codex(config, prompt, run_dir)
            else:
                continue
            (run_dir / f"{provider}-raw.txt").write_text(raw, encoding="utf-8")
            return provider, parse_json_object(raw), None
        except Exception as exc:
            errors.append(f"{provider}: {exc}")
    return "fallback", None, "\n".join(errors)


def process_file(path: Path) -> None:
    ensure_runtime_dirs()
    config = load_config()
    if path.name.startswith("."):
        return
    if path.suffix.lower() not in config["allowed_extensions"]:
        log(f"Skipping unsupported file: {path.name}")
        return

    run_id = f"{now_stamp()}-{slugify(path.stem)}-{uuid.uuid4().hex[:6]}"
    run_dir = PROCESSING / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    working_file = run_dir / path.name
    shutil.move(str(path), str(working_file))
    write_manifest(
        run_dir,
        "processing",
        {
            "source_file": working_file.name,
            "source_extension": working_file.suffix.lower(),
            "source_size": working_file.stat().st_size,
            "started_at": iso_now(),
            "last_event": "queued",
        },
    )
    append_run_event(run_dir, "queued", {"source_file": working_file.name})
    log(f"Processing {working_file.name} as run {run_id}")

    try:
        append_run_event(run_dir, "extracting")
        text = extract_text(working_file, config)
        brief = heuristic_brief(text, working_file.name)
        (run_dir / "extracted.txt").write_text(text, encoding="utf-8")
        (run_dir / "brief.json").write_text(json.dumps(brief, indent=2), encoding="utf-8")
        write_manifest(
            run_dir,
            "processing",
            {
                "client_name": brief.get("client_name"),
                "detected_apps": brief.get("detected_apps", []),
                "text_chars": len(text),
                "last_event": "extracted",
            },
        )

        requirements: dict[str, Any] = {}
        architecture: dict[str, Any] = {}
        try:
            append_run_event(run_dir, "orchestrating")
            provider, result, findings, requirements, architecture = multi_agent_orchestrate(config, run_dir, brief, text)
            append_run_event(run_dir, "orchestrated", {"provider": provider, "findings": len(findings)})
        except Exception as exc:
            (run_dir / "orchestrator-error.txt").write_text(str(exc), encoding="utf-8")
            result = build_fallback_workflow(config, brief)
            normalize_workflow(result, config)
            findings = [f"Multi-agent orchestrator failed: {exc}"]
            provider = "orchestrator-safe-fallback"
            append_run_event(run_dir, "orchestrator_fallback", {"error": str(exc)})

        workflow = normalize_workflow(result, config)
        workflow_path = OUTBOX / f"{run_id}.workflow.json"
        report_path = REPORTS / f"{run_id}.report.md"
        OUTBOX.mkdir(parents=True, exist_ok=True)
        REPORTS.mkdir(parents=True, exist_ok=True)
        workflow_path.write_text(json.dumps(workflow, indent=2), encoding="utf-8")
        append_run_event(run_dir, "workflow_saved", {"workflow": workflow_path.name})

        deployment = None
        if config.get("deploy_to_n8n", True):
            append_run_event(run_dir, "deploying")
            deployment = deploy_workflow(config, workflow)
            (run_dir / "deployment.json").write_text(json.dumps(deployment, indent=2), encoding="utf-8")
            append_run_event(run_dir, "deployed", {"n8n_id": deployment.get("id")})

        report = [
            f"# n8n Agent Run: {run_id}",
            "",
            f"- Source: {working_file.name}",
            f"- Provider: {provider}",
            f"- Workflow: {workflow.get('name')}",
            f"- Deployed: {'yes' if deployment else 'no'}",
            f"- n8n ID: {deployment.get('id') if deployment else 'not deployed'}",
            f"- Active: false",
            "",
            "## Requirements Agent",
            json.dumps(requirements, indent=2),
            "",
            "## Architecture Agent",
            json.dumps(architecture, indent=2),
            "",
            "## Analysis",
            json.dumps(result.get("analysis", {}), indent=2),
            "",
            "## Security Review",
            "\n".join(f"- {finding}" for finding in findings) if findings else "- No blocking findings.",
        ]
        report_path.write_text("\n".join(report), encoding="utf-8")
        write_manifest(
            run_dir,
            "completed",
            {
                "completed_at": iso_now(),
                "provider": provider,
                "workflow_name": workflow.get("name"),
                "workflow_path": str(workflow_path.relative_to(ROOT)),
                "report_path": str(report_path.relative_to(ROOT)),
                "deployment_id": deployment.get("id") if deployment else "",
                "deployed": bool(deployment),
                "active": False,
                "security_findings": findings,
                "last_event": "completed",
            },
        )
        append_run_event(run_dir, "completed")
        shutil.move(str(run_dir), str(COMPLETED / run_id))
        log(f"Completed {run_id}; workflow saved to {workflow_path.name}")
    except Exception as exc:
        (run_dir / "error.txt").write_text(str(exc), encoding="utf-8")
        write_manifest(run_dir, "failed", {"failed_at": iso_now(), "error": str(exc), "last_event": "failed"})
        append_run_event(run_dir, "failed", {"error": str(exc)})
        shutil.move(str(run_dir), str(FAILED / run_id))
        log(f"Failed {run_id}: {exc}")


def scan_once() -> None:
    ensure_runtime_dirs()
    for path in sorted(INBOX.iterdir()):
        if path.is_file():
            process_file(path)


def watch() -> None:
    config = load_config()
    ensure_runtime_dirs()
    log(f"Watcher started. Drop files into {INBOX}")
    while True:
        scan_once()
        time.sleep(int(config.get("poll_seconds", 10)))


def main() -> int:
    parser = argparse.ArgumentParser(description="ClientFlow Forge automation agent")
    parser.add_argument("mode", choices=["watch", "once", "process"])
    parser.add_argument("--file", type=Path)
    args = parser.parse_args()
    if args.mode == "watch":
        watch()
    elif args.mode == "once":
        scan_once()
    elif args.mode == "process":
        if not args.file:
            raise SystemExit("--file is required for process mode")
        process_file(args.file)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
