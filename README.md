# Agent Maxi

Agent Maxi is a personal finance assistant that reconciles bank purchase notifications with an existing Notion expense database and delivers financial insights through messaging.

The project is in early development. It currently provides a health endpoint, its AWS Lambda adapter, and an initial AWS SAM template.

## Requirements

- [uv](https://docs.astral.sh/uv/), which installs the Python version in `.python-version` when it is missing
- [AWS SAM CLI](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html) for infrastructure checks
- [Docker](https://docs.docker.com/get-started/get-docker/) for container builds and local Lambda invocation

Local development and tests need no AWS or provider credentials.

## Setup

Run all commands from the repository root.

```bash
uv venv
uv pip install --python .venv/bin/python -r requirements-dev.txt
```

## Run the API

```bash
.venv/bin/python -m uvicorn maxi.api.app:app --app-dir src --reload
```

```bash
curl http://127.0.0.1:8000/health
# {"status":"ok"}
```

Interactive API documentation is available at <http://127.0.0.1:8000/docs>.

## Checks

```bash
.venv/bin/ruff format --check .
.venv/bin/ruff check .
.venv/bin/python -m pytest
git diff --check
```

To apply formatting and safe lint fixes:

```bash
.venv/bin/ruff check --fix .
.venv/bin/ruff format .
```

[CI](.github/workflows/ci.yml) runs the Ruff and Pytest checks on pull requests and pushes to `main`. It also verifies that dependencies are compatible, that the Lambda handler imports with runtime dependencies only, and that the SAM template is valid.

## Infrastructure

Validate the template, without AWS credentials:

```bash
sam validate --lint
```

With Docker running, build the function and invoke the health route locally:

```bash
sam build --use-container
sam local start-api
curl http://127.0.0.1:3000/health # in another terminal
```

## Project layout

| Path | Contents |
| --- | --- |
| `src/maxi/api` | HTTP routes and request validation |
| `src/maxi/application` | Workflow orchestration |
| `src/maxi/domain` | Financial models and deterministic rules |
| `src/maxi/integrations` | External service and persistence adapters |
| `src/maxi/handlers` | AWS Lambda entry points |
| `src/requirements.txt` | Runtime dependencies packaged by SAM |
| `requirements-dev.txt` | Runtime and local development dependencies |
| `tests` | Unit and integration tests |
| `template.yaml` | AWS SAM infrastructure |
