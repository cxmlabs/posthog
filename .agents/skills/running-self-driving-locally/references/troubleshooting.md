# Troubleshooting

`$SD` is `.agents/skills/running-self-driving-locally/scripts/sd`. Each line is a failure that happened on a real Mac.

## Installation

| Symptom                                                            | Cause                                                            | Action                                                                                                                                      |
| ------------------------------------------------------------------ | ---------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| Python packages fail, with `.gitconfig … Operation not permitted`  | The Flox sandbox cannot read a file that `~/.gitconfig` includes | Use `$SD prepare`, which ignores the personal git configuration. In your own terminal: `GIT_CONFIG_GLOBAL=/dev/null flox activate`          |
| `cpu-features` fails to build on the first activation              | Unknown. The second try works                                    | `$SD prepare` tries twice. Run it again if needed                                                                                           |
| Flox does not activate any more, or hangs                          | File watchers used all the FSEvents streams of macOS             | `$SD stop`, close the other watchers, then `$SD start`. Set `POSTHOG_WATCH=0` in your own terminals. A restart of the Mac always frees them |
| `sd doctor` asks to fix a port                                     | Another development stack, or another PostHog checkout, runs     | See "Another PostHog or another stack" in step 2 of the skill                                                                               |
| `sd gateway` says that a container comes from the old manual setup | The gateway was started by hand from an earlier README           | Run the command that the message gives, after you warn the users of the PostHog that runs. The spend stays in the `ph-litellm-redis` volume |

## Start

| Symptom                                                 | Cause                                                        | Action                                                           |
| ------------------------------------------------------- | ------------------------------------------------------------ | ---------------------------------------------------------------- |
| The first start stops after 300 seconds                 | The Docker images were not downloaded before                 | `$SD prepare`, then `$SD start`                                  |
| A container stops with `Exited (137)`                   | Docker has too little memory                                 | The person gives 12 to 16 GB to the Docker runtime               |
| Each connection to `db` or `kafka` takes 5 seconds      | `/etc/hosts` has no IPv6 line                                | The person adds the line that `$SD doctor` gives                 |
| Node services are stopped after the first start         | The migrations were not finished                             | `$SD stop`, then `$SD start`. `sd start` does it once on its own |
| `hogli wait` ends with a time limit, and the app works  | `embedding-worker` or `recording-rasterizer` is not ready    | Ignore it. `sd start` uses `/_health`                            |
| `manage.py` does not find a ClickHouse table            | Flox loads only `.env`, so the command uses another database | Use `$SD manage <command>`                                       |
| `recording-rasterizer` or `personhog-leader` is stopped | Native modules are missing. Known on this branch             | None. Some replay features do not work                           |

## Self-driving

| Symptom                                                             | Cause                                                                                | Action                                                                                           |
| ------------------------------------------------------------------- | ------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------ |
| "Implement" fails with `AI gateway isn't configured for posthog_ai` | The product is not in `SANDBOX_AI_GATEWAY_PRODUCTS`                                  | `$SD env`, `$SD stop`, `$SD start`                                                               |
| Signals are sent, and no report appears, with no error              | The signal source has no enabled row, or the AI consent is off                       | `$SD configure`, and check that each source shows `on`                                           |
| New signals join an old report                                      | The same `--seed` was used                                                           | Send them again with a new `--seed`                                                              |
| An agent is silent, and model calls answer 4xx                      | The spend limit is reached, or the key is wrong                                      | `$SD spend`. The person decides on a new limit: `$SD gateway <limit>`                            |
| The embeddings call `api.openai.com`                                | `.env.local` does not define `AI_GATEWAY_URL`, and the Rust services have no default | `$SD env`, `$SD stop`, `$SD start`                                                               |
| A report stays in `in_progress` after a stop                        | Only the sandbox container was stopped                                               | `$SD cancel`, which closes the run in PostHog too                                                |
| A report stops at `pending_input`                                   | No repository is connected, or the agent needs an answer                             | Open the report, read the question. For code, do step 5 of the skill                             |
| The pull request has a ticket number that nobody knows              | The agent invented it                                                                | Correct the branch, the title and the description, and check that no real ticket is linked to it |
| `connect-github` says that GitHub refused the credentials           | A wrong value, or PostHog was not restarted                                          | `$SD github-app …` again with the values of the admin                                            |
