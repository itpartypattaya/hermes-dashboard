# Changelog

## v0.18.1 — 2026-12-27

**A forgotten fact leaves every page, and the layout holds in all nine languages.**

- **Inside Hermes a forgotten fact is gone from the pages of every language.** A build makes the pages of the language Hermes is in; those of the
  others stayed on the disk with what the agent had forgotten since, or with a memory map that was switched off, and were shown first after a change
  of the language. Now they are removed. After a change of the language the first page takes a build.
- **Arabic**: the chain of reserve models was read from its end. Percent signs, dashes and words in brackets stay where they belong, and on
  a phone the drawings open at the names of their rows.
- **On a phone** the table of cron jobs scrolls instead of being cut off, the tiles of the main model stay on the screen, and the first column of a
  table is wider than a word.
- The words of the memory drawing fit their boxes, numbers are not broken between two lines, Japanese breaks lines by its own rules, the
  long German tabs fit the bar at the bottom.
- For those who change the code: [ARCHITECTURE.md](ARCHITECTURE.md). For those who find a hole: [SECURITY.md](SECURITY.md).

## v0.18.0 — 2026-12-27

**A calendar of the year, and the pages inside Hermes no longer mix up their sections.**

- **The year by day**, at the bottom of the Cost tab: a cell is a day, its shade is how many requests the model answered on it. A long chat
  fills the days it went on and not the one it began on. A day without work and a day without data look different, the numbers of the shades
  are in the legend, and the months can be read as a table. The week begins as in the language of the page.
- The times of the answers are kept in `cache/dashboard-usage.db`, so a chat deleted in Hermes stays in the calendar. Chats deleted before
  the first build with the calendar are not in it, and the card says so.
- **Inside Hermes a tab no longer shows the section before it.** The tab was marked at once and the page under it changed later: for up to half
  a second, longer with a distant agent, one section stood under the name of another. A page that was open already comes back at once.
- **A change of the language does not end in "Turn the plugin on".** The service Hermes Desktop talks to keeps the code of the plugin it was
  started with, and an old one refused the new languages. The page comes in English then, and the line under the title says to restart Hermes
  where the agent runs. The READMEs say it for updates.

## v0.17.1 — 2026-12-27

**Fixes after a review of the last three releases, and the translations read again.**

- **What a former reserve cost stays in "Economics"** when the main model is not on a subscription and no reserve is left in the chain. The card
  said "≈$0.00" while the table of models had the money. "Who answered" shows its requests too.
- **Settings can no longer make the build overwrite a file.** `providers.primary.quota_cache` is a path the build writes to, and it could be changed from the
  browser: with the password of the dashboard, `config.yaml` of the agent could be replaced. It is changed only in the file on the server now, like the other paths.
- **Inside Hermes a time zone given by its name alone works.** `"timezone": {"name": "Asia/Bangkok"}` in the settings of the plugin gave UTC. A name that is
  not found is named in the log of the build; the zone of the machine was taken without a word.
- **The bill of the provider is not called an estimate.** Where the main model is paid by usage and all the money comes from real bills, "Economics" says so.
- "Automation" stays on the page when `state.db` cannot be opened. An agent whose folder has `#` or `%` in its name has its numbers. A section of the wrong
  kind in `dashboard.json`, such as `"providers": []`, is named in the log and replaced by the defaults; it used to stop the build.
- The capability map does not show what is written in `memory.provider` when it is not a name.
- **All eight translations read again in full, 117 corrections.** Among them: Settings and Config had one name in Spanish, "60+ days" read as "sixty-odd" in
  Simplified Chinese, some texts sent the reader to a tab by a name it does not have. In Arabic a date and the number after it stood in the wrong order.
- The README says how to install the dashboard inside Hermes, and names the two ways to have it at the top. The installation on a web server
  starts from four settings instead of the file of an example, which named Codex the main provider for everybody; it says how to update, go back
  and remove. `examples/nginx.conf` names the folder of the pages.
- The READMEs name the nine languages at the top and show the pages inside Hermes; their pictures are taken again.
- The tests take their temporary folders away. A run used to leave about 270 of them.

## v0.17.0 — 2026-12-26

**Every language of Hermes, one period for the whole Cost tab, and two maps that say more.**

### Languages

- **The dashboard speaks every language Hermes has.** Inside Hermes it follows all nine: new are German, French, Spanish,
  Japanese, Traditional Chinese (it got the simplified one) and Arabic, whose page runs from right to left. Dates, numbers, plural
  forms and marks are those of the language. The translations were made and proofread by language models, not by native speakers.
- The plugin builds the pages of the language Hermes is in and no others, so a build takes about a third of the time. After a change
  of the language the first page takes a build. The name in the sidebar changes with the language too, without a restart.
  When the agent runs on another machine, update the plugin on both: the app and the agent have to agree on the language.
- A separate installation builds English, Russian and Chinese as before; the other six are switched on in `i18n.languages`,
  the settings page included. With five languages and more the switch and the rows of the settings page no longer run out of
  the page. `zh-TW` and `zh-HK` in `dashboard.json` now mean Traditional Chinese.
- `python tools/extract_strings.py <code>` also finds translations that lost a parameter, a tag or a plural form; `all` sums up every language.

### Cost

**One choice of the period for the Cost tab: 7 days, 30 days, all time.** Every card, the table of models, the background tasks,
the charts and the chats show the chosen period and agree with each other in it. The page remembers the choice, inside Hermes too.

- **A period says since when there is data**: "30 days since 14.12" for a young agent or a cleaned journal, and always for all time.
- **All time outlives the journal of Hermes.** Every build copies the counters of the conversations into
  `cache/dashboard-usage.db`: model, tokens, money, chat, names of tools, never a word of the text. What Hermes deletes later stays
  in the totals. The days of the real bill are kept as well, the provider gives out only thirty.
- **Subscribed since**, a new field of the main model on the settings page (`providers.primary.subscription_since`): what the
  subscription has cost over all time is counted from it. Without it the subscription is left out of that total, and the page says so.
  In a week a subscription is 7/30 of its price; thirty days are the monthly price, as before.
- The weekly budget bar is shown with the 7 days, which it is about.
- Requests Hermes booked without a chat (before 0.20) are one line in the list of chats, not one for every messenger.
- **The total in the words is the big number.** The sentence under "Economics" left the other models out of its total and named the
  reserve twice; now it is the same sum, with each part once. The paid share and the routing count the requests to other paid models too.
- **A reserve that was replaced stays a reserve for its time.** The dashboard notes the chain of `config.yaml` at every build and reads the
  copies of it Hermes keeps, so the money and the forced switches of the former reserve no longer move to "Other models". Since when the chain is
  known is said on the page; earlier than that nothing is guessed.
- Money the main model cost by tokens before it was on a subscription is in "all time".

### Maps

- **The memory map has a tab of its own inside Hermes**, next to Memory, as in a separate installation. It used to be the last part of
  Memory, far below the rest. When there is no map to show there is no tab; when it is gone after a rebuild, the overview opens.
- The memory map is no longer marked "experimental". On the dark theme the list beside the connections has a dark scrollbar.
- **The capability map judges by the rules of Hermes.** It used to retell `config.yaml`: a plugin nobody had switched on was "YES", an MCP
  server without `enabled` was "available" although it was running, a channel written as `telegram:` was not there at all. Now
  every card says one of six things: **works** (a tool answered, a model replied or somebody wrote in the last 30 days, and when),
  **on**, **off** (and by which setting), **incomplete** (and what is missing), **not installed**, or **cannot tell**, when a key or the
  version of Hermes decides.
  `.env` and `auth.json` are still not opened; the card names the key instead.
- The map knows `plugins.disabled`, `agent.disabled_toolsets`, `platform_toolsets` (what `hermes tools` writes), `skills.disabled`,
  `stt.enabled`, `skills.external_dirs` and the switches of the memory, and that search, the browser, the voice and the reading of pictures
  are on without any setting. Where only some channels go without a tool, the card names them.
- A `config.yaml` that cannot be read is said to be so. The map then shows only what was used, and no longer guesses.
- The number of scheduled jobs is no longer on the map: it is in Automation and on the overview.
- The number of custom skills counts skills, not folders: a folder with two skills is two, a folder without `SKILL.md` is none.
- Cards of your own in `connectors.extra_cards` go on working: `ok` is shown as "on", `avail` as "off", `no` as "not installed".

## v0.16.0 — 2026-12-26

**The settings page, made for a person.** It was 66 fields on sixteen screens; now it is eight lines that say what is set and
where it comes from (from Hermes, set by you, by default), and open when you click them. On top is only what the dashboard cannot
find out by itself, the rare settings are folded under "For experts", and paths and patterns are only in the file.

- **Saving works in Chrome, Edge and Opera again.** The page told the browser to send no referrer, the browser then hid the
  origin of the page's own forms, and every save was refused with "Request rejected".
- One button saves and rebuilds; the page tells when the dashboard is ready and when the build has failed. A changed field is
  marked and says what it was.
- Only what was changed is written to `dashboard.json`. A save used to drop the keys of a row the form does not know, for example
  in `providers.paid`, and to write all the defaults into the file, which turned off what the dashboard finds out by itself.
- **No second list of the reserve models.** The real bill of Anthropic is found without `cost_cache`, and a key that costs nothing is
  named in `providers.prices`: `{"id": "gemini", "model": "gemini-2.5-flash", "free": true}`. Those were the two reasons to keep
  `providers.paid` and `providers.free`; the settings page offers to drop them.
- Every entry of `fallback_providers` is a reserve of its own: two models of one provider were shown as one.
- The time zone is that of Hermes when `dashboard.json` names none; until now it was UTC. `timezone.name` alone is enough, and
  then the clocks change by themselves. A file with `offset_hours` works as before. The alert about the quota names the hour in the
  same zone.
- The bill of Anthropic is not added to an estimate of the same calls when the main model and a reserve are both of Anthropic.

## v0.15.0 — 2026-12-26

**Two sections more inside Hermes.**

- **Config**: what is set in `config.yaml` of the agent, by subject, with a search. Hermes writes only what differs from its
  defaults into that file, so this is the list of what was changed. Keys, addresses beyond the host, ids, people, folders and
  texts are not shown, it is only said that they are there. The view of a separate installation, with the defaults of Hermes and the drift, stays as it was.
- **The memory map is a part of Memory** and appears by itself when the memory of the agent is Holographic 0.61.0 or newer, which has the command
  `hermes holographic map`. The page of the plugin then holds the texts of the facts. `"views": {"memory_map": false}` in the
  `dashboard.json` of the plugin leaves it out. The plugin starts no file of another plugin, only the command `hermes`.
- The capability map names an MCP server by its command or by the host of its address. The whole address stood there before, with a key if
  there was one in it.
- A `config.yaml` that does not parse no longer puts the line with the mistake, and the key that may stand in it, into the log of the build.

For a separate installation: the last two points hold there too, and a time zone with half an hour (`"offset_hours": 5.5`) reaches the dates of the memory map. West of
Greenwich the memory map failed ("exit code 2"), because the zone was taken for an option; it works now. Nothing has to change in a
crontab or in `dashboard.json`.

## v0.14.0 — 2026-12-26

- **Inside Hermes the pages look like a page of Hermes.** The second menu, the background and the title of its own are gone: the
  title, the tabs and **Refresh** are drawn by Hermes, the tabs stay in sight while you scroll, and the page is see-through, so it
  fits the light, the dark and the classic look. A separate installation looks as before.
- The plugin is called **Dashboard** in the sidebar, no longer "Agent pages". Its README says what to do when the page does not
  show up after an installation in the terminal, and when the agent runs on another machine.
- **One name: `hermes-agent-dashboard`**, so that nobody takes it for `hermes dashboard`, the web dashboard of Hermes itself. It is
  the name of the repository, of the command and of the plugin. GitHub forwards the old address, and `bin/hermes-dashboard` stays:
  a clone, a crontab and a service you already have go on as they are, also after a `git pull`. A plugin installed by hand as
  `hermes-dashboard` has to be removed and installed again; its history of the quota starts anew.
- A main model of a provider nobody could name is no longer introduced twice in the title of its card, and the Russian text
  no longer calls a model "he".

Nothing has to change in a crontab or in `dashboard.json`.

## v0.13.1 — 2026-12-26

- Without the web fonts (`views.web_fonts: false`, no answer from Google, and always inside Hermes) English and Russian text
  was drawn by a Chinese font, with wide gaps around quotation marks. It is in the font of the system now.
- The plugin has pictures in its README, and says what to do with several agents in one Hermes.

## v0.13.0 — 2026-12-26

**The pages inside Hermes.** `plugin/` is a Hermes plugin that shows the dashboard as a page of Hermes Desktop and of the
Webapp: no clone, no cron line, no web server. It is not in the plugin catalog yet; `python tools/build_plugin.py OUT` puts its
tree together. The language and the theme are those of Hermes. The config map, the memory map and the settings page stay
with the separate installation.

**For a separate installation**

- Skills that came with Hermes, and folders such as `.hub`, are no longer counted as the agent's own when there is no list of
  yours in `.gitignore`. The number of custom skills can go down.
- The capability map and the config map read `config.yaml` with `ruamel.yaml` where Hermes no longer has PyYAML.
- A build that was killed does not keep the next one out for fifteen minutes any more: the system holds the lock. The empty
  `.hermes-dashboard.lock` stays in the output folder, and that is normal.

Nothing has to change in a crontab or in `dashboard.json`.

## v0.12.0 — 2026-12-26

**The dashboard no longer opens the files with the keys of Hermes** (`.env`, `auth.json`). It asks Hermes instead, with two of
its own commands: `hermes auth list` and `hermes usage --json`.

- **Keys and balances**, a new card in the Cost view: which key Hermes uses, which one rests and until when, what is left on the
  account of OpenRouter, Codex credits and others that report it. A provider that tells nothing is named as such.
- The state of the main model holds when the quota ran out between two readings: Hermes gives no numbers then, but it does
  say that the key rests. The time of the return is exact when the quota window is known.
- The quota card needs no settings any more. `providers.primary.quota_cache` is now a copy for scripts of your own.
- "Needs attention" says when the state of the key could not be checked, for example without a `hermes` command.

**Before you update**

- An Anthropic admin key that is only in Hermes' `.env` is not seen any more. Put `ANTHROPIC_ADMIN_KEY` into the environment
  of the cron line that builds the pages. Until then the page says so, and the card goes back to the estimate as the bill ages.
- The quota and the balances need Hermes 0.21.4 or newer (`hermes usage`). The state of a key works with older versions too.
- `collectors/codex_quota.py` keeps its path and both modes, no crontab has to change.
- Browserbase, Browser Use and Firecrawl are named on the capability map when `browser.cloud_provider` names them; a browser
  that works by a key in `.env` alone is shown as "Browser".

## v0.11.1 — 2026-12-26

**What the page claims is what the agent does.** Found by checking a live page against its agent, line by line.

- While the main model is down, the banner and the chain name the reserve that gave the last answer, not the first one in
  the list: that one can be out of money. "Answering now" is said only of the last hours; otherwise it is "answered last" or
  "next in line".
- The capability map showed working plugins as switched off: the memory plugin Hermes turns on with `memory.provider`, and
  plugins inside a category (`image_gen/...`, `stt/...`). Descriptions are also read from `plugin.json`.
- A browser of your own (`browser.cdp_url`) has its card, and Browserbase is no longer called the one in use next to it.
- "Memory calls" counts the tools of Holographic too, not only the built-in one.
- Schedules are told in words: "every hour at :17", "daily 03:55, 09:55", "Mon, Thu 22:00". A job of the weekdays was called
  just "every 15 min"; what cannot be said whole stays as cron writes it.

## v0.11.0 — 2026-12-26

**Is the memory working.** Two new cards in the Memory view. Holographic: what was learnt, changed, merged and forgotten
in 7 and 30 days, how often the memory is used, facts that never came in useful. Dreaming: how the last nights went, what
waits for your answer, and a night that broke off although cron says "ok". Counts and dates only, never the text of a fact.

**The Memory view shows the memory you have:** Holographic, another provider or only MEMORY.md / USER.md. The picture no
longer draws plugins that are not installed, and Hermes' own limits are used when `config.yaml` sets none.

**What every request carries** (Cost): the size of each part of the instructions, and the largest one you can change.

**Does the agent see its rules** (Memory): SOUL.md, AGENTS.md / CLAUDE.md, MEMORY.md and USER.md against what the model
really got. A file that is cut, hidden by the scanner or missing in the newest chat is also a row in "Needs attention".

**Works without a `providers` section.** Any main model (an API key, OpenRouter, Gemini, your own server) is counted from
`config.yaml` and Hermes' own records. An unknown price is called unknown, not $0. What `dashboard.json` says still wins.

**Prices Hermes does not know.** Set a monthly subscription or a tariff per 1M tokens, in dollars or yuan. GLM, Kimi, Qwen,
StepFun and Tencent plans are recognised by their address. Yuan join the total only when you give a rate.

**How old is this page.** The page counts its own age by your clock. When the build has stopped, every view says so at the
top: until now a page from last week looked as healthy as a new one.

**Easier to read at a glance.** "Needs attention" ends with a line of what was checked and is fine. "What to change" puts the
problem first, then its numbers, then what to do. Repeating tool failures and cron jobs have a strip of days. The server
tiles say what is left ("49 GB free of 80") and whether that is enough. A coloured edge now means a verdict; plain numbers
have a grey one. On a phone the language switch is no longer squeezed, and what needs attention comes first.

**The dashboard speaks Simplified Chinese.** Every view, the memory map, the capability map and the settings page, with a
third button, 中文, in the language switch. English, Russian and Chinese are built when `dashboard.json` does not name its
languages; one that lists them keeps exactly those, and `"zh"` (or `"zh-CN"`) in `i18n.languages` adds the new one. The
Chinese page takes its characters from the fonts of the system, writes dates as 12-24 and 2026-12-24 and puts Chinese
marks between phrases; facts, code and settings are shown as they are kept.

**Fixed:** Google tool groups were empty on Hermes 1.x; a switch to a reserve in Discord, WhatsApp or Slack was not counted;
a chat with an empty token counter was lost from the list; the capability map called every memory "SQLite + FTS5"; a renamed chat
stood in "Requests by chat" twice, and its numbers broke over three lines; on a phone the rows of the settings page had no
field names, and the page was wider than the screen; a cron job with a model of its own was counted as a switch to a reserve;
the capability map opened the overview when the reader had chosen another language.

**Faster on a big history:** 210 MB of chats in two languages took 33 s to build, now 7-9 s.

**Fixed on the settings page:** the units (tokens, days, characters) were shown in English in every language. Saving the settings form dropped the captions of
watchdogs, timeline categories and system jobs in the languages that are not being built. A hint that names
`index.<lang>.html` or `<b>` showed "index..html" and nothing.

## v0.10.0 — 2026-12-25

**README with pictures, in three languages.** Screenshots of the demo agent, a diagram of how a build goes from the
agent's files to the page, and full Russian and Simplified Chinese translations. `tools/make_screenshots.py` redraws the
pictures; the host tiles on them are invented, not read from the machine that draws.

**What to change** opens the Cost view: at most three conclusions by plain rules, no model involved. Each has its numbers
and what to do, down to the name of the setting: a background task on a paid model, a quota that scheduled jobs use up
before its reset, a tool that keeps failing for a reason you can remove, answers cut off by the step limit, a pile of
skills nobody opens.

**Will the quota last.** The dashboard now keeps the readings of the subscription quota
(`cache/dashboard-quota-history.csv`) and says "at the current pace it runs out on Thu 24.12 18:00, 2 d 6 h before the reset".
It stays silent until there is enough history. A quota that will not last is also a row in "Needs attention".

**Background tasks:** what chat titles, pictures, compression and the rest cost, on which model, and which `config.yaml`
setting changes it. The rows are a part of the provider cards, not an addition to them.

**Answers: problems and the most expensive.** How many answers failed, hit the step limit or broke off in 30 days, and
the five that took the most tokens. The text of an answer is never read.

**Skills nobody uses:** what sits in the agent's instructions and was not opened for 60 days, and how to switch it off.

**Fixed:** the event feed said "No incidents" when skipped cron runs could not be checked; the run history said "nothing
was lost" beside a skipped run, or with a single run still going; a Gateway stuck in "starting" did not reach "Needs
attention"; an `"error"` quoted on a web page the agent read counted as a failure of the tool, and failures of one long
chat merged into one with providers that number their calls from zero; on Python 3.14 a closed folder read as an empty
approval queue or a missing log.

## v0.9.0 — 2026-12-25

**The page starts with what needs you.** A new block on top of the overview lists at most five things, the
urgent first, with their age and a link to the card: Gateway down, disk or RAM full, cron jobs overdue, failed,
skipped or without their result delivered, a failed command scanner, edits waiting for approval, a tool that keeps
failing. One row per kind of problem, not per job. What could not be checked is named, and then the block does
not turn green.

**Cron: what never arrived and what never ran.** The page read only the last status of a job. Now it also shows a
result that did not reach the chat (the text of the error is not printed: it can hold a chat address), a one-off
reminder that was lost, a send stuck in the queue, and, from `cron/executions.db`, a run history: failures, skipped
runs, undelivered results, and whether a failure is over, going on or muted. **Fixed:** a result still being sent
(`delivery_queued`) and a run stopped on request (`cancelled`) were counted as failures in the cron card, the feed and
the watchdog tiles; a broken `jobs.json` read as "No incidents". The tile "Failing or overdue" is now "Jobs with problems".

**Approval queue** on the Memory view: how many memory and skill edits wait, for how long, and whether the gate is on.

**Tools that keep failing** on the Cost view: "Terminal: command not found, 7 times in 8 days". Kinds come from a closed
list; error texts, paths and arguments never reach the page.

**Spend by model** on the Cost view: requests, tokens and money of every model, adding up to the provider cards and to
"Economics". With a real bill loaded, the difference from the estimate is a row of its own.

**The fact tile says both numbers:** how many facts are stored and how many the agent can still recall, the
number the memory map opens with.

**Easier to read.** Tokens by day no longer draw the cache, which squeezed everything else into a strip, and have a scale;
reasoning has its own colour; the average, like the peak, is without the cache. Daily charts end with the owner's day (`timezone.offset_hours`): on a server
in UTC the first hours of a new day were missing. Secondary text has a contrast of at least 4.5:1
and is 11 px or larger (the labels inside the scalable diagrams are not changed). The Russian page speaks Russian: words that bypassed translation (chart legend, Gateway state,
quota windows) and English left inside the translations.

**The memory map is made to be read.** The tab opened with counters and names; to read what the agent remembers
one had to open cards one by one, facts without a name were at the very end, and nothing said when memory last
changed, so a fresh page looked abandoned. Now:

- the first page is the memory itself, fact by fact in plain sentences by month, with the names, who said it and how
  often it came up; a bar per month; the last new fact's date beside the time the page was built; the facts search no
  longer finds (`low_trust`) apart, under words that say so;
- a new page, **Connections**: a graph of names and facts with the texts in a list beside it (`assets/memory-map.js`);
- every question quotes both sides and gives the words to answer with; two records of one thing are called that, not a
  contradiction, and a pair the nightly review proposes to merge is one question instead of two;
- «without a name» opens the list of those facts;
- over the export's size limit the title counts what is on the map instead of claiming it is all the agent remembers;
- a name's card is its facts as tiles; names the export could not type are no longer filed under «not determined»;
- five pages instead of eight. Old addresses lead on: `#mmap/ents` to the memory, `#mmap/conflicts` and `#mmap/weak` to
  «Needed from you», `#mmap/removed` to «What changed»;
- the tab says it is one memory store, not everything the agent knows;
- text is 14 px or larger (small state marks 13 px) with a contrast of at least 4.5:1 in both themes.

The export, its privacy rules and the settings are the same. With `views.memory_map` off nothing changes.

**Money follows the model that answered.** Hermes names one provider per conversation on the `sessions` row, the
one of its first call, so a chat that fell over to a paid model half way was counted as free. Tokens, cost,
fallbacks, the event feed, the banner and the cron table now read `session_model_usage`, as the core's own
analytics do; conversations it has no rows for still come from `sessions`. Helper calls (titles, pictures,
review) are counted as money and are not a fallback. The core's price is kept for every row that has one, the
tariff fills in only the rest, and sessions without a model call are no longer "deliberate" paid work. A fallback
counts on the day it happened, even in a chat that fell back before; tokens and money of a long chat count on the
day it first used the model, because Hermes keeps no split by day.

**Reasoning is a part of the output.** It was added on top of it: "Processed", "Covered by subscription", the
daily chart, tokens by chat and the cron table were too high by the reasoning tokens.

**Old data says it is old.** The quota card prints the age of its snapshot, counts the time left from the reset
itself and shows no remainder for a window that has reset since. Billing data ages when the page is built, not
when the collector last ran. Cron jobs and watchdogs behind their schedule are overdue: red tile, one row in the
feed, no "No incidents", and the counter of the cron card includes them. A collector that got nothing now tells the log why.

**Tiles can be something other than green.** Gateway, load, disk and RAM have thresholds (disk and RAM 85/95%,
load 1.0/2.0 per core) and no colour without a reading. The disk is the one the agent lives on, and its share is
the one `df` prints.

**The banner and the routing chain agree.** One rule decides whether the primary can answer: a reset that has
passed is not an outage, a rejected key is not "answering now", one usable key of the pool is enough.

**The settings page is no longer a shell.** `budgets.env` takes only numbers from the browser (cron wrappers
`source` it) and no name the shell itself uses; the programs the build runs, the files it writes, the git ref of
the Config view and the logs it searches change only on the server; an upload cannot leave `cache/`; the favicon
has to be an image of the agent or the engine; error messages are escaped. *If you set any of those from the
browser, edit `dashboard.json` on the server instead.* Also fixed: tables of providers, watchdogs and people were squeezed into two columns; saving behind the
documented proxy left the page and lost the message; saving "Paths" blanked the gateway unit; `1e999` and `nan`
passed as numbers.

## v0.8.2 — 2026-11-03

**Per-job telemetry works again on Hermes 0.22.1+.** Since 0.22.1 Hermes runs an LLM cron job in a session
of its owner, `local-<hash>`, and names the job only in the admission that started it (`session_admissions`,
request id `cron:<job id>:<execution id>`). The card «LLM job telemetry» looked only for `cron_<job id>_<time>`
session ids: it silently counted only runs from before the upgrade, then disappeared once they left the 30-day
window. It now reads the job from the admission and still reads the old ids, so a history that spans the
upgrade counts both. Like Hermes itself (`cron_run_identity`), it counts only an admission of the scheduler
principal `cron-owner`, and the first one by `seq` names the job, whatever order the database index would
return.

**Contract check against real Hermes.** A CI job installs the latest core release, lets it write a home with
its own code and builds the dashboard from it (`contract/`); this is how the telemetry break above was found.
The unit tests run on `ubuntu-24.04`: `ubuntu-latest` moved to 26.04, which has no Python 3.9. Tests: 91 → 95,
plus 8 contract tests.

## v0.8.1 — 2026-10-30

**The memory map says when it is cut.** holographic 0.25.0 keeps at most 1000
facts and 300 names in the export (a 10,000-fact store made a 26 MB page) and
reports it in `SNAP.limits`; the tab's overview and "About the snapshot" now
say "it shows N of M facts / names" in both languages, so a cut map is not read
as the whole memory. Under the limit, or with an older plugin, nothing changes.

Codex review of the whole tab (30.10.2026): a contradiction whose side the limit
cut no longer vanishes while its button still counts it (the card stays, the cut
side shows its number); a failed export's log line names an error only when it is
a Python or sqlite3 exception class (a last stderr line shaped like `…Error` could
be stored text), and an unknown `schema_version` is logged by its type, not its
value. Tests: 86 → 91.

## v0.8.0 — 2026-10-30

**Memory map tab — experimental** (off by default, `views.memory_map`; the header
says «experimental» / «экспериментально»). Its wording and the export format behind it may
change. It shows personal data: serve it only behind basic-auth over TLS; it needs the
holographic memory-map release with `memory_map.py --config` (README, "Memory map
(experimental)", for all the risks). What the agent actually
remembers, for a person to read: an overview with what waits for a decision and
five counters in words, people and topics, a card per name and per fact (who
stands behind it, trust as weak / normal / strong, versions — a corrected one
without its text), contradictions, facts on a weak basis, the week, removed and
closed (a forgotten fact is its number and date, nothing else), and what the
snapshot does and does not contain.

The data is not read by the dashboard: the holographic memory plugin exports
one store as JSON (`memory_map.py --json`) and applies every privacy rule
itself; `gen_memory_map.py` runs it in a separate process with a timeout
(`memory_map.plugin_dir`, `store`, `python`, `timeout_s`, `dreaming`) and only
draws it, escaping every string — memory text comes from chat messages. A
failed export (crash, not JSON, unknown format, hang, missing plugin or store)
makes the tab say it is unavailable and logs `[section] memory-map failed`; the
rest of the build is unaffected. Off, the pages are byte-for-byte what they
were and nothing is spawned. The demo (`tools/make_demo.py`) shows an invented
family.

People, topics and names memory cannot type are listed apart (the export
decides: a person only by what the store holds, never by a capital letter). A
contradiction shows which fact the agent leans on now — the side search puts
first by the plugin's own trust floor and trust x decay, read from the agent's
`config.yaml` (passed as `--config`) — and why, or says that the question
decides; plus the words that tell the two apart. A fact card draws its versions
as bars on a time axis (from the record to the replacement; a corrected one
without text), and a name card draws its connections around it (the 8 with
most shared facts, the list has all). One number means one thing: the tab's
button counts what its overview tile counts (names in question are no longer
added to the weak facts), and only the numbers a person answers in the chat
(D-NN) are shown.

"About the snapshot" says how many records of the nightly review's files the
export left out for another shape (the export lists them; their contents stay out).

Review before release (30.10.2026): the exporter no longer gets the Anthropic
admin key the usage collector reads (`child_environment(..., credentials=False)`);
a record the tab cannot draw or an exporter that dies on a stored text leaves a
log line with the error's kind only, never its message, and a fact number that is
not a number is shown as `№?` instead of failing the tab; on Linux a timeout
kills the exporter's process group (a wrapper such as `uv run` left the real
exporter running); with the tab on, the build warns when every local user can
read the pages and the README says how to close the folder (`chmod 2750`, the web
server's group); the browser's Back button from the map returns to the view it
names. Requires holographic 0.24.0 or later.

Tests: 67 → 86 (two of them, the process group and the folder warning, run only on POSIX).


## v0.7.2 — 2026-08-31

**A rejected primary credential is now announced.** It was the one failure the
banner could not describe, and the most expensive: unlike an exhausted quota,
a credential invalidated at 401 never recovers on its own, so every answer goes
to the paid fallback until a human happens to notice. Found on the reference
install, where the primary had been rejected for fourteen hours with nothing on
the page saying so.

Two gaps, one shape — a detector built for one failure mode and blind to the
neighbouring one:

* `last_status: "dead"` / `last_error_code: 401` was not looked at at all; only
  `"exhausted"` was.
* Even `"exhausted"` stayed silent unless it could name a reset time or saw a
  429, so an exhausted entry with neither displayed nothing.

`primary_credential_problem()` now reports both, the banner distinguishes them,
and the rejected case says what to do about it — the quota watchdog cannot warn
here, because it authenticates with the same broken credential.

Tests: 66 → 67.


## v0.7.1 — 2026-08-31

Fifth sweep, same vein. Three more places where one idea had two spellings — one
of them introduced by the containment work in v0.6.0.

* **Two rules for the primary model's name.** The routing chain read
  `model.default`; the cost card read `model.default` *or* `$MODEL_MAIN`. With
  only the environment variable set, the two views named different models on the
  same page. One `primary_model()` now, and `MODEL_MAIN` is documented.
* **Two declarations of the memory dict.** v0.6.0 added a literal fallback for
  when the memory probe fails, spelling out the same keys the probe returns. Add
  a key to the probe and a failed probe becomes a failed page. Both come from one
  constructor now.
* **Nobody checked that the two configs agree on the primary provider.**
  `dashboard.json` names one and the agent's `config.yaml` names another; a
  mismatch is invisible and expensive — cost is attributed to a provider the agent
  never uses, so the primary card reads zero and every real session looks like a
  paid fallback. The build says so on stderr now.

Tests: 63 → 66.


## v0.7.0 — 2026-08-31

The fourth sweep went straight at the pattern the third one named: a concept with
more than one implementation. Six found; four of them were silently wrong on any
installation configured differently from the reference one.

* **An uploaded cost export could never be read.** The settings page writes
  `<provider id>_cost_export.csv`; the collector globbed for `anthropic_*` and
  `claude_api_cost*`. The two agreed only because the reference provider is called
  `anthropic` — for `claude`, `openai` or any other id the file was written, the
  page said it was saved, and the card stayed on the estimate forever. The
  collector now owns the convention and the settings page imports it.
* **A language with no locale was accepted.** `i18n.languages` and the files in
  `locales/` are two answers to "what can this dashboard speak", never reconciled:
  listing `de` produced `index.de.html` full of English, labelled `<html lang="de">`,
  with the switcher offering it. `validate()` reports it now.
* **The per-provider fallback was hand-rolled.** `gen_usage` built its own version
  of the forced-fallback condition, so it missed both the activity rule added in
  v0.4.0 (sessions that never called the model counted as incidents) and the SQL
  quoting fixed in v0.5.1 (a source name with an apostrophe broke the query). It
  calls the shared `forced_fallback_of()` now.
* **Free was decided two ways.** In SQL a `providers.free` entry without a `model`
  covers every model of that provider; the cron billing tiers compared exact
  `(id, model)` pairs instead, so those jobs were filed under "Direct paid API".
* Also: `gen_banner` carried a third hand-written copy of SQL string quoting, and
  the character set of a language code was defined once in `config` and again in
  the settings cookie parser. Both now have one definition.

Tests: 57 → 63.


## v0.6.1 — 2026-08-31

A third sweep. Three findings, all of the same shape as the earlier ones: one
concept with two implementations that quietly disagree.

* **Two answers to "which day".** The daily chart bucketed sessions with SQLite's
  `localtime`, which is the *machine's* timezone, while every timestamp on the
  page is formatted through `timezone.offset_hours`. On a VPS running UTC — the
  default image almost everywhere — with an owner in UTC+7, every session before
  07:00 landed in the previous day on the chart while the event feed showed the
  right one. Reproduced on the reference server by forcing `TZ=UTC`; it agrees
  there only because that machine happens to be set to the configured zone.
  The SQL now offsets by the configured amount and `localtime` is gone.
* **The third twin.** `paid_label()` matched on provider id alone, while
  `paid()` and `is_paid_row()` — its two counterparts — also match on the model.
  One provider id can carry both a paid slot and a free key, so a free session
  got the paid provider's label. Latent rather than live: both call sites are
  already filtered to paid rows, but the function's own signature invites the
  mistake.
* **Zero rendered as nothing.** `esc()` was `str(s or "")`, so `0`, `0.0` and
  `False` came out blank — a bar or tile whose value is legitimately zero showed
  an empty space. That is exactly the absent-versus-zero confusion this dashboard
  refuses to make everywhere else in its rules. Only `None` is empty now.

Tests: 54 → 57.


## v0.6.0 — 2026-08-30

A second sweep, over classes the first one did not cover. Four found, each with a
test that fails on v0.5.1 — and two of them were defects in the containment work
of v0.4.0 itself.

* **A bad byte stopped everything.** `UnicodeDecodeError` is a `ValueError`, so
  every `except OSError` around a `read_text(encoding="utf-8")` let it through.
  The files this reads are written by the agent, and a killed writer leaves a
  truncated multibyte sequence — one such byte in `memories/MEMORY.md` produced a
  build with **zero pages**, and a traceback in a log nobody reads. Agent-written
  files now go through `read_text_safe()`, which decodes leniently: a replacement
  character in one label beats a dashboard frozen on yesterday.
* **The build lock leaked on failure.** `_BuildLock` was a context manager driven
  by hand-written `__enter__`/`__exit__`, so any exception left the lock file
  behind and blocked every build for the next fifteen minutes. It is a `with`
  block now.
* **Containment covered five call sites out of thirty.** The v0.4.0 promise that a
  failing section costs only itself was true for `events`, `security`, `usage`,
  `cron` and `connectors` — and false for the KPI queries, the memory probe, the
  history CSV, the routing banner, every host probe and all four view builders.
  All of them are contained now; a failing probe renders as `—`.
* **The Python and SQL twins disagreed, but only on Linux.** `is_paid_row()` is the
  single-row twin of the `paid()` SQL. SQLite `LIKE` folds ASCII case; Python's
  `fnmatch` folds case only where the filesystem does — so the two agreed on the
  developer's Windows machine and disagreed on the Linux server, where a model
  name like `Gemini-3.0` would be paid in the cost card and unpaid in the routing
  banner, on the same page. The Python side now matches SQL semantics explicitly.
* Also: `validate()` covered two numeric settings out of nine; the other seven
  (subscription price, weekly budget, reference tariffs, cost freshness, memory
  limits) are checked now, and `Config.number()` makes the read path fall back
  instead of raising.

Tests: 48 → 54.


## v0.5.1 — 2026-08-30

A sweep prompted by the two outside PRs: both had found a place where an earlier
fix of mine had landed in one call site and not its siblings. So each class of bug
fixed in v0.4.0 and v0.5.0 was grepped across the whole repository. Five more
instances turned up, each now covered by a test that fails on v0.5.0.

* **Shared temp names** — `gen_config` still wrote its cached page through
  `<cache>.tmp`. The sixth writer; the other five were fixed in v0.4.0 and v0.5.0.
* **SQL literals from config** — the primary-provider card built
  `billing_provider='{pid}'` by hand while every other fragment goes through the
  quoting helper (now public as `sql_str`). An apostrophe in a provider id produced
  broken SQL and, since v0.4.0 contains section failures, a silently missing card.
* **Validated on save, not on read** — `tz()` still raised on an offset that
  `validate()` rejects, and `dashboard.json` is a file the README tells you to edit
  by hand. It falls back to UTC now; validation stays the loud path.
* **The activity rule** — per-job cron telemetry counted sessions that never called
  a model, and expressed the rule as a hand-typed copy of `active()` elsewhere.
* **Escaping in the redirect script** — the language map sat unescaped in the same
  expression as the value escaped in v0.4.0, and `i18n.languages` was checked for
  length rather than charset, so `a"b` and `../x` passed. A language code becomes
  both a JS object key and a filename; the charset check makes both safe by
  construction.

Also verified, and left alone because it was already correct: every string that
originates in the agent rather than in the engine — chat titles, job names,
`last_error`, model and source names, tool names, log lines, the git commit
subject — is escaped. A build with markup injected into all of them produces no
raw payload in either page.

Tests: 43 → 48.


## v0.5.0 — 2026-08-30

First outside contributions, from **@jedi108** (Vadim Tsurkov).

**Security (#1).** The settings POST handler took `lang` from the form body and put it
straight into `set_lang()` and into the `Location` header, so a decoded CRLF was HTTP
response-header injection. The v0.4.0 whitelist had only covered the GET/cookie path.
The language is now validated on both paths and the redirect is built with `urlencode`.
The same PR added a Content-Security-Policy and `X-Content-Type-Options`/`Referrer-Policy`
to settings responses, `hmac.compare_digest` for the CSRF check, `HttpOnly`/`Secure` on
the language cookie, `Content-Length` validation, and IPv6-correct same-host matching.

**Robustness (from #2, reworked).** The unique-temp-file fix that v0.4.0 applied to
`build.py` was missing from every other writer — `settings._atomic`, the CSV upload,
`history._write` and both collector caches all still derived the temp name from the
target. They share one `common.atomic_write()` now. Subprocesses we spawn no longer
inherit the agent's credentials: `child_environment()` strips anything credential-shaped
while keeping what a host needs to function (trust store, proxy, locale, and the Windows
variables without which a subprocess cannot start at all). Provider HTTP errors log the
parsed `error.message` instead of a raw network-controlled body.

Not adopted from #2: confining `out_dir` inside the Hermes home (a webroot never is —
it stops the build on every documented deployment) and a hardcoded `HOME`. Both are now
guarded by tests.

Tests: 32 → 43.


## v0.4.0 — 2026-08-16

A review round; every item below has a test that fails on the previous release.

**Security.** `?lang=` on the settings server was reflected into `<html lang>`, into hidden
form fields and into a `Set-Cookie` header without validation — reflected XSS against an
already-authenticated admin, which basic-auth does nothing to stop. The language is now
accepted only if it is one of `i18n.languages`, and it is escaped at the renderer as well
(attribute and JS-literal contexts).

**Correctness.**

* The Cost API was called with `limit=32`; daily buckets cap at **31**, so the request was a
  400 that the collector swallowed — leaving the card silently on an old CSV or an estimate.
  Legal page size, `has_more`/`next_page` followed, and the reason printed to stderr.
* `timezone.offset_hours: 24` passed validation and then crashed the build in
  `datetime.timezone()`; an uncompilable `usage.stt_log_regex` or `security.tirith_regex` did
  the same at `re.compile`. All three are rejected at save time now.
* Sessions where the model was never called could reach the primary card's session count, the
  per-source breakdown and the forced-fallback count — contradicting the first honesty rule in
  this README. All three require `api_call_count > 0` now. The "deliberate paid runs" KPI
  counted every non-forced source while calling them CLI runs; it is now an explicit
  `deliberate_paid()` condition with an honest label.

**Robustness.**

* Concurrent builds shared one temp file per page (`index.html.tmp`), so cron and a manual
  rebuild could fail to publish or publish a half-written page. Temp files are unique per
  write, a lock file in the output directory keeps a second build out, and the rename retries
  briefly (Windows refuses to replace a file a reader holds).
* A raising section used to abort the whole build. Each generator is wrapped now: the section
  is dropped, the reason goes to stderr, the rest of the page is published.
* The Automation view vanished entirely when every cron job was interval-based, taking the
  economics, billing tiers and per-job telemetry with it. Only the day axis is skipped now.
* The settings page wrote uploaded cost CSVs to a path derived from `HERMES_DASHBOARD_COST_CSV`
  while the collector read `HERMES_DASHBOARD_ANTHROPIC_COST_CSV`. One name, the documented one.

**Privacy.** The pages claimed to make no external calls while loading Google Fonts on every
view. The claim is corrected and `views.web_fonts: false` now removes the link entirely,
falling back to a system font stack — with the trade-off spelled out on the settings page.


## v0.3.0 — 2026-08-16

* **Favicon.** Pages and the settings page carry a browser-tab icon, inlined as a `data:`
  URI so both serving contexts show it without an extra request. Configurable through
  `agent.favicon` (and from the settings form); an empty value or a missing file renders
  no `<link>` rather than a broken one. The bundled default is the Hermes Agent mark
  (MIT, © 2025 Nous Research — `assets/NOTICE`).


## v0.2.1 — 2026-08-16

Fresh-install pass: cloned the repo next to an empty `HERMES_HOME`, applied the example
files verbatim and built.

* **Fixed: a missing `paths.venv_python` crashed the whole build** (`FileNotFoundError`
  from the quota collector) instead of skipping the collector. Both collectors are now
  fail-open with a line on stderr; covered by a test.
* **`budgets.env` is now read by the engine itself.** Previously only a wrapper that
  `source`d it made the file matter, and the settings-page help claimed otherwise. The
  build loads it into the environment (exported variables win); `CODEX_WEEKLY_INPUT_BUDGET`
  and `CODEX_SUB_USD_MO` fill a `0` in `dashboard.json`, `HERMES_DASHBOARD_QUOTA_ALERT_PCT`
  reaches the quota collector. Help texts and the example file say exactly that.
* The Cost view no longer claims "tariffs from budgets.env" — they come from `dashboard.json`.
* `examples/config-descriptions.en.json` — the format of the hand-written prose layer of
  the Config view, referenced from `dashboard.example.json`.
* README: per-feature prerequisites table (which parts need the agent's venv, the
  checkout, git, an admin key or a CSV), environment-variable reference, Linux-host note.
* Removed one private environment-variable name left in the Anthropic collector.


## v0.2.0 — 2026-08-16

**Settings became a real view of the dashboard.** Same stylesheet, sidebar, tabs and
theme as the pages; one field per setting instead of a JSON blob.

* Schema-driven form (`hermes_dashboard/settings_schema.py`): typed fields with hints
  that explain the *consequence* of a value, repeatable rows for paid providers, chats,
  watchdogs, cron categories and tool groups, and a save button per section.
* `budgets.env` is edited key by key, each key with its unit and meaning; saving rewrites
  values only — comments, their order and unknown keys survive.
* Billing-export upload, "rebuild now" and the build log live in their own section.
* Safety: only paths declared in the schema are written, numbers are validated, both
  files are backed up before replacement, CSRF plus same-host origin on every POST.

**The engine no longer ships anyone's settings as defaults.** No assumed provider, price,
weekly budget or character limit — `providers.paid` and `providers.free` start empty and
`{}` stays a valid config. Consequences are honest: with no declared character limit the
memory tile shows `—` instead of a percentage of an invented number, and with no market
reference tariff the "covered by subscription" estimate is omitted.

**Fixed a silent translation hole.** The string extractor read only the first fragment of
concatenated `_( "…" "…" )` texts, so long help texts were "translated" under a key that
never appears at runtime while the coverage check reported success. It now walks the AST;
five untranslated paragraphs surfaced and were translated.

**The hygiene test used to be the leak.** It listed the reference installation's literals
in the public repo. It now scans for *classes* of identifiers (chat ids, key literals,
absolute home paths, private-repo names) and takes your own strings from
`HERMES_DASHBOARD_SCAN_EXTRA`.

Also: human-readable labels for billing token types, `tools/make_demo.py` to build a
dashboard from invented telemetry without an agent, and a rewritten README.

Tests: 12 → 19.

## v0.1.0 — 2026-08-16

First public release, extracted from a private family-agent dashboard.

* Static pages built by cron from the agent's own telemetry: Overview, Cost, Memory,
  Automation, Config map, capability map.
* Everything agent-specific in `dashboard.json`; the engine is stdlib-only Python.
* English keys with a Russian locale; one static file per language plus a sidebar switch.
* Honest money: billing export or Cost API while it covers the window, otherwise the core
  estimate, otherwise tariff × tokens — always labelled.
* Sessions counted only when the model was actually called; forced fallback distinguished
  from deliberate paid runs.

---

**Note on git history.** The history was reset to a single commit at v0.2.1: the first
commits carried a test that listed the reference installation's own identifiers (host
alias, handles, private-repo name) as a hardcoded deny-list — the scanner was the leak it
was meant to prevent. It was replaced in the released code by a class-based scan that
takes your strings from `HERMES_DASHBOARD_SCAN_EXTRA`, and the old objects were dropped.
The versions above document the product's evolution; only v0.2.1 is tagged.

