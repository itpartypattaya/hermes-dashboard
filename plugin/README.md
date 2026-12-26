# Dashboard for Hermes

A page inside Hermes Desktop and the Webapp that shows how your agent is doing: what it costs, what is left of the
quota, what it remembers, what failed, and what to change. Read-only: it changes nothing in Hermes.

- **Overview**: what needs attention, the state of the gateway and of the machine, the model chain
- **Cost**: for 7 days, 30 days or all time: tokens and money by model, keys and balances, background tasks, the size of the prompt, tools that fail
- **Memory**: how full the notes are, what the memory did, the rules the agent is given
- **Memory map**, with the Holographic memory plugin: the facts themselves, what the agent remembers, who said it, what argues with what
- **Automation**: every cron job, when it runs and what it costs
- **Config**: what is set in `config.yaml`, by subject and with a search; keys, ids, people and texts are not shown
- **Capability map**: connectors, plugins, channels, memory and skills: what works, what is on or off, what is missing or not installed, and what cannot be told without
  opening the files with keys

![The overview of a made-up agent inside Hermes](screenshots/overview.webp)

A number that cannot be read is shown as "—", never as zero, and an estimate is called an estimate.

| Cost: what to change | Memory |
|---|---|
| [![Cost, dark theme](screenshots/cost.webp)](screenshots/cost.webp) | [![Memory](screenshots/memory.webp)](screenshots/memory.webp) |
| **Automation: the day of every cron job** | **Memory map: what is connected with what** |
| [![Automation](screenshots/automation.webp)](screenshots/automation.webp) | [![Memory map: names and the facts between them](screenshots/memory-map.webp)](screenshots/memory-map.webp) |
| **Config: what is set** | **Capability map** |
| [![Config](screenshots/config.webp)](screenshots/config.webp) | [![Capability map, dark theme](screenshots/capability-map.webp)](screenshots/capability-map.webp) |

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

When Hermes does not know this name, the plugin is not in its catalog yet: the
[documentation of the dashboard](https://github.com/itpartypattaya/hermes-agent-dashboard#as-a-plugin-of-hermes) has the command that takes
it from GitHub.

Hermes Desktop shows the page only after its own part is there and on:

- **The agent runs on this computer.** Restart Hermes Desktop, or press **Rescan** in the menu of **Hermes Market → Plugins**
  with an agent of this device chosen. Then turn **Dashboard** on there.
- **The agent runs on another machine.** The commands put nothing on this computer: install the plugin from the market
  of the app as well, leave it installed here, and update both together. The page is drawn by this computer, the numbers come from the agent.
  After an update from the terminal, restart the service the app talks to (`hermes dashboard`): it keeps the code it was started with.

The sections are tabs under the title. The language and the light or dark theme are those of Hermes: **Settings → Appearance**.
All nine languages of Hermes are there: English, 简体中文, 繁體中文, 日本語, العربية, Русский, Français, Deutsch, Español; a language
that a pack adds to Hermes shows the English pages. The translations were made and proofread by language models, not by native
speakers: corrections are welcome.

With several agents in one Hermes, turn the plugin on for each one you want to look at. The page follows the agent you
switch to, and each agent has its own pages in its own home.

## When the data is collected

When you open the page and the last build is older than 15 minutes, and when you press **Refresh**. There is no schedule,
so comparisons with last week and the quota forecast only have the days on which you opened the page. A build runs as a
process of its own, usually for less than a minute and for ten at most, and goes on if you leave the page. It makes the pages of
the language Hermes is in and removes those of the others, so nothing outdated is left on the disk; after a change of the language
the first page takes a build.

## What it reads, runs, sends and keeps

**Reads**, in the home of the agent you are looking at: `state.db`, `cron/` (jobs and the ledger of runs), `config.yaml`,
`SOUL.md`, `memories/`, the databases of the memory plugins and what a nightly memory review left in `cache/`, `skills/`,
`plugins/`, `pending/`, `logs/` and `.gitignore`. Of the copies of `config.yaml` in `backups/config/` only the
chain of the reserve models is read. Outside it: the rule files Hermes itself would load in the working folder
of the agent and above it (`.hermes.md`, `HERMES.md`, `AGENTS.md`, `CLAUDE.md`, `.cursorrules`, `.cursor/rules/`), and `/proc`
(load, memory, uptime). It never opens `.env` or `auth.json`.

In `state.db` that includes the results of tools and the system prompt, to count failures and to see what the prompt is made
of. No text of a message or a prompt is put on the page: only counts, sizes, times, and the names of chats, jobs,
models, tools and skills.

Two sections show more than counts:

- **The memory map holds the texts of the facts the agent keeps**, also about other people. It is there when the memory of the
  agent is Holographic 0.61.0 or newer, in one store for the whole agent. The plugin
  decides what may be shown: a forgotten fact is a number and a date, a text that looks like a key is left out. What
  you make the agent forget leaves the page at the next build, not at once. At most 400 facts are drawn, fewer when they are long, and the page
  says how many there are. With `plugins.isolation: host` (not the default) Hermes gives no commands of a memory plugin, and there is no map. To do without the map, put `{"views": {"memory_map": false}}` into `dashboard.json` (see Settings).
- **Config shows a value only if it looks like a setting**: yes or no, a number, a model, a time, a language. Of everything
  else it says that it is there: keys and passwords, addresses beyond the name of the host, ids, people, folders, prompts and other texts.
  In the sections of plugins, messengers, MCP servers and secrets, and in sections it does not know, only the names of settings,
  plugins and servers, sizes and a few common words such as `polling` or `oauth` are shown. Names decide a part of this: a password under a name that
  does not sound like one, in a section of Hermes itself, can still be taken for an ordinary word.
  `{"views": {"config_map": false}}` in the same file switches it off.

**Runs**, in one build: a Python process with the engine of this plugin, `hermes auth list`, `hermes usage --provider … --json`
for the main model and each reserve, and `hermes holographic map --json` when the memory is Holographic. The first two use the
sign-ins of Hermes inside Hermes; the plugin sees only what they print. It starts no file of another plugin itself. Variables that look like keys, tokens or passwords are taken out of the environment of the build.

**Sends** nothing of its own, no telemetry. `hermes usage` asks the providers you are signed in to for your limits. The
one exception is yours to make: if you save an `ANTHROPIC_ADMIN_KEY` in the settings of the plugin, every build gets that
key in its environment, and when the main model or a paid reserve is from Anthropic, a second Python process asks `api.anthropic.com` for
the real bill.

**Keeps**, all in `plugin-data/hermes-agent-dashboard/` in the home of the agent: the pages, the log of the last build
(`build.log`), daily totals and quota readings (`cache/`), the counters of every conversation
(`cache/dashboard-usage.db`: model, tokens, money, the name of the chat, the names of the tools, no text), and the plan, limits and state of the keys as Hermes tells them, without
the keys and their names. The pages hold names of chats and jobs and, with the map, facts from the memory, so on Linux and macOS the folder is closed to other users of the machine.

A conversation you delete in Hermes keeps its tokens and money on the Cost tab, and with them the name of its chat. To forget it
here as well, delete `cache/dashboard-usage.db`: the next build starts it anew from what Hermes still has.

**The page** is shown in the sandboxed frame of Hermes. Its policy lets it load nothing from the network, send no
request, and run no script but its own.

## Settings

None are needed. To name the agent, set a subscription price, the day the subscription began or another time zone, put a `dashboard.json` into
`plugin-data/hermes-agent-dashboard/` in the home of the agent, for example:

```json
{
  "agent": {"name": "My agent"},
  "providers": {"primary": {"subscription_usd_month": 20, "subscription_since": "2026-03-18"}}
}
```

The fields are described in the [documentation of the dashboard](https://github.com/itpartypattaya/hermes-agent-dashboard#configuration--dashboardjson). The language,
the fonts and the folders are not taken from this file: inside Hermes they are those of Hermes.

## What is not here

The settings page, the upload of a billing export, and in **Config** the defaults of Hermes beside your values and the comparison with
a git branch belong to the [separate installation](https://github.com/itpartypattaya/hermes-agent-dashboard), which builds the pages by cron on your own server.
On macOS and Windows the tiles for load, memory and uptime show "—".

MIT
