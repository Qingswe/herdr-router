# herdr-router

herdr-router decides which coding agent, model, and reasoning effort should
handle a task, then starts that agent in a new [Herdr](https://herdr.dev) pane
and sends it the task.

If you run several coding agents, picking one for every task by hand gets
tedious, and the defaults are often wrong in both directions: a strong model at
high effort spends quota on a one-line rename, and a small model fails at a
design problem. herdr-router makes that choice from a policy you can see and
edit, and explains each decision.

https://github.com/user-attachments/assets/a3fac404-4d1f-4d71-b9cc-b34376324952

*16-second demo ([MP4](docs/media/herdr-router-demo.mp4)): Ctrl+B, then d opens
the router. Enter a task, see the recommended agent, model and effort, then
press Enter to start Codex in a new pane. The interface is in English; typing
and waiting are sped up, with the popup's local path hidden.*

![Routing map: profile dots placed by difficulty and duration, with the background shaded by the profile that wins each area](docs/images/routing-map-en.png)

*The routing map in the web editor. Each dot is a profile; the shading shows
which profile a task at that difficulty and duration would go to.*

## How it works

1. **Assess the task.** The task text is scored on a set of dimensions:
   difficulty, duration, scope, and task type by default. This uses the free
   `jev-1.13-free` model on OpenCode Zen (no API key), with English and Chinese
   keyword rules as an offline fallback.
2. **Pick a profile.** A profile is an agent, model, and effort with a position
   on those dimensions, for example Codex with GPT-6.1 Sol at medium effort.
   Each profile gets a penalty for being too weak, being more than the task
   needs, mismatching the task type, and its price and time per task. The
   lowest penalty wins.
3. **Dispatch in Herdr.** The router splits the current pane, starts the chosen
   agent with the right model and effort flags, sends the task, and waits until
   Herdr sees the agent working or blocked.

## Features

- **Routing is data, not code.** Dimensions, profiles, weights, and aliases live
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

- macOS or Linux, with Python 3.11 or newer available as `python3`.
- [Herdr](https://herdr.dev), tested with 0.9.3. Dispatching only works from
  inside a Herdr pane.
- At least one agent CLI used by the enabled profiles, such as Codex, Claude
  Code, or OpenCode, installed and signed in. The router only checks that the
  binary is on `PATH`; model access depends on that CLI's account.

## Install

```bash
git clone https://github.com/Qingswe/herdr-router.git
cd herdr-router
./bin/herdr-router setup
```

`setup` links the CLI into `~/.local/bin`, detects installed agent CLIs,
installs the bundled `herdr-route` skill for them, links the Herdr plugin,
and adds available router shortcuts. It reports each result and preserves
existing skills, CLI links, disabled/different plugin installations, and
conflicting keys. Existing Herdr config is backed up before changes. It tries
to reload the running server; if the server is stopped, start Herdr to apply
the saved config. No agent CLI, account, or model subscription is installed.

The CLI, plugin, and skills run from this checkout, so keep it where it is.
Add `~/.local/bin` to `PATH` in your shell startup file if setup reports it
missing. Start a new agent session after setup to load the skill.

Check the installation at any time (read-only, no server or network needed):

```bash
./bin/herdr-router doctor
herdr-router doctor --json
```

Both commands exit with status 1 when required items are missing, conflicting,
or invalid. PATH and deferred config reload reminders are warnings. To install
or check skills for specific agents, repeat `--agent`:

```bash
./bin/herdr-router setup --agent claude --agent codex
./bin/herdr-router setup --no-shortcuts   # keep shortcuts entirely manual
./bin/herdr-router setup --no-plugin      # skip plugin linking
```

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
stays unchanged. `herdr plugin link` or `herdr plugin install` on its own does
not run this setup; run the checkout's `bin/herdr-router setup` afterward.

## Usage

Check where a task would go. This launches nothing and needs no network:

```bash
herdr-router route "rename one variable" --no-systemone
```

It prints the estimate for each dimension, the chosen profile, and the top
three with their penalties. Terminal output is in Chinese by default. For
English, add `"terminal_language": "en"` to your policy (it also applies to
the popup), or set `HERDR_ROUTER_LANGUAGE=en` for a single command.

From inside a Herdr pane, dispatch it for real:

```bash
herdr-router dispatch "fix the intermittent crash on login"
herdr-router dispatch "@opus review the session schema"    # pin a profile by alias
herdr-router dispatch "..." --dry-run                      # decide and validate only
```

If a dispatch fails, read `prompt_status` before retrying: `unknown` or
`confirmed` means the task may already have arrived, so look at the pane instead
of sending it again. See [Dispatch and recovery](docs/guide.md#dispatch-and-recovery).

Open the web editor:

```bash
herdr-router ui --open     # 127.0.0.1:8765, opens the browser
herdr-router ui --stop     # stop an editor the plugin started in the background
```

Saving writes `~/.config/herdr/plugins/config/herdr-router/policy.json` and
keeps the last 10 versions.

## Herdr shortcuts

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
the configured assessor. A missing integration makes `doctor` exit with
status 1 and a JSON report. Windows opens the local web editor for `popup`,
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

The judge is always `jev-1.13-free`; a `backend.model` or `backend.assessor`
value that tries to replace it fails policy validation. Every judge call goes
through `router.assessors.registry` with three transport protections:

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

### Read-only web API

Every `/api/*` route still requires the token and the host allowlist. There is
no dispatch endpoint; `/api/dispatch` is 404 for every method.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/healthz` | Version, policy validity, assessor circuit state, session store readability |
| GET | `/api/adapters` | Every adapter with capabilities, status (`ready`/`unavailable`/`unconfigured`/`invalid`) and public settings; credential values are never returned |
| GET | `/api/sessions?limit=N` | Recent session summaries without task or handoff bodies (1-200) |
| GET | `/api/sessions/<id>` | One session with its decision, task and handoff snapshot |
| POST | `/api/assessors/probe` | Offline probe of all assessors, or `{"name":"jev"}`; `{"live":true}` runs one tiny Jev request through the same timeout and breaker |

### Code layout

| Package | Responsibility |
| --- | --- |
| `router.core` | Policy validation, inline overrides, quota eligibility, distributions and penalty ranking with an injected availability check |
| `router.assessors` | Fixed Jev judge registry with timeout, circuit breaker and cache; System One requests; offline keyword rules |
| `router.adapters` | Local configuration, sessions, logs, Git worktrees, quota reads and dispatch transports |
| `router.host` | CLI and web entry points, legacy decision serialization and explicit dispatch |

Policy v4 retains the flat v3 fields and names the existing adapter in
`dispatch.adapter` (`herdr`). Loading v3 migrates in memory. Only an explicit
save writes the migrated policy and backs up the original. The original
`router.*` imports still resolve to the same implementations.

### Remotes and CNB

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
