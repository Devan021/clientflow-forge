# ClientFlow Forge - System Design

## Goal

Turn a client JD/TRD dropped into a local folder into a useful inactive n8n workflow draft without manual intervention.

Input folder:

```text
inbox/
```

Output:

- n8n workflow JSON in `outbox`
- audit report in `reports`
- full run archive in `completed`
- inactive draft workflow deployed to n8n when deployment is enabled
- local operator visibility through the dashboard on port `8788`
- local backend API for queueing, health, artifacts, retries, and run exports

## Orchestration

```mermaid
flowchart LR
  A[Folder Watcher] --> B[Intake Agent]
  B --> C[Requirements Analyst Agent]
  C --> D[n8n Solution Architect Agent]
  D --> E[n8n Workflow Creation Agent]
  E --> F[Validator + Security Reviewer]
  F -- pass --> G[Deployment Agent]
  F -- fail --> H[Workflow Debugging Agent]
  H --> F
  F -- loop exhausted --> I[Safe Fallback Builder]
  I --> G
  G --> J[Reports + Run Archive]
  J --> K[Run Manifest + Events]
  K --> L[Backend API]
  L --> M[Operator Dashboard]
```

## Agent Roles

### Intake Agent

Runs locally in Python.

- Watches the inbox folder.
- Moves each file into a unique processing run folder.
- Extracts text from `.md`, `.txt`, `.json`, `.csv`, `.docx`, and `.pdf`.
- Creates a quick heuristic brief for app hints, trigger hints, and likely actions.

### Requirements Analyst Agent

Runs through Codex CLI by default.

- Reads the full extracted client document.
- Produces implementation-ready requirements.
- Identifies systems, data fields, decision rules, credentials, assumptions, edge cases, and acceptance tests.

### n8n Solution Architect Agent

Runs through Codex CLI by default.

- Turns requirements into an n8n node plan.
- Separates draft-safe placeholders from production credentialed actions.
- Defines manual test plan, production cutover plan, and security controls.

### n8n Workflow Creation Agent

Runs through Codex CLI by default.

- Produces n8n REST API workflow JSON.
- Uses canonical node types.
- Keeps workflows inactive.
- Uses Manual Trigger and Set placeholders when credentials are not mapped.

### Validator + Security Reviewer

Runs locally in Python.

- Verifies workflow JSON shape.
- Normalizes known n8n node type aliases.
- Ensures node names and IDs are unique.
- Ensures connections use n8n `main` output schema.
- Ensures connection sources and targets match node names.
- Blocks `active: true`.
- Checks node parameters for obvious secret-like content.

### Workflow Debugging Agent

Runs through Codex CLI by default.

- Receives validator findings and the previous workflow.
- Repairs the JSON.
- Loops back to validation.
- Loop count is controlled by `max_agent_loops`.

### Safe Fallback Builder

Runs locally in Python.

- Used only when the agent loop fails.
- Creates a conservative inactive draft workflow with:
  - Manual Trigger
  - captured automation brief
  - high-priority branch
  - Slack payload placeholder
  - CRM/email payload placeholder

### Deployment Agent

Runs locally in Python.

- Loads the n8n API key from `N8N_API_KEY`, or from an optional local bridge script when configured.
- Posts the workflow to the configured n8n REST API.
- Does not activate workflows.

### Operator Dashboard

Runs locally in Python.

- Serves a lightweight web console on `http://localhost:8788`.
- Reads queue counts, run folders, reports, workflow JSON, and logs directly from disk.
- Starts a one-shot scan without requiring a separate terminal.
- Retries failed runs by moving the original source document back into the inbox.
- Keeps the dashboard optional so the watcher and agent pipeline do not depend on a web process.

### Backend Control Plane

Runs in the same local dashboard process.

- Exposes health, sanitized config, run status, artifact, export, queue, run-once, and retry endpoints.
- Lets another local agent or script queue work without writing files by hand.
- Builds zip exports for individual runs under `exports/`.
- Reads `run-manifest.json` and `events.jsonl` when available, while remaining compatible with older run folders.
- Avoids a database so the runtime stays portable and easy to inspect.

## Safety Model

- AI-generated workflows are drafts.
- The create payload omits `active`, so n8n creates inactive workflows.
- Activation remains manual unless `activate_workflows` is intentionally changed later.
- No real secrets are inserted into generated workflow nodes.
- Unknown credentials become report items and placeholders.
- Test workflows are archived locally with full prompts and outputs for review.

## Provider Order

Configured in:

```text
config/agent-config.json
```

Default:

```json
"default_llm_provider": "codex"
```

Fallback order is:

1. configured provider
2. OpenAI API if `OPENAI_API_KEY` is set
3. local Ollama
4. Codex if not already attempted

## Run Artifacts

Each run has:

- `run-manifest.json`
- `events.jsonl`
- `extracted.txt`
- `brief.json`
- `stages/01-requirements-*`
- `stages/02-architecture-*`
- `stages/03-workflow-builder-*`
- `stages/05-validation-*`
- optional `stages/04-debugger-*`
- `deployment.json`
- report in `reports`
- generated workflow in `outbox`
- optional zipped export in `exports`

## Operational Notes

- Codex CLI is the default provider.
- The watcher can run manually or be installed as a Windows login task.
- The dashboard can run alongside the watcher for local monitoring, API queueing, artifact browsing, exports, and manual retries.
- n8n deployment is optional and controlled by `deploy_to_n8n`.
- Generated run artifacts are ignored by git because they may contain client data.
