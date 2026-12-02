# Run PostHog and self-driving locally

This branch runs PostHog and its self-driving feature (signals, reports, scouts, sandbox agents) on one Mac.
It needs no PostHog Cloud account and no Anthropic or OpenAI key: each model call goes to Gemini through a local gateway.

Base commit: `d0c97ae8a4` of PostHog `master`. Tested on macOS with Apple silicon and OrbStack.

> [!WARNING]
> This repository is public. Keep keys, customer data and private host names out of commits, pull requests and comments.

## What differs from PostHog

| Where                       | Change                            | Reason                                                                              |
| --------------------------- | --------------------------------- | ----------------------------------------------------------------------------------- |
| `nodejs/package.json`       | `start:dev` runs without `watch`  | File watchers used all the macOS FSEvents streams, and Flox then failed to activate |
| `services/mcp/package.json` | `dev` runs without `watch`        | Same reason                                                                         |
| `.env`, `.env.local`        | Local settings, ignored by git    | Route the model calls to the local gateway                                          |
| Outside the repository      | Three gateway containers          | Replace the PostHog AI gateway                                                      |
| Local database              | Flags, signal sources, AI consent | Remove the commercial limits and control the cost                                   |

After you change code in `nodejs` or `services/mcp`, restart that process: it does not reload on its own.

The branch also contains the Cloud Ex Machina warehouse source (pull request #1) and its signal emitter (pull request #2).
Self-driving does not need them.

## 1. Prepare the Mac

1. Install a Docker runtime and Flox 1.19.1 or later. Flox supplies the Python, Node and Rust versions.

   ```bash
   brew install --cask flox
   ```

2. Add the service names to `/etc/hosts`. Without the IPv6 line, each connection to `db` or `kafka` takes 5 seconds more.

   ```text
   127.0.0.1 db redis7 kafka clickhouse clickhouse-coordinator objectstorage seaweedfs temporal
   ::1 db redis7 kafka clickhouse clickhouse-coordinator objectstorage temporal
   ```

3. Download the Docker images before the first start. PostHog stops the start after 300 seconds, and the first download can take longer.

   ```bash
   docker compose -f docker-compose.dev.yml pull
   ```

## 2. Start the model gateway

PostHog and its sandbox agents speak to an AI gateway on port 8080. Two pieces replace it:

- **Caddy** answers the routes that only PostHog uses (model list, agent tokens) and sends the model calls to LiteLLM.
- **LiteLLM** translates the Claude, GPT and DeepSeek model names to Gemini models, embeddings included. Redis stores the spend.

Create a folder outside the repository with three files.

`keys.env` (mode 600):

```text
GEMINI_API_KEY=<your key>
LITELLM_MASTER_KEY=<a random value>
```

`litellm.yaml`:

```yaml
model_list:
  - model_name: claude-opus-5-5
    litellm_params: { model: gemini/gemini-3.8-flash, api_key: os.environ/GEMINI_API_KEY }
  - model_name: claude-sonnet-5-5
    litellm_params: { model: gemini/gemini-3.8-flash, api_key: os.environ/GEMINI_API_KEY }
  - model_name: claude-sonnet-5
    litellm_params: { model: gemini/gemini-3.8-flash, api_key: os.environ/GEMINI_API_KEY }
  - model_name: claude-sonnet-4-5
    litellm_params: { model: gemini/gemini-3.8-flash, api_key: os.environ/GEMINI_API_KEY }
  - model_name: claude-sonnet-4-6
    litellm_params: { model: gemini/gemini-3.8-flash, api_key: os.environ/GEMINI_API_KEY }
  - model_name: claude-haiku-4-5
    litellm_params: { model: gemini/gemini-3.5-flash-lite, api_key: os.environ/GEMINI_API_KEY }
  - model_name: gpt-6-luna
    litellm_params: { model: gemini/gemini-3.8-flash, api_key: os.environ/GEMINI_API_KEY }
  - model_name: gpt-6-sol
    litellm_params: { model: gemini/gemini-3.8-flash, api_key: os.environ/GEMINI_API_KEY }
  - model_name: gpt-6.1-terra
    litellm_params: { model: gemini/gemini-3.8-flash, api_key: os.environ/GEMINI_API_KEY }
  - model_name: gpt-4.1
    litellm_params: { model: gemini/gemini-3.8-flash, api_key: os.environ/GEMINI_API_KEY }
  - model_name: deepseek-ai/deepseek-v4.1-flash-1017-fast
    litellm_params: { model: gemini/gemini-3.5-flash-lite, api_key: os.environ/GEMINI_API_KEY }
  - model_name: text-embedding-3-small
    litellm_params: { model: gemini/gemini-embedding-2, api_key: os.environ/GEMINI_API_KEY, dimensions: 1536 }
  - model_name: text-embedding-3-large
    litellm_params: { model: gemini/gemini-embedding-2, api_key: os.environ/GEMINI_API_KEY, dimensions: 3072 }

litellm_settings:
  drop_params: true

general_settings:
  master_key: os.environ/LITELLM_MASTER_KEY

router_settings:
  redis_host: ph-litellm-redis
  redis_port: 6379
  provider_budget_config:
    gemini:
      budget_limit: 30
      time_period: 30d
```

LiteLLM refuses the calls when the spend reaches `budget_limit` (USD) in `time_period`.

`Caddyfile`:

```caddyfile
{
 auto_https off
 admin off
}

:8080 {
 log {
  format json
 }

 handle /livez {
  respond 200
 }

 handle /v1/tokens/revoke {
  header Content-Type application/json
  respond `{"revoked":true}` 200
 }

 handle /v1/models {
  header Content-Type application/json
  respond `{"data":[{"id":"claude-opus-5-5","owned_by":"anthropic","allowed":true},{"id":"claude-sonnet-5-5","owned_by":"anthropic","allowed":true},{"id":"claude-sonnet-5","owned_by":"anthropic","allowed":true},{"id":"gpt-6-luna","owned_by":"openai","allowed":true},{"id":"gpt-6-sol","owned_by":"openai","allowed":true},{"id":"gpt-6.1-terra","owned_by":"openai","allowed":true},{"id":"deepseek-ai/deepseek-v4.1-flash-1017-fast","owned_by":"baseten","allowed":true}]}` 200
 }

 handle /v1/tokens {
  header Content-Type application/json
  respond `{"token":"phe_stub_local"}` 201
 }

 @llm path /v1/messages /v1/messages/* /v1/chat/completions* /v1/responses* /v1/embeddings*
 handle @llm {
  reverse_proxy ph-litellm:4000 {
   header_up -X-Api-Key
   header_up -Anthropic-Beta
   header_up Authorization "Bearer {env.LITELLM_MASTER_KEY}"
   header_down -Request-Id
   header_down -X-Request-Id
   flush_interval -1
  }
 }

 handle {
  respond "gateway-stub: unknown route" 404
 }
}
```

Start the containers from that folder:

```bash
docker network create ph-gw
docker run -d --name ph-litellm-redis --network ph-gw -v ph-litellm-redis:/data redis:7-alpine redis-server --appendonly yes
docker run -d --name ph-litellm --network ph-gw --env-file keys.env -p 127.0.0.1:4000:4000 \
  -v "$PWD/litellm.yaml:/app/config.yaml:ro" ghcr.io/berriai/litellm:v1.108.21 --config /app/config.yaml --port 4000
docker run -d --name ph-gateway-stub --network ph-gw --env-file keys.env -p 127.0.0.1:8080:8080 \
  -v "$PWD/Caddyfile:/etc/caddy/Caddyfile:ro" caddy:2.10.0
```

The gateway does not check who calls it. Keep its ports on `127.0.0.1`.

Read the spend:

```bash
docker exec ph-litellm-redis redis-cli get provider_spend:gemini:30d
```

## 3. Configure PostHog

1. Run `flox activate` one time. It copies `.env.example` to `.env`.
2. Create `.env.local`:

   ```text
   AI_GATEWAY_URL=http://localhost:8080/v1
   AI_GATEWAY_API_KEY=<the local default in posthog/settings/web.py>
   SANDBOX_PROVIDER=docker
   SANDBOX_AI_GATEWAY_URL=http://localhost:8080
   SANDBOX_AI_GATEWAY_MINT_KEY=<any value>
   SANDBOX_AI_GATEWAY_PRODUCTS=signals_scout,signals_research,signals_implementation,signals_repo_selection,signals_custom_agent,signals_inbox,signals_chat,signals_scout_suggestions,posthog_code,background_agents
   ```

   The three `SANDBOX_AI_GATEWAY_*` values work only together.

3. Select the services. This command excludes the PostHog gateway, because the local one uses the same port.

   ```bash
   hogli dev:apply product_analytics session_replay feature_flags error_tracking workflows tasks mcp --exclude ai-gateway
   ./bin/download-mmdb
   ```

## 4. Start and stop

```bash
hogli start -d
curl -s -o /dev/null -w '%{http_code}\n' http://localhost:8010/_health   # 200 when the app is ready
./tools/phrocs/dist/phrocs stop --timeout 60
```

- Use `_health`, not `hogli wait`. `hogli wait` can time out on `embedding-worker` although the app works.
- On the first start, some Node services stop because the migrations or Redis are not ready. Start again after the migrations end.
- `phrocs stop` can leave child processes, and the Docker services keep running.

`flox activate` loads only `.env`, so a bare `manage.py` command uses the wrong ClickHouse database.
Save this wrapper as `pm`, next to a checkout named `app`:

```bash
#!/usr/bin/env bash
# Runs manage.py with the env files that bin/start loads, in the same order of precedence.
set -uo pipefail
root="$(cd "$(dirname "$0")" && pwd)"
cd "$root/app" || exit 1
for f in .env.local .env.development .env.services; do
  while IFS='=' read -r k v || [[ -n $k ]]; do
    if [[ $k =~ ^[A-Za-z_][A-Za-z0-9_]*$ && -z ${!k+x} ]]; then export "$k=$v"; fi
  done < "$f"
done
exec flox activate -- python manage.py "$@"
```

## 5. Load the data and set the flags

```bash
./pm generate_demo_data --skip-flag-sync
./pm setup_background_agents
```

The first command creates the demo project. The second one prepares the agents (OAuth app, `tasks` flag, skills).

Then run this code in `./pm shell`. It assumes that the demo project has ID 1.
The `signals-report-monitoring` flag sends a merged report to `monitoring`, so its checks run before the report resolves.
An `agent` check at the end of the window runs only for a project that `signals-scout` enrolls, and enrollment also schedules scouts.
So the code enrolls project 1 with a daily run cap. Two scouts stay enabled: the CxM scout `cxm-assessment-verdict`, and `signals-scout-inbox-validation`, which runs each `agent` check that names no scout.
The two scouts and each `agent` check share the cap. Create the CxM scout in project 1 before the first CxM report: this code does not create it.

```python
import json

from posthog.models import Organization
from products.feature_flags.backend.models.feature_flag import FeatureFlag
from products.signals.backend.models import SignalScoutConfig, SignalSourceConfig, SignalTeamConfig

# AI features need this consent.
Organization.objects.update(is_ai_data_processing_approved=True)

# Remove the commercial limits of self-driving.
FeatureFlag.objects.filter(key__in=["self-driving-free-trial", "self-driving-quota-enforcement"]).update(active=False)


def put(key: str, payload: dict) -> None:
    flag, _ = FeatureFlag.objects.get_or_create(team_id=1, key=key, defaults={"name": key, "created_by_id": 1})
    flag.active, flag.deleted = True, False
    flag.filters = {
        "groups": [{"properties": [], "rollout_percentage": 100}],
        "payloads": {"true": json.dumps(payload)},
    }
    flag.save()


# Use one model name for each step. The gateway maps it to Gemini.
put(
    "signals-pipeline-models",
    {"team_configs": {"*": {"steps": {"*": {"runtime_adapter": "claude", "model": "claude-opus-5-5"}}}}},
)
# Each run costs money: enroll project 1 only, at most 6 runs a day, and seed one canonical scout enabled, `signals-scout-inbox-validation`.
put(
    "signals-scout",
    {
        "guaranteed_team_ids": [1],
        "team_configs": {
            "1": {
                "max_runs_per_tick": 1,
                "max_runs_per_day": 6,
                "enabled_skills": [],
                "withheld_skills": ["signals-scout-dreaming"],
            }
        },
    },
)
put("signals-report-monitoring", {})

# Pause each scout that an earlier tick enabled, except the two that stay enabled.
SignalScoutConfig.objects.for_team(1).exclude(
    skill_name__in=["cxm-assessment-verdict", "signals-scout-inbox-validation"]
).update(enabled=False, status=SignalScoutConfig.Status.PAUSED_BY_USER, pause_reason=None)

# PostHog drops a signal without an error when its source has no enabled row.
SignalSourceConfig.objects.update_or_create(
    team_id=1, source_product="github", source_type="issue", defaults={"enabled": True}
)

# No automatic pull request.
SignalTeamConfig.objects.update_or_create(team_id=1, defaults={"autostart_enabled": False})
```

## 6. Connect GitHub (optional)

Research on code and pull requests need a GitHub App. Without one, a report can stop at `pending_input`.

1. Create an App, or use one that you own. `docs/internal/sandboxes-setup-guide.md` lists the permissions.
2. Add `GITHUB_APP_CLIENT_ID`, `GITHUB_APP_CLIENT_SECRET`, `GITHUB_APP_SLUG` and `GITHUB_APP_PRIVATE_KEY` to `.env`, then restart.
3. Connect the App in the project settings.

> [!CAUTION]
>
> - Install the App only on the repositories that the agents can change. An agent can read and write each repository of the installation.
> - The "Disconnect" button of PostHog uninstalls the App from the GitHub organization when no other local connection uses it. Do not use it with a shared App.

## 7. Check self-driving

```bash
./pm emit_signals_from_llm --team-id 1 --type github --theme "checkout fails on Safari" --count 4
```

The signals become one report in about 3 minutes. Open <http://localhost:8010/project/1/inbox>.
The list shows only the reports that a research agent judged. Open a report that stopped before research by its direct link.

## Results and limits

| Step                                                   | Result                                                                         |
| ------------------------------------------------------ | ------------------------------------------------------------------------------ |
| App, analytics, Self-driving page                      | Works                                                                          |
| Signals grouped into a report                          | Works with Gemini, about 0.05 USD for four signals                             |
| Research agent in a Docker sandbox                     | Works, on an error that PostHog found in its own sandbox build                 |
| Scout                                                  | Starts and explores the data. It did not finish: it was stopped at about 6 USD |
| Research on a connected repository, task, pull request | Not tested                                                                     |
| Desktop app                                            | Not tested                                                                     |

- `recording-rasterizer` does not start (native modules are missing), so some replay features do not work.
- `personhog-leader` restarts in a loop. It did not block the steps above.
- Some Docker runtimes publish the development ports to the local network. In OrbStack, set `docker.expose_ports_to_lan` to `false`.
