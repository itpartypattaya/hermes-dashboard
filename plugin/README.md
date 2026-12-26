# Dashboard for Hermes

A page inside Hermes Desktop and the Webapp that shows how your agent is doing: what it costs, what is left of the
quota, what it remembers, what failed, and what to change. Read-only: it changes nothing in Hermes.

- **Overview**: what needs attention, the state of the gateway and of the machine, the model chain
- **Cost**: tokens and money by model, keys and balances, background tasks, the size of the prompt, tools that fail
- **Memory**: how full the notes are, what the memory did, the rules the agent is given
- **Automation**: every cron job, when it runs and what it costs
- **Capability map**: connectors, plugins, channels, memory and skills: what works, what is on or off, what is missing or not installed

![The overview of a made-up agent inside Hermes](screenshots/overview.webp)

A number that cannot be read is shown as "—", never as zero, and an estimate is called an estimate.

| Cost: what to change | Memory |
|---|---|
| [![Cost, dark theme](screenshots/cost.webp)](screenshots/cost.webp) | [![Memory](screenshots/memory.webp)](screenshots/memory.webp) |
| **Automation: the day of every cron job** | **Capability map** |
| [![Automation](screenshots/automation.webp)](screenshots/automation.webp) | [![Capability map, dark theme](screenshots/capability-map.webp)](screenshots/capability-map.webp) |

All pictures show a made-up agent.

## Install

In Hermes Desktop: **Hermes Market → Plugins** (classic interface: **Capabilities → Plugins**), find `hermes-agent-dashboard`, install it
with both parts ticked, **Agent plugin** and **Desktop UI**, and turn it on. Then open **Dashboard** in the sidebar. The first
build takes up to a minute. Needs Hermes 1.1.0 or newer.

In a terminal, on the machine of the agent:

```bash
hermes plugins install hermes-agent-dashboard
hermes plugins enable hermes-agent-dashboard
```

Hermes Desktop shows the page only after its own part is there and on:

- **The agent runs on this computer.** Restart Hermes Desktop, or press **Rescan** in the menu of **Hermes Market → Plugins**
  with an agent of this device chosen. Then turn **Dashboard** on there.
- **The agent runs on another machine.** The commands put nothing on this computer: install the plugin from the market
  of the app as well, and leave it installed here. The page is drawn by this computer, the numbers come from the agent.

The sections are tabs under the title. The language (English, Russian, Chinese) and the light or dark theme are those of
Hermes: **Settings → Appearance**. Any other language of Hermes shows the English pages.

With several agents in one Hermes, turn the plugin on for each one you want to look at. The page follows the agent you
switch to, and each agent has its own pages in its own home.

## When the data is collected

When you open the page and the last build is older than 15 minutes, and when you press **Refresh**. There is no schedule,
so comparisons with last week and the quota forecast only have the days on which you opened the page. A build runs as a
process of its own, usually for less than a minute and for ten at most, and goes on if you leave the page.

## What it reads, runs, sends and keeps

**Reads**, in the home of the agent you are looking at: `state.db`, `cron/` (jobs and the ledger of runs), `config.yaml`,
`SOUL.md`, `memories/`, the databases of the memory plugins and what a nightly memory review left in `cache/`, `skills/`,
`plugins/`, `pending/`, `logs/` and `.gitignore`. Outside it: the rule files Hermes itself would load in the working folder
of the agent and above it (`.hermes.md`, `HERMES.md`, `AGENTS.md`, `CLAUDE.md`, `.cursorrules`, `.cursor/rules/`), and `/proc`
(load, memory, uptime). It never opens `.env` or `auth.json`.

In `state.db` that includes the results of tools and the system prompt, to count failures and to see what the prompt is made
of. No text of a message, a prompt or a fact is put on the page: only counts, sizes, times, and the names of chats, jobs,
models, tools and skills.

**Runs**, in one build: a Python process with the engine of this plugin, `hermes auth list`, and `hermes usage --provider … --json`
for the main model and each reserve. Those two commands use the sign-ins of Hermes inside Hermes; the plugin sees only what
they print. Variables that look like keys, tokens or passwords are taken out of the environment of the build.

**Sends** nothing of its own, no telemetry. `hermes usage` asks the providers you are signed in to for your limits. The
one exception is yours to make: if you save an `ANTHROPIC_ADMIN_KEY` in the settings of the plugin and the main model is
from Anthropic, the build gets that key in its environment and a second Python process asks `api.anthropic.com` for the
real bill.

**Keeps**, all in `plugin-data/hermes-agent-dashboard/` in the home of the agent: the pages, the log of the last build
(`build.log`), daily totals and quota readings (`cache/`), and the plan, limits and state of the keys as Hermes tells them, without
the keys and their names. The pages hold names of chats and jobs, so on Linux and macOS the folder is closed to other users of the machine.

**The page** is shown in the sandboxed frame of Hermes. Its policy lets it load nothing from the network, send no
request, and run no script but its own.

## Settings

None are needed. To name the agent, set a subscription price or another time zone, put a `dashboard.json` into the data folder;
the fields are described in the [documentation of the dashboard](https://github.com/itpartypattaya/hermes-agent-dashboard#configuration--dashboardjson).

## What is not here

The config map, the memory map, the settings page and the upload of a billing export belong to the
[separate installation](https://github.com/itpartypattaya/hermes-agent-dashboard), which builds the pages by cron on your own server.
On macOS and Windows the tiles for load, memory and uptime show "—".

MIT
