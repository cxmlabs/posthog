---
name: running-self-driving-locally
description: >
  Sets up, starts, stops and checks PostHog and its self-driving loop (signal, report, draft pull request) on one Mac from the
  spike/local branch, with Gemini behind a local model gateway and a spend limit. Use when a person asks to install, run, restart
  or stop PostHog on this branch, to run or test self-driving, to send a ticket to self-driving, to connect the GitHub App, to turn
  scouts on or off, to read or change the spend limit, or when the "Implement" button fails with "AI gateway isn't configured",
  port 8080 does not answer, a report does not appear, or an agent run stays silent.
---

# Running PostHog and self-driving locally

One script does the work: `scripts/sd` in this folder. Set a short name once per shell, then use `$SD <command>`:

```bash
SD=.agents/skills/running-self-driving-locally/scripts/sd
$SD help
```

[README.local-self-driving.md](../../../README.local-self-driving.md) holds the facts: what this branch changes, the results and the limits.

## Rules

- **The machine belongs to the person.** Do not install Xcode tools, Homebrew, a Docker runtime or Flox, do not edit `/etc/hosts`, do not stop another stack. Show what `sd doctor` reports, give its example command, and wait. Do it only when the person asks for it.
- **Never show a secret.** Do not print `gateway.env`, `.env` or `.env.local`, and do not put a key in a command argument. Secrets go through the standard input of `sd`.
- **Keep model keys out of `.env` and `.env.local`.** PostHog loads these files, and a call could then skip the gateway and its limit.
- **Ask before money or pull requests.** State the expected cost, then wait for a yes before step 6B, step 6C and `sd configure --scouts`.
- **This repository is public.** Keep keys, customer data, private repository names and host names out of commits, pull requests and comments.
- Run the long commands (`prepare`, `start`, `configure`, `watch`) in the background with no time limit, and report their progress.

## 1. Choose the entry point

Run `$SD doctor` first, in each case. It changes nothing. Then `curl -s -o /dev/null -w '%{http_code}' http://localhost:8010/_health` tells if a PostHog runs (200).

| Situation                                                    | Go to                         |
| ------------------------------------------------------------ | ----------------------------- |
| `doctor` reports another `KO` in the machine part            | Step 2                        |
| The checkout is new (`The Flox environment is not complete`) | Step 2                        |
| Only the key, the gateway or `.env.local` is missing         | Step 3                        |
| All is `ok`, PostHog is stopped                              | `$SD start`, then step 4 or 6 |
| PostHog runs from this checkout                              | Step 5 or 6                   |
| PostHog runs from another checkout                           | "Another PostHog" in step 2   |

## 2. Prepare the machine and the checkout

Tell the person before you start: the first installation takes about one hour and about 60 GB of disk.

1. Show each `KO` and `WARN` of the machine part, with its reason. The person fixes them in their own way. Run `$SD doctor` again until no machine `KO` is left.
2. Run `$SD prepare`. It downloads the tools, the packages, the GeoIP database and the Docker images. After an interruption, run it again: it continues. Exit code 4 means that the machine is not ready and that nothing was changed. Flox can print a `sudo` command for `/etc/hosts`: ignore it when `doctor` shows `ok` for the names.

The 60 GB are for an empty Mac. The Docker images and the Flox packages that are already there are not downloaded again.

While a download runs, ask the questions of step 3, so that the person does not wait twice.

### Another PostHog or another stack holds the ports

Only one PostHog runs at a time on a Mac. `sd prepare` works in the meantime, and `sd start` does not.

- **Another checkout of PostHog:** offer to use that instance as it is. Other people can use it too, so the person warns them before a stop. To stop it, they run `sd stop`, or `./tools/phrocs/dist/phrocs stop`, in that checkout.
- **The checkouts share one database.** The Docker services belong to the `posthog` project, whatever the checkout. The migrations and `sd configure` of one checkout also apply to the other one.
- **Another stack:** the person stops it in its own way.

## 3. Start the model gateway

PostHog sends each model call to this gateway, which calls Gemini. Ask the person two things, and wait for the answers:

1. **The Gemini API key.** Two ways:
   - the person runs `$SD key` in their own terminal and pastes the key (hidden input);
   - or, if the person agrees, you read it from their vault and pipe it, for example `op read "<reference>" | $SD key`. The key must not appear in your output.
2. **The spend limit for 30 days**, in USD. The default is 30. If a gateway already runs, read `$SD spend` first and show it: the spend is kept, so a limit near the current spend leaves nothing.

Then:

```bash
$SD gateway 30   # the answer of the person
$SD env
```

`sd gateway` tests one model call and one embedding. The containers start again with Docker. To change the limit later, run `$SD gateway <new-limit>`: the spend is kept. `$SD spend` shows both.

## 4. Start PostHog

```bash
$SD start
$SD configure
```

The first start takes up to 45 minutes. `configure` creates the demo project (about 8 minutes the first time) and sets the flags and the signal sources. You can run it again: it keeps what a person changed. Run it again after you connect the Cloud Ex Machina source: it creates that signal source row only when the source exists.

Check, then report to the person:

- <http://localhost:8010> opens with `test@posthog.com` / `12345678`.
- One chart shows data.
- <http://localhost:8010/project/1/inbox> opens.

`recording-rasterizer` and `personhog-leader` can show as stopped. This is known and has no effect on self-driving.

A person who wants only PostHog can stop here. Tell them that **the scouts are off** (step 7).

## 5. Connect GitHub

Research on real code and pull requests need a GitHub App. The team shares one App, **Daneel**.

1. Tell the person to ask a GitHub admin of the organization for the credentials of the Daneel App: the client ID, the client secret, the slug and the private key (a `.pem` file). They are not in this repository.
2. Save them. The client secret comes from the standard input. Then delete the `.pem` file.

   ```bash
   $SD github-app <client-id> <slug> <path-to-private-key.pem>   # run by the person, or with the secret piped from a vault
   $SD stop && $SD start
   $SD connect-github
   ```

3. Tell the person the number of repositories that `connect-github` prints: the agents can read and change each of them.

**Never click "Disconnect" for this App in PostHog.** It can uninstall the App from the organization, for the whole team.

## 6. Run the loop

Do the steps in order. "Run self-driving" means step A. Then offer B and C, with their costs.

| Step | What it proves                      | Measured cost and time | Needs GitHub |
| ---- | ----------------------------------- | ---------------------- | ------------ |
| A    | Signals become one report           | 0.05 USD, 3 minutes    | No           |
| B    | An agent researches a real ticket   | 5 USD, 16 minutes      | Yes          |
| C    | An agent opens a draft pull request | 9 USD, 12 minutes      | Yes          |

The first agent run also builds the sandbox image, which takes several minutes.

**`sd watch <max-usd>` follows a run and stops the agents of that report above the limit.** Start it in the background before the action that it follows. Its exit codes: 0 finished, 1 failed, 2 limit reached and run stopped, 3 no result after 60 minutes.

### A. Signals to report

```bash
$SD watch 1
$SD manage emit_signals_from_llm --team-id 1 --type github --theme "checkout fails on Safari" --count 4 --seed <new-number>
```

Use a new `--seed` each time. With the same one, the signals join the earlier report.

Success: `watch` prints a report. Without a connected repository, it can stop at `pending_input`, which is correct. With one, the research starts on its own, and the limit of 1 USD stops it.
The inbox lists only the reports that an agent judged. Open another one by its link: `http://localhost:8010/project/1/inbox/reports/<report-id>`.

### B. Real ticket to report

1. Ask the person for a small, well-described ticket with no customer data. Write it in a JSON file outside the repository:

   ```json
   { "identifier": "ABC-123", "title": "…", "description": "… name the repository here …", "url": "https://…" }
   ```

2. State the cost, wait for a yes, then:

   ```bash
   $SD watch 8
   $SD emit-ticket <file.json>
   ```

Success: the report is `ready`, and it names the correct repository and the correct files. Read it before you say so.

### C. Report to draft pull request

1. State the cost and the repository that receives the pull request. Wait for a yes.
2. The person, or you if they agree, clicks "Implement" on the report. Then run `$SD watch 12 <report-id>`.
3. Review the pull request before you call it a success:
   - The ticket number in the branch, the title and the description is the real one. An agent invented one in an earlier run.
   - The diff does what the ticket asks, and nothing more.
   - The tests pass, and the new test fails without the fix.
   - The hooks and the formatter of the repository were run. The agent commits through the GitHub API, so the local hooks do not run.

   Report each defect. A draft pull request is not yet a correct one.

To stop the agents at any time: `$SD cancel <report-id>`. Without an ID, it stops each run of the project, also those of other people on a shared instance.

## 7. Scouts

Scouts are agents that PostHog starts on a schedule to look for problems. **They are off by default**, because each run costs money: one run was stopped at about 6 USD.

Tell the person that they exist and how to turn them on. Run the command only if they ask:

```bash
$SD configure --scouts      # at most 6 runs a day, only the scout that checks the merged reports
$SD configure --no-scouts   # off again
```

With `--scouts`, a free check skips a run that has nothing to validate. The limit of the gateway still applies.

`sd configure` also creates the `cxm-opportunity-verdict` scout and turns on Monitoring, also with the scouts off.
A merged report then stays in Monitoring, and this scout answers its `agent` check: it reads the `lifecycle_stage` of the Cloud Ex Machina opportunity, 720 hours after the merge.
It never runs on a schedule. Each check run is a paid agent run, at most 30 minutes, and counts against the limit of 6 scout runs a day.

## 8. Stop and restart

- `$SD stop` stops PostHog and leaves the Docker services and the gateway on. To free the memory, the person can stop their Docker runtime.
- After a restart of the Mac: `$SD doctor`, then `$SD start`.
- After a change in `.env` or `.env.local`: `$SD stop`, then `$SD start`.
- After a change in `nodejs` or `services/mcp`: the same. These processes do not reload on this branch.

## When something fails

Read [references/troubleshooting.md](references/troubleshooting.md), and find the symptom before you try a fix. The logs are in `.posthog/.generated/logs/`, one file per process.
For the inside of the pipeline, use the `debugging-signals-pipeline` skill. For an agent run, use `debugging-local-task-agent-runs`.
