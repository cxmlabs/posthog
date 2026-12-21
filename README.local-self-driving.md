# Run PostHog and self-driving locally

This branch runs PostHog and its self-driving feature (signals, reports, scouts, sandbox agents) on one Mac.
It needs no PostHog Cloud account and no Anthropic or OpenAI key: each model call goes to Gemini through a local gateway.

Base commit: `2cece7a46d` of PostHog `master`. Tested on macOS with Apple silicon and OrbStack.

> [!WARNING]
> This repository is public. Keep keys, customer data and private host names out of commits, pull requests and comments.

## What differs from PostHog

| Where                       | Change                            | Reason                                                                              |
| --------------------------- | --------------------------------- | ----------------------------------------------------------------------------------- |
| `nodejs/package.json`       | `start:dev` runs without `watch`  | File watchers used all the macOS FSEvents streams, and Flox then failed to activate |
| `services/mcp/package.json` | `dev` runs without `watch`        | Same reason                                                                         |
| `.env`, `.env.local`        | Local settings, ignored by git    | Route the model calls to the local gateway                                          |
| Docker                      | Three gateway containers          | Replace the PostHog AI gateway                                                      |
| Local database              | Flags, signal sources, AI consent | Remove the commercial limits and control the cost                                   |

After you change code in `nodejs` or `services/mcp`, restart that process: it does not reload on its own.

The branch also contains the Cloud Ex Machina warehouse source (pull requests #1 and #3) and its signal emitter (pull request #2).
Self-driving does not need them.

## Start

With a coding agent, open this checkout and ask: "Run PostHog and self-driving locally".
The `running-self-driving-locally` skill guides it. It asks you for the installations on your Mac, for the Gemini key, and before each expense.

Without an agent:

1. Clone this branch.

   ```bash
   git clone --filter=blob:none -b spike/local https://github.com/cxmlabs/posthog posthog-local && cd posthog-local
   alias sd="$PWD/.agents/skills/running-self-driving-locally/scripts/sd"
   ```

2. Check the Mac. `sd doctor` names what is missing (Xcode Command Line Tools, Docker runtime, Flox, `/etc/hosts`, ports), why, and gives an example. These changes are yours: `sd` installs nothing on the Mac.

   ```bash
   sd doctor
   ```

3. Start PostHog. The first time takes about one hour and 60 GB of disk.

   ```bash
   sd prepare      # tools, packages and Docker images of the checkout
   sd key          # asks for a Gemini API key
   sd gateway 30   # model gateway, with a limit of 30 USD for 30 days
   sd env          # .env.local
   sd start
   sd configure    # demo project, flags, signal sources
   ```

4. Open <http://localhost:8010/project/1/inbox> with `test@posthog.com` / `12345678`.

`sd help` lists the other commands. [The skill](.agents/skills/running-self-driving-locally/SKILL.md) explains GitHub, the self-driving loop with its costs, and the scouts. [The troubleshooting page](.agents/skills/running-self-driving-locally/references/troubleshooting.md) lists the known failures.

## Model gateway

PostHog and its sandbox agents speak to an AI gateway on port 8080. Two pieces replace it:

- **Caddy** answers the routes that only PostHog uses (model list, agent tokens) and sends the model calls to LiteLLM.
- **LiteLLM** translates the Claude, GPT and DeepSeek model names to Gemini models, embeddings included. Redis stores the spend, and LiteLLM refuses the calls above the limit.

The files are in `.agents/skills/running-self-driving-locally/scripts/gateway/`. The key and the limit are in `~/.config/posthog-self-driving/`, outside the repository.
The gateway does not check who calls it, so it listens on `127.0.0.1` only.

## GitHub App and scouts

- An agent can read and write each repository of the GitHub App installation. The team shares one App, Daneel: ask a GitHub admin of the organization for its credentials.
- The "Disconnect" button of PostHog uninstalls the App from the GitHub organization when no other local connection uses it. Do not use it with a shared App.
- The scheduled scouts are off by default, because each run costs money. `sd configure --scouts` turns on the scout that checks the merged reports, with at most 6 runs a day. `sd configure --no-scouts` turns it off.
- `sd configure` creates the `cxm-opportunity-verdict` scout and turns on Monitoring, also with the scheduled scouts off. The scout runs only for the `agent` check of a merged Cloud Ex Machina report, within the same 6 runs a day.

## Results and limits

| Step                                          | Result                                                                         |
| --------------------------------------------- | ------------------------------------------------------------------------------ |
| App, analytics, Self-driving page             | Works                                                                          |
| Signals grouped into a report                 | Works with Gemini, about 0.05 USD for four signals                             |
| Research agent in a Docker sandbox            | Works, on an error that PostHog found in its own sandbox build                 |
| Scout                                         | Starts and explores the data. It did not finish: it was stopped at about 6 USD |
| Research on a connected repository            | Works: 16 minutes, about 5 USD for a small bug                                 |
| "Implement" button, draft pull request        | Works: 12 minutes, about 9 USD for the same bug. Review the result             |
| Agent that repairs the CI of its pull request | Not tested                                                                     |
| Desktop app                                   | Not tested                                                                     |

- The implementation agent does not receive the number of the source ticket. In a repository that requires one, it can invent a number: check the branch, the title and the description.
- The agent commits through the GitHub API, so the local git hooks of the repository do not run.
- `recording-rasterizer` does not start (native modules are missing), so some replay features do not work.
- `personhog-leader` restarts in a loop. It did not block the steps above.
- Some Docker runtimes publish the development ports to the local network. In OrbStack, set `docker.expose_ports_to_lan` to `false`.
