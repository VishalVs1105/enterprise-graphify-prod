# Enterprise Graphify

Production-oriented impact graph system for enterprise Java Spring Boot microservices and Angular frontends.

This is **not** an LLM reasoning application. Enterprise Graphify performs deterministic repository extraction, graph traversal, lexical/BM25 retrieval, and then generates a **GitHub Copilot-ready context pack**. Copilot is used in the IDE/repository workflow for implementation, similar to the Graphify-style flow where the tool prepares repository context and Copilot consumes it.

## What it does

```text
Multiple repos
  -> Spring Boot extractor + Angular extractor
  -> per-repo graph.json + chunks.jsonl
  -> enterprise graph merge
  -> SQLite FTS chunk index for large codebases
  -> deterministic requirement impact analysis
  -> Copilot context pack + Jira story drafts
  -> optional Jira issue creation after review
```

## Designed for large enterprise repos

For a frontend around 6 lakh LOC and many backend services, use the indexed flow:

1. Graphify each repo separately.
2. Merge graphs.
3. Build a SQLite FTS index over merged chunks.
4. Run impact using `--index-db` so chunks are searched from SQLite instead of loaded fully into memory.
5. Generate a Copilot pack and use it in VS Code/GitHub Copilot agent/chat.

The scanner skips common heavy/generated folders:

```text
node_modules, dist, .angular, coverage, target, build, .git, generated, generated-sources
```

It also skips common noisy files:

```text
*.spec.ts, *.test.ts, *.d.ts, *.map, *.min.js, *.min.css, jars, class files, images
```

## Extracted Spring Boot graph types

```text
Controller, RestEndpoint, Method, Service, ServiceImplementation,
Repository, Entity, DTO, Model, Field, Mapper, FeignClient,
FeignEndpoint, KafkaTopic, Configuration, Constant, JavaClass
```

Important relationships:

```text
CONTAINS, EXPOSES, HANDLED_BY, CALLS_METHOD, USES, USES_DTO,
REFERENCES, IMPLEMENTS, EXTENDS, MANAGES_ENTITY,
CONSUMES_TOPIC, PUBLISHES_TOPIC, CALLS_ENDPOINT
```

## Extracted Angular graph types

```text
AngularService, AngularComponent, AngularRoute, FrontendApiCall
```

Important relationships:

```text
CONTAINS, CALLS_API, DECLARES_ROUTE, FRONTEND_CALLS_BACKEND_ENDPOINT
```

## Install

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip setuptools wheel
python -m pip install -r requirements.txt
```

## Demo flow

```powershell
mkdir out

python cli.py graphify `
  --repo-name customer-service `
  --repo-type spring `
  --path examples/spring-demo `
  --out out/customer-service.graph.json

python cli.py graphify `
  --repo-name web-app `
  --repo-type angular `
  --path examples/angular-demo `
  --out out/web-app.graph.json

python cli.py merge `
  --graphs out/customer-service.graph.json out/web-app.graph.json `
  --out out/enterprise.graph.json

python cli.py index-build `
  --chunks out/enterprise.graph.chunks.jsonl `
  --db out/enterprise.index.sqlite

python cli.py impact `
  --graph out/enterprise.graph.json `
  --index-db out/enterprise.index.sqlite `
  --requirement "Add PAN validation during customer onboarding and show error in Angular UI" `
  --out out/impact.json

python cli.py copilot-pack `
  --impact out/impact.json `
  --graph out/enterprise.graph.json `
  --out-dir out/copilot-pack-pan-validation
```

Open these generated files:

```text
out/copilot-pack-pan-validation/COPILOT_CONTEXT.md
out/copilot-pack-pan-validation/copilot-implementation.prompt.md
out/copilot-pack-pan-validation/impacted-files.txt
out/copilot-pack-pan-validation/JIRA_STORY_DRAFTS.md
```

## Production flow for real repos

Graphify every backend microservice:

```powershell
python cli.py graphify `
  --repo-name customer-service `
  --repo-type spring `
  --path "C:\repos\customer-service" `
  --out out/customer-service.graph.json

python cli.py graphify `
  --repo-name order-service `
  --repo-type spring `
  --path "C:\repos\order-service" `
  --out out/order-service.graph.json
```

Graphify Angular frontend:

```powershell
python cli.py graphify `
  --repo-name enterprise-web `
  --repo-type angular `
  --path "C:\repos\enterprise-web" `
  --out out/enterprise-web.graph.json
```

Merge:

```powershell
python cli.py merge `
  --graphs out/customer-service.graph.json out/order-service.graph.json out/enterprise-web.graph.json `
  --out out/enterprise.graph.json
```

Index for scale:

```powershell
python cli.py index-build `
  --chunks out/enterprise.graph.chunks.jsonl `
  --db out/enterprise.index.sqlite
```

Analyze requirement:

```powershell
python cli.py impact `
  --graph out/enterprise.graph.json `
  --index-db out/enterprise.index.sqlite `
  --requirement "When customer updates mobile number, send OTP verification and show validation errors in UI" `
  --out out/impact.json
```

Generate Copilot pack:

```powershell
python cli.py copilot-pack `
  --impact out/impact.json `
  --graph out/enterprise.graph.json `
  --out-dir out/copilot-pack-mobile-otp
```

Optionally install repository-wide Copilot instructions into a repo:

```powershell
python cli.py copilot-pack `
  --impact out/impact.json `
  --out-dir out/copilot-pack-mobile-otp `
  --install-in-repo "C:\repos\customer-service"
```

This writes:

```text
.github/copilot-instructions.md
.github/prompts/enterprise-impact-implementation.prompt.md
```

## Using with GitHub Copilot

Use the generated `COPILOT_CONTEXT.md` and `copilot-implementation.prompt.md` in Copilot Chat or Copilot agent mode. The generated prompt tells Copilot to start only from the impacted files and validate the graph by opening those files.

A recommended workflow:

1. Open the target repo in VS Code.
2. Open `COPILOT_CONTEXT.md` and `copilot-implementation.prompt.md`.
3. Ask Copilot to create an implementation plan first.
4. Ask Copilot to make code changes only after the plan looks correct.
5. Run tests and review diff manually before creating PR.

## API

```powershell
uvicorn api:app --reload --port 8000
```

Open:

```text
http://localhost:8000/docs
```

## UI

```powershell
streamlit run ui.py
```

## Jira

Create `.env`:

```env
JIRA_BASE_URL=https://your-domain.atlassian.net
JIRA_EMAIL=you@company.com
JIRA_API_TOKEN=your_api_token
JIRA_PROJECT_KEY=ABC
JIRA_ISSUE_TYPE=Story
```

Create issues after reviewing `impact.json`:

```powershell
python cli.py jira-create --impact out/impact.json
```

## Production hardening checklist

Before enterprise rollout, add:

- Central graph storage: Neo4j or PostgreSQL instead of only JSON.
- Job queue: Celery/RQ/Arq for long repo scans.
- Scheduled incremental indexing by Git commit SHA.
- Repo access control and audit logs.
- Secrets management for Jira tokens.
- CI pipeline to run extractor tests against representative Spring Boot and Angular repos.
- Enterprise-specific domain alias dictionary in `enterprise_graphify/rag.py`.
- JavaParser/tree-sitter plugin if your codebase uses patterns the regex extractor cannot handle.

The current implementation is a production-oriented local/server foundation, but production rollout still requires deployment, auth, monitoring, and your company-specific parser test suite.

## Latest fixes

This build includes the Copilot-context quality fixes needed for large enterprise repositories:

- Retrieved code previews are written into `COPILOT_CONTEXT.md` from `rag_matches.preview`.
- `analysis_mode.indexed_retrieval_enabled` and `analysis_mode.retrieval_source` correctly show whether SQLite indexed retrieval was used.
- `impact.json` now includes `evidence_paths` and fuller high-value `evidence_edges` so Copilot can trace FE API -> backend endpoint -> controller/method -> service -> repository/entity/field.
- Noisy generic fields such as `id`, `createdDate`, `updatedDate`, `version`, and `RepositoryRoot` are filtered from impacted nodes, Jira drafts, and Copilot pack output unless explicitly requested by the requirement.
