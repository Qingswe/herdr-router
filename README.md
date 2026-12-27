# TaskRouter

TaskRouter is a **host-independent task routing tool**. Give it a task and a
policy to compare agent, model and reasoning effort profiles. Routing returns
a ranking. Only an explicit dispatch can submit the task.

## Command line

The CLI is `herdr-router`. Run it from `bin/herdr-router` on macOS or Linux
or `bin\herdr-router.cmd` on Windows. These examples leave agents idle.

```bash
herdr-router route "diagnose an intermittent login failure" --json
herdr-router usage --json
herdr-router classify "diagnose an intermittent login failure" --json
herdr-router dispatch "diagnose an intermittent login failure" --dry-run --json
```

`classify` returns probability distributions from the fixed `jev-1.13-free`
judge. `route --json` uses those ratios to return the complete ranking and
the `score.penalty()` breakdown for each profile. Add `--no-systemone` for
an offline preview using keyword rules. `dispatch --dry-run` also previews
the workspace plan.

`usage` reads Magpie quota snapshots separately. Quota never changes the
penalties. Unavailable data stays `unknown`. When every pool is confirmed
exhausted, TaskRouter asks you to choose again.

## Local HTTP API

Run `herdr-router ui --open` to start the local editor on `127.0.0.1:8765`.
The following read-only operations require an allowed host and the editor's
`hr_token` cookie or `X-Router-Token` header. Send JSON for POST requests.

| Method | Path | Result |
| --- | --- | --- |
| POST | `/api/route` | Preview a task against the saved policy or an unsaved draft |
| POST | `/api/map` | Compute the routing map or inspect one point |
| GET | `/api/policy` | Current policy, source and installed agent kinds |
| GET | `/api/adapters` | Adapter capabilities, availability and public settings |
| GET | `/api/sessions?limit=N` | Recent session summaries without task or handoff bodies (1–200) |
| GET | `/api/sessions/<id>` | One session with its decision, task and handoff snapshot |
| GET | `/api/healthz` | Version, policy validity, assessor circuit state and session store readability |
| POST | `/api/assessors/probe` | Offline probe by default. `{"live":true}` requests one live Jev probe |

The editor can save policy changes separately with `PUT /api/policy`.
The web server cannot dispatch tasks. `/api/dispatch` returns 404.

## Python layers

| Package | Responsibility |
| --- | --- |
| `router.core` | Validate policies, apply overrides, compute penalties and evaluate quota eligibility independently |
| `router.assessors` | Obtain Jev distributions, handle timeouts and caching, and provide offline keyword rules |
| `router.adapters` | Read local data, persist sessions and implement delivery to a selected target |
| `router.host` | Expose the CLI and HTTP API and coordinate explicitly requested dispatches |

## Execution adapters

Select one adapter through `dispatch.adapter` or `--adapter`. The five
adapters are peers. TaskRouter never switches tools, chooses a computer,
falls back to another adapter or resends a task on its own.

- `alma_herdr` connects to herdr-core through the `alma herdr` bridge.
  Specify the computer and workspace. Explicit authorization is mandatory.
- `direct_cli` passes native arguments to a local executable. Use it for
  precise model and effort control when the selected CLI supports both.
- `rex` addresses a registered project and host with the original task ID.
- `http_mcp` sends one request to an HTTPS or loopback endpoint.
- `herdr` keeps the original pane workflow as the compatibility default.

The four alternatives to `herdr` require `--authorize` for each real
submission. See [adapter settings](#usage-and-explicit-dispatch-policy-v4).
The [optional legacy TUI integration](#optional-legacy-herdr-tui-integration)
provides plugin actions and shortcuts only for the old Herdr TUI.
**herdr-core (`hc`) and herdr-app do not support those hooks.**

![Routing map: profile dots placed by difficulty and duration, with the background shaded by the profile that wins each area](docs/images/routing-map-en.png)

*The routing map in the web editor. Each dot is a profile; the shading shows
which profile a task at that difficulty and duration would go to.*

## Features

- **Policy-driven routing.** Dimensions, profiles, weights, and aliases live
  in one JSON policy. Adding a dimension needs no code change.
- **Territory map with draggable profiles.** The editor shades the plane by the
  winning profile, computed by the same scoring code the CLI uses. Drag a dot
  and the map updates.
- **Decisions you can inspect.** `route --json` shows the full ranking and each
  profile's penalty breakdown. The editor's trial run does the same against
  unsaved changes, without starting anything.
- **Several agent CLIs.** Claude Code, Codex, Cursor, Kimi, OpenCode, and Droid,
  each with its own model and effort flags. The same model can be switched
  between agents that can run it.
- **Your call wins.** `@opus` or `@<profile-id>` in the task pins a profile,
  `!hard` or `!duration=3` pins a dimension, and `--profile`, `--kind`,
  `--model`, `--effort` do the same from the command line.
- **Careful delivery.** Each dispatch reports whether the task was `not_sent`,
  `unknown`, or `confirmed`, and the router never resends a prompt on its own.
- **Sessions, handoff, and worktrees.** Dispatches are recorded in a local
  SQLite database. A follow-up task can continue a session in a new pane with a
  handoff file, and `--isolation worktree` runs a task on its own Git branch and
  working tree.
- **Small footprint.** Python standard library only, no frontend build. The
  terminal output and the local editor are available in English or Chinese.
  The editor needs a token and cannot dispatch agents.

The bundled policy is derived from [Artificial Analysis](https://artificialanalysis.ai/)
benchmark, price, and time data; the [guide](docs/guide.md#the-default-policy)
explains how.

## Requirements

- Python 3.11 or newer on Windows, macOS or Linux. TaskRouter uses the Python
  standard library and a build-free JavaScript frontend.
- Local routing checks enabled profiles against agent CLIs on `PATH`. Install
  the CLI you plan to use. Its account controls model access.
- Only the `herdr` adapter requires a legacy Herdr pane. You can run the
  router and web editor without a terminal integration.

## Install

```bash
git clone https://github.com/Qingswe/herdr-router.git
cd herdr-router
./bin/herdr-router setup --no-plugin --no-shortcuts
./bin/herdr-router doctor --json
```

On Windows use `.\bin\herdr-router.cmd` in place of `./bin/herdr-router`.
This setup links the CLI into `~/.local/bin` and installs the bundled
`herdr-route` skill for detected agents. Repeat `--agent` to limit the
selection, for example `--agent claude --agent codex`. Existing files and
conflicting skills are preserved. Keep the checkout in place, add
`~/.local/bin` to `PATH` and start a fresh agent session to load the skill.

`doctor` is read-only. Both `doctor` and `setup` look for `herdr-core`,
`hc` and `herdr-app` on `PATH` and check the standard Windows installation
folders for the core and desktop executables. The `host` row reports
installation paths without starting a process or asserting that it is
running. Missing host components produce a warning.

`doctor` retains the `herdr`, `plugin` and shortcut diagnostics for legacy
users. These optional rows do not affect the overall `ok` value or exit
code. Required checks such as policy validation and agent CLI detection
still fail with exit code 1. Running `setup` without the two skip flags
also configures the old TUI and reports conflicts as failures.

Skill locations (each contains `herdr-route/SKILL.md`):

| Agent | User skill directory |
|---|---|
| [Claude Code](https://code.claude.com/docs/en/skills) | `~/.claude/skills` (`CLAUDE_CONFIG_DIR` overrides `.claude`) |
| [Codex](https://learn.chatgpt.com/docs/build-skills) | `~/.agents/skills` |
| [Cursor](https://prod.cursor.com/docs/skills) | `~/.agents/skills` |
| [Kimi](https://github.com/MoonshotAI/kimi-cli/blob/main/docs/en/customization/skills.md) | `~/.kimi/skills` |
| [OpenCode](https://opencode.ai/docs/skills/) | `~/.agents/skills` |
| [Droid](https://docs.factory.com/harness/skills) | `~/.agents/skills` |

Compatible agents share one skill link in `~/.agents/skills`.
The skill includes dispatch, wait, and result inspection; a separate `herdr`
skill is not required. It teaches agents to delegate when you request it.
Human-facing terminal commands and the popup remind you to run setup if a
detected agent's skill is missing or points to another checkout. JSON output
stays unchanged.

## Inspecting a decision

Run `herdr-router route "rename one variable" --no-systemone --json` for an
offline ranking. Terminal output defaults to Chinese. Set
`"terminal_language": "en"` in the policy or `HERDR_ROUTER_LANGUAGE=en`
for a single command.

After dispatch, inspect `prompt_status`. An `unknown` or `confirmed` result
means the task may already have arrived. Check the original target before
taking any further action. See [Dispatch and recovery](docs/guide.md#dispatch-and-recovery).

The web editor keeps the last 10 saved policy versions. Use
`herdr-router ui --stop` to stop a background editor.

## TaskRouter on Windows

Use Python 3.11 or newer from the checkout. These commands inspect the
installation, preview a task offline and list existing sessions.

```powershell
.\bin\herdr-router.cmd doctor --json
.\bin\herdr-router.cmd route "rename a variable" --no-systemone --json
.\bin\herdr-router.cmd dispatch "rename a variable" --no-systemone --dry-run --json
.\bin\herdr-router.cmd session list
```

The previews need a matching agent CLI on PATH. Omit `--no-systemone` to use
the configured assessor. Windows opens the local web editor for `popup`,
`action route` and `action route-selection`. These shortcuts print a private
access URL. They never send the selection or launch an agent. Stop the
editor with `.\bin\herdr-router.cmd ui --stop`.

Windows setup uses links when available. Without symlink privileges it
installs a launcher pointing to this checkout and copies the skill files.
Existing conflicting files are preserved.

| Directory | First override | Legacy override | Windows default |
| --- | --- | --- | --- |
| Configuration | `TASK_ROUTER_CONFIG_DIR` | `HERDR_PLUGIN_CONFIG_DIR` | `%APPDATA%\TaskRouter` |
| State | `TASK_ROUTER_STATE_DIR` | `HERDR_PLUGIN_STATE_DIR` | `%LOCALAPPDATA%\TaskRouter` |

## Usage and explicit dispatch (policy v4)

`usage --json` reads `~/.config/magpie/quotas.json` locally. Supply `--path`
with a file or its directory, and optionally `--account ID` to inspect one
account and its shared pool. For example, a local test file can contain

```json
{
  "accounts": [
    {
      "account_id": "dev",
      "pool_id": "team",
      "windows": [
        {"pool": "hour", "remaining_ratio": 0.75},
        {"pool": "week", "remaining_ratio": 0.2}
      ]
    }
  ]
}
```

The report lists a shared pool once and uses its smallest remaining fraction.
`observed_at` and window `reset_at` accept Unix timestamps or ISO 8601 times
with a timezone. Missing observation times use the file's modification time.
Reads time out after 0.5 seconds and are cached in memory for 15 seconds.
Data older than five minutes or past a reset is stale. The command exits 0
for `eligible` and 1 for `unknown` or `exhausted`. Only confirmed exhaustion
of every pool prompts for a new choice.

Live Magpie snapshots (`{"<provider>/<user>": {"at": ..., "quota": {"provider",
"user", "windows": [{"name", "used", "limit"|"display", "resetsAt", "aside"}]}}}`)
are also supported: `display` like `"42.27 / 500"` or `"$0.00 / $2.00"` and
`used`/`limit` yield a 0..1 remaining ratio per window, with the tightest
window deciding the pool. `aside: true` rows without a ceiling are skipped;
windows with no usable ceiling, future observations and stale data stay
`unknown` rather than being called exhausted. Pools are keyed by
`provider/user`, so several CLI aliases for the same account are counted once.

Set `dispatch.usage` to `{"source":"magpie","account_id":"dev"}` to check
that account before a submission. An optional `path` selects another file.
Both unknown and exhausted eligibility stop the submission. Assessment,
penalty ranking, `route` and `dispatch --dry-run` remain independent of quota.

Choose the transport in `dispatch.adapter` or for one call with
`dispatch --adapter NAME`. Settings live under `dispatch.NAME`. The four
additional transports require `--authorize` on each real submission.
Use `--profile` to pin a particular profile or `--kind` to restrict the agent.
The web editor cannot submit tasks.

| Adapter | Settings and delivery checks |
| --- | --- |
| `herdr` | Default. Retains the existing pane, wait and session behavior. |
| `direct_cli` | Set `argv` to an array such as `["codex", "exec"]`. Native profile arguments follow it. The task goes to UTF-8 stdin. Windows requires a native executable. |
| `alma_herdr` | Supply `computer_id` (`local` for this computer) and `workspace_id`. An optional `project` must match the workspace folder. Both inventory and `where` must agree. `require_explicit_authorization` is always true. Use a profile without an effort setting. |
| `rex` | Set `caller`, `host`, `project` and optionally `session_id`. Supply the original `--task-id` for preview and launch. Use a profile without model or effort overrides. A repeated receipt refers to the original attempt. |
| `http_mcp` | Use an HTTPS or loopback `endpoint`. Set `token_env` to the name of the environment variable holding a bearer token. Adding `tool` selects JSON-RPC `tools/call`. A matching response must explicitly acknowledge delivery with `"ack": true`. |

The four new adapters accept `timeout_s` (default 60). A timeout during
delivery or a missing receipt leaves delivery `unknown`. Inspect the original
target and dispatch ID. The router never resends or changes targets.
`inspect()` and `wait()` return the recorded receipt for these synchronous
adapters. They do not track subsequent task progress.

### Assessor resilience (Jev stays the judge)

The judge is always `jev-1.13-free`. Policy validation rejects changes to
the judge through `backend.model` or `backend.assessor`. The registry in
`router.assessors.registry` controls timeouts, circuit breaking and caching.

| Setting (under `backend`) | Default | Effect |
| --- | --- | --- |
| `timeout_s` | `5.0` | Hard wall-clock limit; a slow reply becomes `timeout` and falls back to offline keyword rules |
| `failure_threshold` | `3` | Consecutive failures before the per-endpoint circuit opens |
| `circuit_cooldown_s` | `30` | Open time before one half-open trial is allowed again |
| `cache_ttl_s` | `60` | In-memory TTL cache of successful Jev responses; `0` disables |

The timeout, circuit breaker and cache never change scores: cached responses
are returned as independent copies, and failures still surface as the
existing `systemone_error` detail with the heuristic fallback. The registry
lists `jev` and the offline `heuristic` fallback and can accept extra
assessors registered in Python for probing; they cannot replace Jev through
policy.

### Policy compatibility

Policy v4 retains the flat v3 fields and names the existing adapter in
`dispatch.adapter` (`herdr`). Loading v3 migrates in memory. Only an explicit
save writes the migrated policy and backs up the original. The original
`router.*` imports still resolve to the same implementations.

## Optional legacy Herdr TUI integration

The original [Herdr](https://herdr.dev) 0.9.x TUI supports plugin actions
and prefix shortcuts. These settings have no effect on herdr-core (`hc`)
or herdr-app. To enable the old TUI integration, run `herdr-router setup`
without the skip flags. It links the plugin, backs up changed configuration
and tries to reload the old Herdr server. Existing bindings take precedence.

https://github.com/user-attachments/assets/a3fac404-4d1f-4d71-b9cc-b34376324952

*16-second demo ([MP4](docs/media/herdr-router-demo.mp4)): Ctrl+B, then d opens
the router. Enter a task, see the recommended agent, model and effort, then
press Enter to start Codex in a new pane. The interface is in English; typing
and waiting are sped up, with the popup's local path hidden.*

`setup` adds these bindings to `~/.config/herdr/config.toml` (or
`HERDR_CONFIG_PATH`), preserving keys already in use. If you skipped shortcuts
or need different keys, add them manually:

```toml
[[keys.command]]
key = "prefix+d"
type = "plugin_action"
command = "herdr-router.route"

[[keys.command]]
key = "prefix+ctrl+d"
type = "plugin_action"
command = "herdr-router.route-selection"

[[keys.command]]
key = "prefix+shift+e"
type = "plugin_action"
command = "herdr-router.open-editor"
```

Run `herdr server reload-config` to apply them. `prefix` means your configured
Herdr prefix key: press it first, then the key below. Linking the plugin alone
does not install these bindings; `setup` does.

| After the prefix | Action |
|---|---|
| `d` | Open the router popup for the focused pane |
| `Ctrl+d` | Open the popup with selected terminal text as the task |
| `Shift+e` | Open the local web editor |

In the popup, enter a task and press Enter to see the recommendation. Press
Enter again to dispatch it: the popup hides itself at once and dispatches in
the background, so you keep working while the pane is created; a failure or an
unconfirmed delivery reopens it with the details. `Esc` (or Ctrl-C) closes the
popup from any prompt. To adjust instead, type `k` (profile), `m` (model),
`e` (effort), or `t` (task), then press Enter. The
[guide](docs/guide.md#herdr-plugin-actions) has more details.

## Remotes and CNB

`origin` is GitHub. `.cnb.yml` runs the Python and frontend suites on CNB
push and pull-request events. The CNB mirror
`https://cnb.cool/qingswe/herdr-router` is not attached yet because it does not
exist (404); once the empty repository is created, add it with:

```bash
git remote add cnb https://cnb.cool/qingswe/herdr-router
git push -u cnb master
```

## More

The [user guide](docs/guide.md) covers the scoring formula, the default policy,
the policy file, sessions and handoff, worktree isolation, the editor tabs, file
locations, and troubleshooting.

Run the tests with:

```bash
python3 -m unittest discover -s tests -t .
node tests/test_frontend.js      # needs Node.js
```
