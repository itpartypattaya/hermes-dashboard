# Hermes Agent Dashboard

**English** · [Русский](README.ru.md) · [简体中文](README.zh-CN.md)

[![Hermes Agent: Dashboard](https://img.shields.io/badge/Hermes%20Agent-Dashboard-purple)](https://github.com/NousResearch/hermes-agent)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue)](LICENSE)
[![Tests](https://github.com/itpartypattaya/hermes-agent-dashboard/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/itpartypattaya/hermes-agent-dashboard/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/itpartypattaya/hermes-agent-dashboard)](https://github.com/itpartypattaya/hermes-agent-dashboard/releases/latest)

A **static system dashboard** for a [Hermes Agent](https://github.com/NousResearch/hermes-agent)
installation: live host status, security watchdogs, model routing, API usage with
**honest cost**, memory health, cron economics and a capability map — rendered as
self-contained HTML pages, inside Hermes or on a web server of your own.

Everything comes from the agent's own telemetry: `state.db`, `memory_store.db`,
`cron/jobs.json`, `config.yaml`, systemd, git. **Nothing is typed in by hand — if a
number cannot be collected automatically, it is not on the page.**

There are two ways to have it:

* **[Inside Hermes](#as-a-plugin-of-hermes)**, as a plugin: the pages open in Hermes Desktop and the Webapp, in the language and the theme
  of Hermes. No web server, cron or password of your own.
* **[On your own web server](#on-your-own-web-server)**: cron builds the pages, any browser opens them, a phone too, and there is a
  settings page.

It speaks nine languages: English, Russian, Simplified and Traditional Chinese, Japanese, German, French, Spanish and Arabic, from right to left.
[How to choose them](#languages).

`MIT` · `Python ≥ 3.9` · stdlib only · nothing to compile, no framework on the page · an open page requests nothing but its web fonts (`views.web_fonts: false` removes those too)

![Overview: what needs attention, then the state of the server and of the agent](docs/screenshots/overview.en.webp)

---

## See it before you install it

```bash
git clone https://github.com/itpartypattaya/hermes-agent-dashboard
cd hermes-agent-dashboard
python tools/make_demo.py /tmp/demo      # invents an agent: five months of fake telemetry
xdg-open /tmp/demo/index.html            # or: open /tmp/demo/index.html
```

`make_demo.py` builds a throwaway `HERMES_HOME` (sessions, chats, cron jobs, memory
files, a billing export) and runs the normal build against it, so the demo goes through
exactly the same code as production. Nothing in it is real, except the host tiles: disk,
RAM and load are those of the machine you build it on (off Linux most of them show `—`).

## Screenshots

All pictures show the demo agent; the names, chats and sums are invented.

| Cost: what to change, the primary model | Memory map: what is connected with what |
|---|---|
| [![Cost view, dark theme](docs/screenshots/cost.en.webp)](docs/screenshots/cost.en.webp) | [![Memory map, connections](docs/screenshots/memory-map.en.webp)](docs/screenshots/memory-map.en.webp) |
| **Automation: the day of every cron job** | **Capability map: what the agent can do** |
| [![Automation view](docs/screenshots/automation.en.webp)](docs/screenshots/automation.en.webp) | [![Capability map, dark theme](docs/screenshots/capability-map.en.webp)](docs/screenshots/capability-map.en.webp) |

**The same pages inside Hermes**, in its look:

| Overview | Cost |
|---|---|
| [![Overview inside Hermes](plugin/screenshots/overview.webp)](plugin/screenshots/overview.webp) | [![Cost inside Hermes, dark theme](plugin/screenshots/cost.webp)](plugin/screenshots/cost.webp) |

More of them, one for every tab: [plugin/README.md](plugin/README.md).

<details>
<summary>On a phone</summary>

<img src="docs/screenshots/phone.en.webp" width="320" alt="Overview on a phone, dark theme">

</details>

## How it works

This is the installation on a web server. Inside Hermes the same build runs when you open the page, and Hermes shows it: without cron,
a web server and the settings page.

```mermaid
flowchart LR
    settings["<b>Settings page</b><br>127.0.0.1:8648"]
    conf["<b>Your settings</b><br>dashboard.json<br>budgets.env"]
    agent[("<b>Agent home</b><br>state.db, memory_store.db<br>cron/, config.yaml, logs")]
    host["<b>Host</b><br>systemd, /proc<br>crontab, git"]
    bill["<b>Provider</b><br>Cost API or CSV<br>subscription quota"]
    cron(["cron"])
    build["<b>build</b><br>collect<br>count<br>draw"]
    pages["<b>Static HTML</b><br>per language"]
    you(["You"])

    settings -- "saves" --> conf --> build
    agent -- "read-only" --> build
    host --> build
    bill --> build
    cron -- "every 30 min" --> build
    build --> pages -- "TLS + password" --> you
```

1. **Cron starts the build.** It is a short program, not a service: it usually takes seconds and exits.
2. **The build reads what is already there.** The agent's databases are opened read-only; the agent is not asked
   anything and does not know about the dashboard. Collectors fetch the bill and the quota, if you set them up, and
   keep the last answer in `cache/`.
3. **Every card is counted on its own.** If one fails, the page comes out without it, and the log says why.
4. **The result is plain HTML files.** Each is replaced whole, so nobody sees half a page. Any web server can give
   them out; the password is its job.
5. **The settings page is the only part that keeps running**, and it is optional: everything it does can be done by
   editing the files on the server.

The dashboard writes only its own files: the pages, `cache/`, the histories (week over week, quota, usage)
and its settings.

## What you get

| View | Content |
|---|---|
| **Overview** | **Needs attention** first: at most five rows, what happened, how long ago and where to look, what was checked and is fine, and what could not be checked, with the age of the page; then gateway / uptime / load / disk / RAM, sessions and fallback KPIs with week-over-week deltas, the routing chain with the *live* active step, a curated event feed, security tiles (scanner fail-open, watchdog status, rules-file date, evals count) |
| **Cost** | **What to change** first: at most three conclusions by plain rules, each with its numbers and what to do, down to the name of the setting; then, for **7 days, 30 days or all time**, whichever you choose, the primary-model card (weekly budget bar, cache hit rate, reasoning share, session sources), live subscription quota with a **forecast** (will it last until the reset at this pace), **keys and balances**, one card per **paid** provider with money in three layers of certainty, free tiers, OAuth connectors, auxiliary providers; **spend by model**, which adds up to the cards; **background tasks** (titles, pictures, compression…): what each costs and which setting changes its model — then analytics: economics, routing health, tokens by day, for long periods by week (without the cache, with a scale), activity, top tools, requests by chat. With a time of their own: **answers** that failed, hit the limit or cost the most (30 days); **tools that keep failing**, day by day (14 days); **the year by day**: how many requests the model answered on each day; **what every request carries** before your first word: the agent's character, project rules, notes, skills, tool descriptions; **skills nobody uses** (60 days) |
| **Memory** | durable facts (how many are stored and how many the agent can still recall) and their growth, memory and skill edits **waiting for your approval** (number and age, never the text), bounded files against their limits, memory-tool calls, transcript count; **Holographic at work**: what was learnt, changed and forgotten in 7 and 30 days, how often the memory is used; **Dreaming at work**: how the last nights went, what waits for your answer; **does the agent see its rules**: whether SOUL.md, AGENTS.md / CLAUDE.md and the notes reached the model whole, were cut or hidden; the pipeline diagram of the memory this agent really has |
| **Memory map** | *off by default* (`views.memory_map`); inside Hermes it [appears by itself](#inside-hermes); see [Memory map](#memory-map) for its risks: what the agent actually remembers, from the holographic plugin's read-only export — the facts themselves as plain sentences by month, with when the last new one came and what search no longer finds; a graph of what is connected with what; a card per name and per fact (source, trust in words, versions); what is needed from you, with both sides quoted and what to answer; the last week, forgotten and closed (a forgotten fact is only its number and date) |
| **Automation** | day timeline of every cron job (agent cron + system crontab), no-op economy, jobs grouped by billing tier, per-job token telemetry, **run history**: every job by day, failed, skipped and undelivered runs |
| **Config** | live config map: engine defaults ↔ effective `config.yaml` ↔ a git truth ref, with a **drift** column and hand-written descriptions. Inside Hermes: what `config.yaml` sets, by subject and with a search, without keys, ids and texts |
| **Capability map** | separate page: what the agent can do, judged by the rules of Hermes itself. MCP connectors, channels, plugins, models, voice, memory, web access and skills are each marked: **works** (used in the last 30 days), **on**, **off** (and by which setting), **incomplete** (and what is missing), **not installed**, or **cannot tell** where a key decides, because files with keys are not opened |
| **Settings** | its own page in the same design system: every setting as a field, the budget file key by key, billing-CSV upload, rebuild now, build log |

Dark/light theme with a toggle, print-friendly (`@media print` unfolds every view),
mobile tabs, Google Fonts (Unbounded / Onest / JetBrains Mono). The browser-tab icon
defaults to the Hermes Agent mark bundled in `assets/favicon.ico` (MIT, © Nous Research —
see `assets/NOTICE`); point `agent.favicon` at your own file, or set it to `""` for none.
It is inlined as a `data:` URI so the static pages and the settings server — served from
different paths — show the same icon without an extra request.

## Honesty rules baked in

These are the opinions of this dashboard — they are what its numbers mean.

* **A session is a session where the model was called.** Group chats create a session
  per observed thread with zero model calls; those are reported separately as
  "no answer", never as activity. (On a real install that was a quarter of the count.)
* **Paid vs free is decided by `billing_provider` *and* a positive model match.** One
  provider id can serve both a paid slot and a free key, and older cron fallbacks kept
  the primary model name under a foreign provider — a negative rule ("anything but the
  free model") invents money that was never spent.
* **A forced fallback is an answer of a reserve model in a messenger or a scheduled job**, where nobody chose that model. A run from the
  CLI, the desktop or the API, and a job with a model of its own, is deliberate work, not an incident. `providers.fallback_sources` names
  the sources by hand; with the reserves listed by hand in `dashboard.json` only the paid ones count.
* **Money is labelled by the layer it came from:** real $ from a billing export or a
  Cost API *only while its data still covers the window*, otherwise the core estimate
  (`estimated_cost_usd`), otherwise tariff × tokens. The age is counted when the page is
  built, not taken from the cache, so a collector that stopped cannot keep old money fresh.
* **Money follows the model that answered, not the one the chat started with.** Tokens,
  cost and fallbacks come from `session_model_usage`, where Hermes books every call by its
  provider; `sessions` alone hides a switch in the middle of a chat. Helper calls (titles,
  pictures) are money too, but not a fallback. Hermes keeps one running total per chat and
  model, without days: a fallback counts when it last happened, while tokens and money count
  on the day the chat first used that model.
* **"Could not check" is not "all is well".** A missing or broken file is named in the block, and the block
  does not turn green.
* **A result nobody received is a problem; a run somebody stopped is not.** `delivery_failed`, a stale
  `delivery_queued` and an unsent reminder count; `cancelled` and a send still in progress do not.
* **Run history covers what Hermes kept:** the last 1000 finished runs of all jobs, so the page prints
  the real start of the period instead of "7 days".
* **"ok" has to be recent.** A cron job or watchdog that is behind its own schedule is shown
  as overdue, and a quota snapshot older than three hours is called an old snapshot.
* **Log-derived metrics print the real window of the log**, not a round "30 days".
* **A period says since when there is data.** An agent of twelve days has "30 days since 14.12", not a quiet month. All time
  always carries its date, and a subscription is in it only when the day it began is set.
* **No detector, no metric.** Something nobody measures is absent, not an eternal zero.
* **No manual readings.** Balances typed in by hand rot on the page without anyone
  noticing, so the engine gives them nowhere to live.

## Install

### As a plugin of Hermes

Needs Hermes 1.1.0 or newer. In a terminal, on the machine of the agent:

```bash
repo=https://github.com/itpartypattaya/hermes-agent-dashboard
hermes plugins install $repo --ref "$(git ls-remote $repo catalog | cut -f1)" --enable
```

In PowerShell:

```powershell
$repo = "https://github.com/itpartypattaya/hermes-agent-dashboard"
hermes plugins install $repo --ref (git ls-remote $repo catalog).Split("`t")[0] --enable
```

The plugin is not in the plugin catalog of Hermes yet. It is on the branch `catalog`, and Hermes installs a commit, not a branch: the
command asks for the newest one.

Then restart Hermes Desktop, or press **Rescan** in the menu of **Hermes Market → Plugins** (classic interface: **Capabilities →
Plugins**), turn **Dashboard** on there and open it in the sidebar. The first build takes up to a minute.

* **The agent runs on another machine than Hermes Desktop:** run the command on both, also when you update. The computer with Hermes
  Desktop draws the page, the numbers come from the agent.
* **To update**, run the command again with `--force`. Where the app talks to an agent on another machine, restart the service it talks to
  (`hermes dashboard`): it keeps the code of the plugin it was started with. **To go back**, do the same with an earlier commit of that branch.
* **To remove it**: `hermes plugins remove hermes-agent-dashboard`. The pages and the history are in
  `plugin-data/hermes-agent-dashboard/` in the home of the agent: delete that folder too if they should go.

What the plugin reads, runs and writes, and its settings: [plugin/README.md](plugin/README.md). The rest of this page is about an
installation on a web server; the numbers and their rules are the same in both.

### On your own web server

```bash
git clone https://github.com/itpartypattaya/hermes-agent-dashboard ~/.hermes/hermes-agent-dashboard
mkdir -p ~/.hermes/dashboard ~/.hermes/logs
sudo install -d -o "$USER" /var/www/agent-dashboard
cat > ~/.hermes/dashboard/dashboard.json <<'EOF'
{
  "agent": {"name": "My agent"},
  "paths": {
    "out_dir": "/var/www/agent-dashboard",
    "venv_python": "~/.hermes/hermes-agent/venv/bin/python",
    "settings_url": ""
  }
}
EOF
~/.hermes/hermes-agent-dashboard/bin/hermes-agent-dashboard build --config ~/.hermes/dashboard/dashboard.json
```

These settings are enough: the main model, the reserves, the prices and the time zone come from Hermes. `dashboard.example.json` shows
everything that can be set. Take from it only what is about you: its providers, jobs, files and chats are those of an example, and
a provider named there wins over the one of `config.yaml`.

Then wire it up:

1. **Cron.** Add the line of `examples/crontab` with `crontab -e`: the pages are rebuilt every 30 minutes.
2. **Web server and password.** Make the password file (`sudo htpasswd -cB /etc/nginx/.htpasswd-dashboard NAME`), put the blocks of
   `examples/nginx.conf` into the `server` block of your site with TLS, then `sudo nginx -t && sudo systemctl reload nginx`. Without the
   password the page must answer `401`.
3. **Settings page**, if you want it. Copy `examples/systemd/hermes-agent-dashboard-settings.service` to `~/.config/systemd/user/`, run
   `systemctl --user enable --now hermes-agent-dashboard-settings` and `loginctl enable-linger`, so that it goes on after you log out, and set
   `paths.settings_url` to `settings/`: the link appears in the menu.

`budgets.example.env` is for reference numbers of your own and for alerts; copy it to `~/.hermes/dashboard/budgets.env` when you need it.

* **To update**: `git -C ~/.hermes/hermes-agent-dashboard pull`, build once, and restart the settings page if it runs
  (`systemctl --user restart hermes-agent-dashboard-settings`).
* **To go back**: `git -C ~/.hermes/hermes-agent-dashboard checkout v0.16.0` (any [release](https://github.com/itpartypattaya/hermes-agent-dashboard/releases)),
  then the same; before the next update `checkout main`. The settings page keeps the last `dashboard.json` and `budgets.env` beside them as `.bak`.
* **To remove it**: take out the cron line, the service and the nginx blocks, and delete `~/.hermes/hermes-agent-dashboard`,
  `~/.hermes/dashboard`, the folder of the pages and, in `~/.hermes/cache/`, `dashboard-*`, `config-map.*`, `provider-status.json` and
  `anthropic_cost.json`.

**Requirements.** A Linux host (host tiles read systemd, `/proc` and `crontab -l`; on
anything else the pages still build and those tiles show `—`) and a stdlib-only
Python ≥ 3.9 (CI runs the tests on 3.9, 3.11 and 3.13). Nothing to `pip install`.

**Optional features and what each one needs** — everything below fails open: if the
prerequisite is missing, the section is skipped or reads its previous cache, the rest of
the page builds, and stderr says why.

| Feature | Needs |
|---|---|
| **Config** view (engine defaults ↔ effective ↔ truth ref) | `paths.venv_python` = the agent's venv (imports the core's `DEFAULT_CONFIG` and PyYAML or ruamel.yaml), the agent checkout at `$HERMES_HOME/hermes-agent`, and `git` for `config_map.truth_ref` (drift against `origin/main` needs a remote). `paths.node` is optional and only runs a self-check of the view's inline script. |
| **Capability map** page | `paths.venv_python`, or PyYAML or ruamel.yaml in the Python that builds the pages: without either, the map says so and only shows what was used in the last 30 days. |
| **Subscription quota** and **Keys and balances** cards | the `hermes` command, version 0.21.4 or newer: the build runs `hermes auth list` and `hermes usage --provider X --json` for the main model and its reserves. It is found next to `paths.venv_python`, in `$HERMES_HOME/hermes-agent/venv`, in `~/.local/bin` or on `PATH`; name another one in `paths.hermes_cli`, or write `off` there to ask nothing. A copy of the quota for your own scripts goes to `providers.primary.quota_cache`. |
| **Real $ on a paid-provider card** | an Anthropic admin key in `HERMES_DASHBOARD_ANTHROPIC_ADMIN_KEY` / `ANTHROPIC_ADMIN_KEY` in the **environment of the build** (Hermes' `.env` is not read), **or** a Cost Report CSV in `cache/` (upload it from the settings page). Other providers stay on the estimate. |
| **Memory map** tab | the holographic memory plugin with its `memory_map.py` exporter at `memory_map.plugin_dir`, and `views.memory_map: true`. The exporter runs in its own process with a timeout; the plugin decides what may be shown, the tab only draws it. A failed export leaves the tab saying so, never numbers. Inside Hermes there is nothing to set: Holographic 0.61.0 or later is enough ([Inside Hermes](#inside-hermes)). |
| **Config descriptions** (the prose column of the Config view) | a hand-written JSON per language at `paths.config_descriptions.<lang>` — format in `examples/config-descriptions.en.json`. |
| **Week-over-week deltas** | nothing, but they need history: the build appends one row per day to `paths.history_csv`, so deltas appear after the first week. |
| **All time** on the Cost tab | nothing: every build copies the counters of the conversations (model, tokens, money, chat, names of tools, times of the answers; never a word of the text) from `state.db` into `cache/dashboard-usage.db`. What Hermes deletes later, by `sessions.auto_prune` or by hand, stays in the totals; what it had deleted before the first build is gone. The file holds the names of chats and is readable by its owner only. To forget a deleted chat here too, delete the file: the next build starts it anew from what Hermes still has. |
| **Former reserves** | nothing: every build notes which models `fallback_providers` names, in the same file, and takes the days before the first note from the five copies of `config.yaml` Hermes keeps in `backups/config/`. A reserve replaced earlier than that is under "Other models", and the card says so. |
| **Subscription over all time** | the day of the first payment: `providers.primary.subscription_since`, on the settings page "Subscribed since". |
| **Quota forecast** | the subscription quota card, and history: every new reading goes to `cache/dashboard-quota-history.csv`. The forecast stays silent until the readings of the current window cover enough time (from an hour for a short window to a day for a weekly one). |

## Where the numbers come from

| On the page | Source |
|---|---|
| tokens, cost, fallbacks by provider | `state.db` → `session_model_usage` (`sessions` for conversations it has no rows for) |
| sessions, chats | `state.db` → `sessions` |
| tool calls, memory-tool usage, OAuth connectors | `state.db` → `messages.tool_name` |
| facts, and how Holographic works | the plugin's store (`memory_store.db`, or its `db_path`): counts and dates only |
| nightly memory review (Dreaming) | `cache/dream*.json`, `memories/DREAMS.md` (dates), `cron/executions.db` |
| what every request carries, whether the rules arrived | `state.db` → `system_prompts`, compared with the instruction files; only sizes and file names leave it |
| memory map (when on) | the holographic plugin's `memory_map.py --json` over one store (+ the nightly review's files about that store); inside Hermes the same document from the command `hermes holographic map --json` |
| bounded memory fill | `memories/*.md` against the limits in `config.yaml` |
| skipped, undelivered and failed runs | `cron/executions.db` → `executions`, `cron_incidents` |
| approval queue | `pending/memory`, `pending/skills`: file count and `created_at` only |
| repeating tool failures | `state.db` → `messages.content`, by Hermes' own failure rule; only the tool, the kind and the count leave it |
| what background tasks cost | `state.db` → `session_model_usage.task`, priced like the cards; whether a model is set for the task, from `config.yaml` |
| failed and most expensive answers | `state.db` → `state_meta` (`gateway.admission.result.v1.*`): how the answer ended, tokens and money. The text of the answer in the same record is not read |
| skills nobody uses | `skills/.usage.json` and the front matter of `skills/**/SKILL.md` |
| quota and its forecast, balances | `hermes usage --json`, kept in `cache/provider-status.json`, and a CSV of the quota readings the dashboard keeps |
| whether a key works, and until when it rests | `hermes auth list`: states and times only, the names of the keys are dropped |
| facts the agent can recall | the memory map's export (when the tab is on) |
| cron timeline, job status, watchdogs, no-op economy | `cron/jobs.json` + `crontab -l` |
| capability map: models, vision/STT/TTS, MCP servers, plugins, channels, web, skills | `config.yaml`, `plugins/`, `skills/`; what was used in the last 30 days: the calls and messages in `state.db` and `skills/.usage.json`. `.env` and `auth.json` are never opened |
| gateway state, uptime, load, disk, RAM | systemd and `/proc` |
| last sync and deploy | the autosync log and `git log` |
| real $ | a billing export CSV or a provider Cost API, cached under `cache/`. The provider gives out thirty days; for all time the dashboard keeps each billed day, and estimates the days without a bill |
| usage of deleted conversations | `cache/dashboard-usage.db`, which the dashboard fills itself |
| week-over-week deltas | a CSV the dashboard appends to itself, one row per day |

## Configuration — `dashboard.json`

The engine assumes nothing about your agent: no provider, price, chat or limit is
hardcoded. A missing key falls back to a neutral default, so `{}` is a valid config (the
pages render, just unlabelled). See `dashboard.example.json` — or edit everything from
the settings page.

| Group | What it controls |
|---|---|
| `agent` | name, glyph, host caption, footer line, favicon, tagline/description per language, people chips |
| `paths` | `hermes_home`, `out_dir`, `venv_python`, `hermes_cli`, `node`, `budgets_env`, `config_descriptions` per language, `settings_url`, `gateway_unit`, `history_csv` |
| `i18n` | default language and the list to build |
| `timezone` | `name`, for example `Asia/Bangkok`. Absent: the zone of Hermes (`timezone` in `config.yaml`), else that of the machine. `offset_hours` and `label` override it by hand. On Windows Python looks names up in the `tzdata` package (`pip install tzdata`); without it write `offset_hours` |
| `providers` | `primary` (billing type, subscription price and since when, weekly reference budget, market reference tariff, quota cache), `paid[]` (id, label, tariffs, `model_like`/`exclude_models`, `cost_cache`, rank), `free[]`, `prices[]` for what Hermes has no price for (id or host, currency, `per_month`, `in_per_m`, `out_per_m`) and for free keys (`"free": true`, with `model` for one model of the provider); beside them `cny_per_usd`, `fallback_sources`, `cost_fresh_days`. All of it is optional: the main model and the reserve chain are read from `config.yaml`, prices from Hermes' own records, the bill of Anthropic from `cache/`. A list in `paid` or `free` replaces the chain as a whole |
| `chats`, `sources` | chat_id → name, `sessions.source` → caption |
| `usage` | OAuth groups (SQL LIKE), tool-name grouping, the STT log pattern |
| `cron` | nightly-consolidation job id, watchdog tiles, owner prefixes to strip, timeline categories, system crontab lines to plot |
| `security` | rules file, evals file, bullets per language, scanner regex and the logs to search (`log_files`), alert channel label |
| `memory` | bounded file paths, limit fallbacks, backup branch label |
| `connectors` | per-key descriptions and curated extra cards for the capability map |
| `views` | whether to build the config map and the capability map at all, `memory_map` (default off) for the memory map tab; `web_fonts` (default on) toggles the Google Fonts link |
| `memory_map` | `plugin_dir` (the folder with `memory_map.py`), `store`, `python`, `timeout_s`, `dreaming` (read the nightly review's questions about this store) |
| `config_map` | `truth_ref`: the git ref the Config view compares with |

## Settings page

```bash
~/.hermes/hermes-agent-dashboard/bin/hermes-agent-dashboard settings --config ~/.hermes/dashboard/dashboard.json --port 8648
```

Binds to **127.0.0.1** and expects to sit behind the same basic-auth as the pages. It looks like a regular
dashboard view and works like the settings of a phone: a line says what is set and **where it comes from** (from
Hermes, set by you, by default), and opens when you click it.

* **On top** is only what the dashboard cannot find out by itself: a provider Hermes has no price for, a subscription
  without a price, a list of reserve models written by hand that could be read from Hermes.
* **Money; name, language, time; what to show** — eight lines for everyday use. Chats are listed by the name they have
  in the messenger, providers without a price have a row ready, the time zone is that of Hermes until you choose one.
* **For experts**, folded — reserve models by hand, tariffs for comparison, texts of the Overview, watchdogs and
  categories of cron, captions, the security section, a billing export (CSV), `budgets.env`, the whole `dashboard.json`
  and the log of the last update. Paths and patterns nobody changes from a browser are only in the file.
* **One button** saves and rebuilds. A changed field is marked and says what it was; the page tells when the dashboard
  is ready, and when the build has failed.

Only what you changed is written. Everything else in the file stays, also keys the page does not know, and values
equal to the defaults are not written down, so the dashboard goes on finding them out by itself.

`budgets.env` is a plain shell file of `KEY=value` lines: the build loads it into the environment (a variable already
exported wins), so the same numbers reach the dashboard and any alert cron of yours that `source`s the file. They are
**reference points, not limits**. `dashboard.json` is the source for the weekly bar and the subscription price;
`CODEX_WEEKLY_INPUT_BUDGET` / `CODEX_SUB_USD_MO` fill in only while the config number is `0`;
`HERMES_DASHBOARD_QUOTA_ALERT_PCT` is read by the quota collector's `--alert` mode. Saving rewrites only the values, and
only plain numbers are taken from the browser, not into names the shell itself uses (`PATH`, `HOME`…), because the file
is executed by whatever `source`s it.

Safety: every POST needs the CSRF token minted at start-up and a same-host Origin;
**only paths declared in the form schema are written**, so an unknown field name cannot
inject a key; numbers are validated (a typo is rejected, not silently stored as `0`);
`dashboard.json` and `budgets.env` are backed up before they are replaced; "rebuild" spawns
one fixed command; uploads are size-capped and must look like a cost export. **Which
programs the build runs and which files it reads and writes is not up to the browser**:
`paths.hermes_home`, `out_dir`, `venv_python`, `hermes_cli`, `node`, `budgets_env`, `history_csv`,
`config_descriptions`, `memory_map.plugin_dir`, `python`, `store`, `config_map.truth_ref` and
`security.log_files` change only in `dashboard.json` on the server: the page has no
fields for them, and its editor of the whole file refuses to change them. An uploaded export always lands in `cache/`, and the icon has to be
an image inside the agent home or the engine. Whoever has the dashboard password can still
change every other setting, including which tabs are built.

## Environment variables

| Variable | Effect |
|---|---|
| `HERMES_HOME` | the agent home; overrides `paths.hermes_home` |
| `HERMES_DASHBOARD_CONFIG` | path of `dashboard.json` when `--config` is not given (then `$HERMES_HOME/dashboard/dashboard.json`) |
| `HERMES_DASHBOARD_PYTHON` | interpreter used by `bin/hermes-agent-dashboard` (default `python3`) |
| `HERMES_DASHBOARD_TRUTH_REF` | overrides `config_map.truth_ref` for one build |
| `HERMES_DASHBOARD_ANTHROPIC_ADMIN_KEY` / `ANTHROPIC_ADMIN_KEY` | Cost API access for real $ |
| `HERMES_DASHBOARD_ANTHROPIC_COST_CSV` | explicit path of a Cost Report CSV instead of the newest one in `cache/` |
| `HERMES_DASHBOARD_HERMES_CLI` | the `hermes` command to ask; overrides `paths.hermes_cli` |
| `HERMES_DASHBOARD_QUOTA_ALERT_PCT` | threshold for the quota collector's `--alert` mode (also settable in `budgets.env`) |
| `HERMES_DASHBOARD_PROVIDER`, `HERMES_DASHBOARD_QUOTA_CACHE`, `HERMES_DASHBOARD_TZ_OFFSET_H` | for the quota collector started by hand: the provider to ask, where to keep the answer, the zone of the reset time |
| `MODEL_MAIN` | name of the primary model when `config.yaml` does not declare `model.default` |
| `HERMES_DASHBOARD_SCAN_EXTRA` | your own strings for the hygiene test |

## Languages

Inside Hermes there is nothing to choose: the page follows Hermes in all nine of its languages. On your own web server the pages come in English, Russian and Simplified Chinese; the switch in the sidebar remembers the choice. A
`dashboard.json` that lists its languages gets those and no others: to have Chinese as well, add its code to the list
(`"i18n": {"default": "en", "languages": ["en", "ru", "zh"]}`) and rebuild. Your own texts (tagline, description,
captions) take a `"zh"` beside `"en"`; without one the page shows the English text, or the engine's own Chinese one
where it ships it (tagline, description, legend of the timeline).

Six more languages of Hermes are there for whoever asks: German (`de`), French (`fr`), Spanish (`es`), Japanese (`ja`),
Traditional Chinese (`zh-hant`; `zh-TW` and `zh-HK` mean the same) and Arabic (`ar`, right to left). They are off by default: add the code to the list. Their
texts were translated and proofread by language models, not by native speakers; corrections are welcome.

English strings are the keys; `hermes_dashboard/locales/<code>.json` maps them and a missing
entry falls back to English. Each language is a separate static file (`index.html`,
`index.ru.html`, `index.zh.html`, and the same for the capability map). To add a language: drop `locales/<code>.json` next to `ru.json`,
list the code in `i18n.languages`, and fill in whatever
`python tools/extract_strings.py <code>` prints as missing or broken (`all` instead of a code: every language in short) — the test
suite fails while a locale is incomplete. What a language does differently from English (dates, numbers, plural forms, marks,
direction) is in the tables of `hermes_dashboard/i18n.py`.

This README is translated too: [Русский](README.ru.md), [简体中文](README.zh-CN.md). English is the source; when they
disagree, trust the English one. The pictures are redrawn from the
demo by `python tools/make_screenshots.py` (needs `playwright`, `pillow`, `pyyaml` and Chrome; nothing else in the repo does).

## Deployment notes

* Regenerate from cron (`examples/crontab`). A build takes seconds and writes atomically,
  so a reader never catches half a page.
* The pages are private by design: `noindex`, no page runtime, no secrets — only aggregates,
  **except the memory map tab** when it is on: it shows the texts of the agent's facts about
  people. Put the pages behind basic-auth over TLS (`examples/nginx.conf`) — with the memory
  map on, that is a requirement, not a nicety.
* **One external request remains by default:** the typefaces come from `fonts.googleapis.com`,
  so every view tells Google an IP and a timestamp. For a dashboard nobody should know you are
  reading, set `views.web_fonts: false` — the layout falls back to the system stack and the page
  then reaches nothing but your own server.
* Keep the generated HTML out of git; keep `dashboard.json`, `budgets.env` and your
  config-description files in it.
* stderr matters: a section that raises is caught, logged as `[section] <name> failed: …`
  and left out of the page — the rest still builds, because a dashboard missing one card
  beats no dashboard at all. Collectors behave the same way (`[collector] …`) and keep the
  previous cache. None of this changes the exit code, so send the cron output somewhere you
  occasionally read.
* Two builds at once (cron firing while you press "rebuild") are serialised by a lock file
  in the output directory; the loser logs and exits. Writes are atomic per file regardless.

## Tests

```bash
bin/hermes-agent-dashboard check
```

Runs against a synthetic `HERMES_HOME`: config validation, SQL classification (including
that a `{}` config never guesses traffic is paid), i18n coverage, a full build on an
empty home and on a fake `state.db` (div balance, no non-English text on the English
page), the "Needs attention" block when its sources cannot be read, cron statuses, text
contrast and size, the settings-form round-trip (unknown fields ignored, empty rows dropped, comments
preserved in the budget file, the page rendering inside the design system), and a hygiene
scan for classes of leaked identifiers. To check your own installation's strings too:

```bash
HERMES_DASHBOARD_SCAN_EXTRA="my-host,my-repo,@myhandle" bin/hermes-agent-dashboard check
```

CI also runs `contract/` against the latest Hermes release, because the synthetic home cannot notice when
Hermes changes its own formats: the core writes a real home (`hermes config set`, cron jobs created and run
by `hermes cron`, a one-shot turn against a stub model on 127.0.0.1, so no network and no key) and the
dashboard must show the numbers in it — sessions, tokens, cron cards, per-job telemetry, the memory tool
call. It needs Hermes core installed in the same Python:

```bash
python -m unittest discover -s contract -v
```

How the code is laid out and what must hold in it: [ARCHITECTURE.md](ARCHITECTURE.md). A hole in security: [SECURITY.md](SECURITY.md), in private please.

## Memory map

In a separate installation the **Memory map** tab is off
unless `views.memory_map` is `true`; inside Hermes it [appears by itself](#inside-hermes).
Read the risks below first.

### What it shows

* **Memory** — every fact the agent can still find, as a sentence, newest month first: which names it is about, who
  said it, how often it came up. A bar per month of the last year, the date of the last new fact next to the time the
  page was built (a quiet memory is not a stale page), and apart from the rest the facts below the search floor:
  still stored, but the agent will not recall them by itself.
* **Connections** — names as circles, facts as dots tied to the names they are about; an amber line joins two facts
  that disagree or repeat each other. Press a name or a dot and the list beside the picture shows the texts. It is
  drawn in the browser by `assets/memory-map.js`, no library and no request; without scripts the list remains. At most
  52 names, 8 groups of facts without a name and 400 facts are drawn, and the page says when it is a part.
* **Needed from you** — contradictions, duplicates and the nightly review's questions with the texts of both sides
  and what to write in the chat; below, not urgent, the records the agent is less sure of.
* **What changed** — the last 7 days, then what was forgotten, closed, merged or hidden.
* **About the map** — what is inside, its boundaries.

### Turning it on

This is for a separate installation, which builds the pages by cron. For the plugin see [Inside Hermes](#inside-hermes).

1. Install the holographic memory plugin 0.24.0 or later (it has `memory_map.py`) in the agent:
   `hermes plugins install holographic`. The dashboard does not copy or import it; it runs the plugin's exporter.
2. In `dashboard.json` set the view and say where the plugin and the store are (paths relative to the agent home):

   ```json
   "views": { "memory_map": true },
   "memory_map": {
     "plugin_dir": "plugins/holographic",
     "store": "memory_store.db",
     "python": "",
     "timeout_s": 60,
     "dreaming": true
   }
   ```

   `store` is one file: the profile's `memory_store.db`, or one scope's `.db` for a map of one user or chat (scopes
   are never mixed). `python` empty uses `paths.venv_python`. `dreaming` adds what the nightly review
   ([hermes-dreaming](https://github.com/itpartypattaya/hermes-dreaming)) asks about this store.
3. Build once by hand (`bin/hermes-agent-dashboard build --config <your dashboard.json>`) and open the **Memory map** tab.
   "Memory map unavailable" names the reason (no plugin, no store, a timeout, an exit code: 2 is an exporter without `--config`); the
   build log has `[section] memory-map failed: …`.
4. Check the page is behind the password: a request without credentials must get `401`
   (`curl -s -o /dev/null -w "%{http_code}" https://your-host/`). The cron entry of `examples/crontab` rebuilds it with
   the other pages.

To try the tab without an agent, `python tools/make_demo.py /tmp/demo` builds the demo site (an invented family) with it on.

### Inside Hermes

In the [plugin for Hermes](plugin/README.md) the map is a tab of its own next to **Memory**, and there is nothing to
turn on. The build asks for it with a command of the memory plugin, `hermes holographic map --json`, and starts no file
of another plugin.

* **It appears when** the memory of the agent is Holographic (`memory.provider: holographic`) 0.61.0 or later, with one
  store for the whole agent (`scope: profile`, the default) and at least one fact in it. Otherwise there is no such
  tab.
* **To see why it is not there**, run the command yourself: `hermes holographic map --json --max-facts 5`. Exit code 0
  is the map (it holds texts of facts), 2 means there is no map to give and the line on stderr says why; an older
  Holographic has no such command. When the command gave no usable map, `build.log` of the plugin has
  `[section] memory-map: not shown (…)`.
* **It is smaller**: at most 400 facts, fewer when they are long, because the page must fit into the frame of Hermes.
  The page says how many there are in all.
* **With `plugins.isolation: host`** in `config.yaml` (not the default) Hermes gives no commands of a memory plugin, so there is no
  map inside Hermes.
* **To do without it**, put `{"views": {"memory_map": false}}` into
  `plugin-data/hermes-agent-dashboard/dashboard.json` in the home of the agent.

### Before you turn it on

* **It shows personal data.** Unlike the rest of the dashboard (aggregates), the tab
  holds the texts of what the agent remembers — names, family, plans, habits — in the
  generated HTML. Serve it **only behind basic-auth over TLS** (`examples/nginx.conf`);
  never on a public URL, never in a repository, never forwarded. A copy someone saved or
  forwarded is not reached by a later «forget»: deleting it is up to them.
* **Every local account on the server can read it unless you close the folder.** Basic-auth
  guards the web only. Pages are written readable by all (0644), so on a shared host (a
  hosting panel, other sites' PHP) any local user reaches them when every folder from `/`
  to `out_dir` lets others in. With the tab on, the build log says so
  (`[section] memory-map: every local user can read the pages…`). Close the folder to all
  but the web server's group, keeping the group for new files:
  `sudo chgrp www-data <out_dir> && sudo chmod 2750 <out_dir>` (the user that builds keeps
  writing as owner; use your web server's group if it is not `www-data`).
* **The exporter gets no credentials.** It runs with the agent home and the dashboard's
  environment minus anything shaped like a secret, and minus the Anthropic admin key the
  usage collector reads. A failure line in the build log names the error's kind, never its
  message (a message could quote a stored text). On Linux a timeout stops the exporter's
  whole process group, so a wrapper in `memory_map.python` does not leave it running.
* **It is a snapshot from the last build.** The tab is regenerated with the rest of the
  pages by cron (`examples/crontab`: every 30 minutes), so it can be up to that old: a
  fact forgotten a minute ago can still show its text until the next build.
* **A separate installation needs a holographic plugin with `memory_map.py` and its `--config`
  option** — holographic 0.24.0 or later. The dashboard passes `--config
  <home>/config.yaml` whenever that file exists, and an exporter without the option
  exits with an error: the tab then says "Memory map unavailable" and the build log
  gets `[section] memory-map failed`.
* **One store, read-only.** The exporter opens one store read-only and applies every
  privacy rule itself (a forgotten fact is its number and date, a corrected version
  and what the safety screen hides carry no text); the tab only draws what it gets.
  The nightly review's files are read only about that store. Records of those files in
  a shape the exporter does not know are left out and counted on "About the map".
* **Its readings are narrow.** "Person" or "topic" comes from a short closed list of
  words beside a name (most names get neither, and their card says nothing about it); "which fact the agent leans
  on" holds only for a question that fits both facts equally and says nothing with the
  reranker on; contradictions are the plugin's heuristic. There is no usage journal yet.
  The plugin's `docs/memory-map.md` lists all of its limits.
* **The whole map is inside `index.html`.** Every visit to any tab downloads it: about
  50 KB of export for 40 facts, but on a test store of 10,000 facts and 1,000 names the
  page grew to about 26 MB and took 8 s to draw per language. From holographic 0.25.0 the
  export keeps at most 1000 facts and 300 names (questions and the week's facts first, then
  the newest), and the tab says how many it shows; with an older plugin there is no limit.
* **A build waits for the export** (`memory_map.timeout_s`, 60 s by default). On a
  store in rollback-journal mode the agent's writes wait while it reads (under a second
  on a 3,000-fact test store).

## Limitations

* Reads a Hermes Agent installation's SQLite state — it is not a generic LLM-usage tool.
  Column names follow the core's `state.db` schema; a core release that renames them
  shows up as a section reading `unavailable`, not as wrong numbers.
* The real-$ collector exists for one provider (Anthropic Cost API/CSV). Others stay on an estimate, and the page says so.
* Quotas and balances are what `hermes usage` knows: Codex, a Claude subscription, OpenRouter, OpenCode Zen. What is
  left on an API account of Anthropic, OpenAI or Gemini those providers do not tell Hermes, and the page says so.
* The time zone is one offset, that of the moment of the build: days before the clocks changed are counted by it as well.
* On a web server the Config view needs the agent's venv python; without it the tab says that it is unavailable, and
  `views.config_map: false` takes it away.

## Origin

Extracted from the private dashboard of a family Hermes agent; that private repo now
consumes this engine and keeps only its own `dashboard.json`. MIT.
