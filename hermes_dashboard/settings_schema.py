"""Declarative schema of the settings form: one field per metric.

The settings page is generated from this schema, and the POST handler applies
only what the schema declares — an unknown form field is ignored, so a stray
name in the browser can never inject a key into dashboard.json.

Field kinds
  text      — one line
  number    — float (money, tariffs)
  int       — whole number (tokens, hours, days)
  date      — YYYY-MM-DD
  bool      — checkbox (a hidden "0" precedes it, so unchecking is a real value)
  select    — fixed options
  i18n      — one input per configured language → {"en": …, "ru": …}
  i18n_lines— one textarea per language, one item per line → {"en": [...], …}
  csv       — comma-separated line → list of strings
  map       — key/value rows → {"key": "value"}
  objects   — repeatable rows of sub-fields → [{...}, ...]
  prices, language, languages, zone, chats — one setting each, see settings.py

`help` explains the consequence of the value, not its name: the point of the
page is that someone can fill it in without reading the source.
"""
from __future__ import annotations

# ── sub-field sets for repeatable rows ──────────────────────────────────

PEOPLE_FIELDS = [
    {"key": "label", "kind": "text", "label": "Name", "primary": True, "width": "1fr"},
    {"key": "handle", "kind": "text", "label": "Handle", "width": "1fr"},
]

PAID_FIELDS = [
    {"key": "id", "kind": "text", "label": "billing_provider", "primary": True, "width": "1.1fr",
     "placeholder": "anthropic"},
    {"key": "label", "kind": "text", "label": "Shown as", "width": "1.2fr", "placeholder": "Claude Sonnet"},
    {"key": "in_per_m", "kind": "number", "label": "$/1M in", "width": ".7fr"},
    {"key": "out_per_m", "kind": "number", "label": "$/1M out", "width": ".7fr"},
    {"key": "model_like", "kind": "text", "label": "model LIKE", "width": ".9fr", "placeholder": "gemini-%"},
    {"key": "exclude_models", "kind": "csv", "label": "except models", "width": "1fr"},
    {"key": "cost_cache", "kind": "text", "label": "billing cache", "width": "1.1fr",
     "placeholder": "cache/<provider>_cost.json"},
    {"key": "rank", "kind": "int", "label": "rank", "width": ".5fr"},
]

# how a provider is paid for → which of the amounts are asked and kept
PAY_WAYS = [("tokens", "By tokens"), ("plan", "Subscription"), ("both", "Subscription and tokens"), ("free", "Free key")]

FREE_FIELDS = [
    {"key": "id", "kind": "text", "label": "billing_provider", "primary": True, "width": "1fr"},
    {"key": "model", "kind": "text", "label": "model", "width": "1.2fr"},
    {"key": "label", "kind": "text", "label": "Shown as", "width": "1.2fr"},
]

WATCHDOG_FIELDS = [
    {"key": "id", "kind": "text", "label": "cron job id", "primary": True, "width": "1fr", "list": "jobs"},
    {"key": "label", "kind": "i18n", "label": "Tile title", "width": "1.4fr"},
    {"key": "schedule", "kind": "i18n", "label": "Schedule caption", "width": "1.2fr"},
]

CATEGORY_FIELDS = [
    {"key": "key", "kind": "text", "label": "id", "primary": True, "width": ".7fr"},
    {"key": "keywords", "kind": "csv", "label": "Keywords in the job name", "width": "1.6fr"},
    {"key": "class", "kind": "select", "label": "Colour", "width": ".8fr",
     "options": [("lime", "lime"), ("cy", "cyan"), ("am", "amber"), ("n", "neutral")]},
    {"key": "legend", "kind": "i18n", "label": "Legend", "width": "1.4fr"},
]

SYSJOB_FIELDS = [
    {"key": "match", "kind": "text", "label": "Substring of the crontab command", "primary": True, "width": "1.2fr"},
    {"key": "label", "kind": "i18n", "label": "Shown as", "width": "1.4fr"},
]

TOOLGROUP_FIELDS = [
    {"key": "prefix", "kind": "text", "label": "tool_name prefix", "primary": True, "width": "1.2fr"},
    {"key": "label", "kind": "text", "label": "Collapse into", "width": "1.2fr"},
]

# ── the form itself ─────────────────────────────────────────────────────
# section: {id, title, cards: [{id, title, intro?, fields: [...]}]}; a card is one line of the page that opens.
# What dashboard.json can hold and this list does not name (paths, file names, patterns: see config.DEFAULTS) is set
# in the file on the server, and a save from the page leaves it as it is.

SCHEMA = [
    {"id": "money", "title": "Money", "cards": [
        {"id": "pay", "title": "Main model", "fields": [
            {"path": "providers.primary.billing", "kind": "select", "label": "How you pay for the main model",
             "options": [("", "by the records of Hermes"), ("subscription", "Subscription, a fixed price"),
                         ("usage", "By tokens, for what is used"), ("free", "Free key or my own server")],
             "help": "Hermes knows by itself only about a Codex subscription. Any other subscription and a free "
                     "key look like ordinary paid use to it: choose here."},
            {"path": "providers.primary.subscription_usd_month", "kind": "number", "label": "Subscription price",
             "unit": "$/month", "help": "Added to the 30-day total on the Cost tab."},
            {"path": "providers.primary.subscription_since", "kind": "date", "label": "Subscribed since",
             "help": "The day of the first payment. From it the Cost tab counts what the subscription has cost over all time; "
                     "empty: it is left out of that total."},
        ]},
        {"id": "prices", "title": "Prices of models", "intro":
            "Only for what Hermes has no price for, and for keys that cost nothing: it cannot tell a free key from a paid one. "
            "For an endpoint of your own put its host instead of the provider, for example api.siliconflow.cn.",
         "fields": [
             {"path": "providers.prices", "kind": "prices", "label": "Providers", "add_label": "Add provider"},
             {"path": "providers.cny_per_usd", "kind": "number", "label": "Yuan in one dollar", "cls": "cny",
              "help": "The page counts in dollars. Without the rate prices in ¥ are treated as unknown."},
         ]},
    ]},
    {"id": "names", "title": "Name, language, time", "cards": [
        {"id": "name", "title": "Agent name", "fields": [
            {"path": "agent.name", "kind": "text", "label": "Name", "help": "In the menu and in the title of the browser tab."},
            {"path": "agent.glyph", "kind": "text", "label": "Sign", "narrow": True, "help": "One character or emoji."},
            {"path": "agent.host_label", "kind": "text", "label": "Line under the name"},
        ]},
        {"id": "lang", "title": "Languages", "fields": [
            {"path": "i18n.default", "kind": "language", "label": "Main language", "help": "The dashboard opens in it."},
            {"path": "i18n.languages", "kind": "languages", "label": "Languages in the switch"},
        ]},
        {"id": "zone", "title": "Time zone", "fields": [
            {"path": "timezone", "kind": "zone", "label": "Time zone",
             "help": "The days of the charts and the times of the jobs are counted by it."},
        ]},
        {"id": "chats", "title": "Chat names", "fields": [
            {"path": "chats.names", "kind": "chats", "label": "Chats",
             "help": "On the left is the name from the messenger. Write your own if it says little; an empty field leaves it as it is."},
        ]},
    ]},
    {"id": "shown", "title": "What to show", "cards": [
        {"id": "tabs", "title": "Tabs", "fields": [
            {"path": "views.connectors", "kind": "bool", "label": "Capability map",
             "help": "What the agent can do: skills, connections, channels."},
            {"path": "views.memory_map", "kind": "bool", "label": "Memory map", "needs": "memory_map.plugin_dir",
             "help": "Every fact the agent keeps. Anyone with the password of the dashboard sees them."},
            {"path": "views.config_map", "kind": "bool", "label": "Config", "needs": "paths.venv_python",
             "help": "All settings of Hermes and what differs from the defaults."},
        ]},
        {"id": "fonts", "title": "Fonts", "fields": [
            {"path": "views.web_fonts", "kind": "bool", "label": "Fonts from Google",
             "help": "Google sees your IP and the time each time a page is opened. Off: the fonts of your system, and nothing "
                     "leaves your server."},
        ]},
    ]},
    {"id": "rare", "title": "For experts", "cards": [
        {"id": "reserves", "title": "Reserve models", "intro":
            "The chain is read from fallback_providers of config.yaml and priced by Hermes. A list written here replaces it "
            "as a whole, so name every reserve and keep it up to date yourself.",
         "fields": [
             {"path": "providers.paid", "kind": "objects", "label": "Paid providers", "item": PAID_FIELDS,
              "add_label": "Add provider"},
             {"path": "providers.free", "kind": "objects", "label": "Free tiers", "item": FREE_FIELDS,
              "add_label": "Add free tier"},
             {"path": "providers.fallback_sources", "kind": "csv", "label": "Where a paid answer means a failure",
              "help": "Values of sessions.source. A paid answer there means that the main model was down; a run you started "
                      "on a paid key yourself is not an incident. Empty: every messenger and scheduled job."},
         ]},
        {"id": "estimate", "title": "Counting the money", "note": "scale of the week, tariff for comparison", "fields": [
            {"path": "providers.primary.id", "kind": "text", "label": "Provider of the main model",
             "help": "Exact value of sessions.billing_provider. Empty: the provider of config.yaml."},
            {"path": "providers.primary.label", "kind": "text", "label": "Shown as"},
            {"path": "providers.primary.weekly_input_budget", "kind": "int", "label": "Weekly input reference",
             "unit": "tokens", "help": "Only the scale for the progress bar (25000000 = 25M). Not a limit; empty hides the bar."},
            {"path": "providers.primary.ref_in_per_m", "kind": "number", "label": "Market reference, input",
             "unit": "$/1M", "help": "On a subscription: the tariff of a comparable model, only to answer what this traffic would "
                                     "have cost. Paid by tokens: the tariff of the model itself, for what Hermes has no price for."},
            {"path": "providers.primary.ref_out_per_m", "kind": "number", "label": "Market reference, output", "unit": "$/1M"},
        ]},
        {"id": "header", "title": "Texts of the Overview", "note": "line above the title, intro, people, footer", "fields": [
            {"path": "agent.tagline", "kind": "i18n", "label": "Line above the title"},
            {"path": "agent.description", "kind": "i18n", "label": "Overview intro", "textarea": True},
            {"path": "agent.people", "kind": "objects", "label": "People", "item": PEOPLE_FIELDS, "add_label": "Add person",
             "help": "Whom the agent serves, under the title. Only decoration."},
            {"path": "agent.config_repo_label", "kind": "text", "label": "Footer line"},
        ]},
        {"id": "cron", "title": "Scheduled jobs", "note": "watchdog tiles, categories, names", "fields": [
            {"path": "cron.watchdogs", "kind": "objects", "label": "Watchdog tiles", "item": WATCHDOG_FIELDS,
             "add_label": "Add watchdog", "help": "Failed and overdue jobs are named without this, in “Needs attention”."},
            {"path": "cron.dream_job_id", "kind": "text", "list": "jobs", "label": "Nightly consolidation job",
             "help": "Its successful run is the one green line in the event feed."},
            {"path": "cron.name_strip_prefixes", "kind": "csv", "label": "Owner prefixes to strip",
             "help": "Cut from the beginning of job names so the timeline is readable."},
            {"path": "cron.categories", "kind": "objects", "label": "Timeline categories",
             "item": CATEGORY_FIELDS, "add_label": "Add category"},
            {"path": "cron.system_jobs", "kind": "objects", "label": "System crontab lines to plot",
             "item": SYSJOB_FIELDS, "add_label": "Add line"},
        ]},
        {"id": "labels", "title": "Captions", "note": "sources of requests, groups of tools", "fields": [
            {"path": "sources", "kind": "map", "label": "Session sources", "key_label": "source",
             "val_label": "Caption", "add_label": "Add source"},
            {"path": "usage.tool_groups", "kind": "objects", "label": "Tool groups",
             "item": TOOLGROUP_FIELDS, "add_label": "Add group"},
        ]},
        {"id": "security", "title": "Security section", "note": "rules file, evals, texts of the cards", "intro":
            "Without a rules file and an evals file the whole section disappears instead of showing zeros.",
         "fields": [
             {"path": "security.shield_file", "kind": "text", "label": "Rules file",
              "help": "Its last git change date becomes the card's badge."},
             {"path": "security.shield_bullets", "kind": "i18n_lines", "label": "Rules card bullets",
              "help": "One bullet per line. Simple HTML like <b> is allowed."},
             {"path": "security.evals_path", "kind": "text", "label": "Evals file",
              "help": "JSON with an «evals» list; its length becomes the scenario count."},
             {"path": "security.evals_bullets", "kind": "i18n_lines", "label": "Evals card bullets"},
         ]},
        {"id": "skills", "title": "Skills and memory", "note": "whose skills are shown, nightly review on the map", "fields": [
            {"path": "connectors.skills_from_gitignore", "kind": "bool", "label": "«Our» skills from .gitignore",
             "help": "On: custom skills are the allowlist entries !/skills/<name>/. Off: every directory in skills/."},
            {"path": "memory_map.dreaming", "kind": "bool", "label": "Nightly review on the memory map",
             "help": "Its questions about this store: duplicates, «still relevant?», approvals."},
        ]},
    ]},
]

# ── budgets.env: help for known keys ────────────────────────────────────
# The file itself is free-form KEY=value; every key found gets its own field,
# and these are the ones the engine (and the usual alert cron) actually read.

BUDGET_HELP = {
    "CODEX_WEEKLY_INPUT_BUDGET": ("tokens", "Weekly input reference for your alert cron; the Cost view bar "
                                            "uses it only while providers.primary.weekly_input_budget is 0."),
    "CODEX_SUB_USD_MO": ("$/month", "Subscription price for your alert cron; the 30-day total uses it "
                                    "only while providers.primary.subscription_usd_month is 0."),
    "HERMES_DASHBOARD_QUOTA_ALERT_PCT": ("%", "The quota alert speaks up when less than this share of the "
                                              "subscription window is left."),
}
