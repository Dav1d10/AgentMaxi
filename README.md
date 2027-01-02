# Agent Maxi

Agent Maxi is a personal finance assistant that reconciles bank purchase notifications with an existing Notion expense database and delivers financial insights through messaging.

The project is in early development. It currently provides a health endpoint, its AWS Lambda adapter, an AWS SAM template, a read-only adapter for the Notion ledger, and an engine that answers financial queries about it.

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

## Configuration

Maxi reads these variables at startup. Values are case-sensitive.

| Variable | Purpose and accepted values | Default |
| --- | --- | --- |
| `MAXI_ENVIRONMENT` | Environment label for the service and its logs. Use `local`, `development`, or `production`. | `local` |
| `MAXI_LOG_LEVEL` | Minimum level for Maxi's application logs. Use `DEBUG`, `INFO`, `WARNING`, `ERROR`, or `CRITICAL`. | `INFO` |

Maxi emits one JSON log record per request that meets the log level. Unexpected
errors before response headers are sent return a generic HTTP 500 with a
server-generated `request_id` that matches the error log. The error log contains
the exception type and up to 20 code locations with file names, line numbers,
and function names. It omits the exception message. Keep `MAXI_LOG_LEVEL` at
`ERROR` or below to retain those records.

### Notion access

The ledger adapter reads these variables only when it is used. The HTTP service
starts without them.

| Variable | Purpose |
| --- | --- |
| `MAXI_NOTION_TOKEN` | Token of the Notion integration. Treat it as a secret. |
| `MAXI_NOTION_DATA_SOURCE_ID` | ID of the `Transactions` data source, from **Manage data sources → Copy data source ID**. |

The integration needs only the read content capability, and access to both
`Transactions` and the database behind its `Monthly Services` relation. Without
the second one, Notion omits the relation and the read fails.

To check access, save both variables in `.env.local`, which Git ignores. The
command reads the whole ledger and prints only counts and dates:

```bash
uv run --no-project --env-file .env.local .venv/bin/python scripts/check_notion.py
```

### Merchant groups

The same merchant can appear in the ledger under several titles. Maxi adds them
up as one merchant only when the owner has approved the group. Any other title
stays separate.

Propose groups from the titles in the ledger. This needs the Notion variables
above. The file contains real merchants, so the command writes only to a path
that Git ignores, and it does not replace an existing file:

```bash
uv run --no-project --env-file .env.local .venv/bin/python scripts/merchant_groups.py propose
```

Review `.private/merchant-groups.json`. Similar names are not proof that two
titles are the same merchant, so correct or remove groups as needed. `merchant`
is the name that represents the group. Titles under `ungrouped` stay separate
unless you move them to a group. Then set `approved` to `true`.

Store the approved file, using AWS credentials for the target project and the
`MerchantEquivalencesTableName` stack output:

```bash
AWS_DEFAULT_REGION=us-east-2 .venv/bin/python scripts/merchant_groups.py store --table "$maxi_merchant_table"
```

The command rejects a file that is not approved or that contradicts itself. It
lists where each problem is, such as `group 12, title 3`, without printing the
merchant. Groups and titles are counted from 1, in the order of the file. Use
`--replace` only after reviewing the entire file against the latest corrections.
It overwrites all stored groups and fails if the table changes during the write.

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

`template.yaml` defines the function, its HTTP API, a log group that keeps records for 14 days, a role that can write only to that log group, an encrypted DynamoDB table for the approved merchant equivalences, and a monthly cost budget. The function does not use the table yet, so its role has no access to it. `samconfig.toml` sets the stack name (`maxi-development`) and the region (`us-east-2`) for the commands below.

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

### Deploy

Deployment creates AWS resources that can incur cost. Use credentials for the target AWS project. Before deploying, confirm its region in AWS Settings under **View all projects → Overview → Additional Info → Region**, and update `samconfig.toml` if it differs from `us-east-2`.

```bash
sam build --use-container && (
  printf 'Budget alert email: '
  IFS= read -rs maxi_budget_email || exit
  printf '\n'
  sam deploy --parameter-overrides "BudgetAlertEmail=$maxi_budget_email"
)
```

SAM shows the planned changes and asks for confirmation before applying them. The first deployment also creates the `aws-sam-cli-managed-default` stack, whose S3 bucket stores deployment packages; SAM creates it before asking.

The prompt keeps the email out of shell history. Keep the address out of the repository and omit `--save-params` when supplying it. For later deployments with the same address, run `sam build --use-container && sam deploy` to reuse the stored value.

### Verify

```bash
sam list stack-outputs
```

Set `maxi_api_url` to the `ApiUrl` output and request `/health`.

```bash
maxi_api_url='https://your-api-id.execute-api.us-east-2.amazonaws.com'
curl -i "${maxi_api_url%/}/health"
```

The public route returns `200` with `{"status":"ok"}`. API Gateway applies a best-effort throttle of 5 requests per second with a burst of 10. Throttled requests receive `429`.

### Read logs

```bash
sam logs --name MaxiApiFunction --start-time '10min ago'
sam logs --name MaxiApiFunction --tail
```

### Cost alerts

The USD 5 monthly budget covers the entire AWS project. It emails when the month's cost passes USD 1 and USD 5, and counts usage paid with AWS credits. Spending can continue after an alert. Budgets without actions are free. [AWS Budgets pricing](https://aws.amazon.com/aws-cost-management/aws-budgets/pricing/)

- In the Billing and Cost Management console, find the budget using the `BudgetName` stack output. AWS sends a verification email after the first deployment. Alerts start after the recipient opens its link while signed in to the AWS project. The link expires after 12 hours. If it expired or never arrived, send it again from the budget's page in the console.
- Cost data is updated up to three times a day, so alerts can arrive many hours after the usage.

### Tear down

```bash
sam delete
```

Answer yes to deleting the stack and its `maxi-development` folder in S3. This removes the API, function, role, log group with its logs, and budget. The merchant equivalences table remains, with deletion protection on, and a new deployment creates another one. To delete it, turn off its deletion protection in the DynamoDB console first. Cost alerts stop at that point, so check the Billing console for charges that post later.

The `aws-sam-cli-managed-default` stack and its bucket remain because other SAM applications in the region may share them. S3 records a delete marker for each deleted key, so the packages' object versions remain billable. In a shared bucket, use **Show versions** in the S3 console to remove object versions and delete markers under `maxi-development/`. If the bucket is dedicated to Maxi, use **Empty** in the S3 console and then delete the managed stack from the CloudFormation console.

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
| `scripts` | Commands that use live services |
| `tests` | Unit and integration tests, and the [financial evaluation cases](tests/evaluation/FINANCIAL_EVALUATION.md) |
| `template.yaml` | AWS SAM infrastructure |
| `samconfig.toml` | SAM deployment settings |
