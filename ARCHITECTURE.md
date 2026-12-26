# How it is built

For whoever changes the code, a person or a model. What the dashboard shows and how to set it up is in the [README](README.md).

## The way of the data

```
state.db, cron/, config.yaml, memory  →  gen_*.py, one card each  →  build.py  →  HTML files  →  web server, or the frame in Hermes
        read only                         numbers, then HTML        one page a language
```

A build is one process that reads, writes the pages and ends. Nothing runs between builds except the settings page of a separate installation.
Python 3.9 and its standard library, no packages.

There are two ways to run it, from the same engine:

| | Separate installation | Plugin of Hermes |
|---|---|---|
| Started by | cron of the owner, `bin/hermes-agent-dashboard` | `plugin/dashboard/plugin_api.py`, when the page is opened |
| Settings | `dashboard.json`, the settings page | `embedded.py`, and a `dashboard.json` in the folder of the plugin |
| Writes to | `paths.out_dir`, `cache/` | only the folder Hermes gives the plugin |
| Languages in a build | all in `i18n.languages` | the one Hermes is in; pages of the others are removed |
| Around the page | its own menu and switches | title, tabs and scrolling drawn by `plugin/desktop/plugin.js` |

In the code the second one is `cfg.data` being set. `tools/build_plugin.py` makes the tree of the plugin; the modules in `NOT_IN_PLUGIN` are not in it, so nothing
else may import them without a check.

## Which file for what

- `build.py`: the order of a build and the sections of the page. `render.py`: the frame of the page, menu, scripts.
- `config.py`: `dashboard.json` and its defaults. `settings.py`, `settings_schema.py`: the form that edits it.
- `common.py`: paths, time, the database, and **who paid**: `primary_cond()`, `paid()`, `free_cond()`, `fallback()` are the only place where a request
  is called the main model, a paid reserve or free. A card that counts by itself will disagree with the one beside it.
- `gen_<name>.py`: one card or section. `usage_history.py`, `quota_history.py`, `history.py`: what is kept after Hermes deletes it.
- `provider_status.py`, `gen_memory_map.py`: the only questions to the command `hermes`.
- `i18n.py`, `locales/*.json`: the English text is the key; `Style` is what a language does with numbers, dates, plurals and marks.
- `assets/`: the styles and scripts, put into the page by the build.

## Borders that must hold

1. **Read only.** `state.db` is opened with `connect_ro()`, other databases with `?mode=ro`. Nothing of the agent is ever written.
2. **No files with keys.** `.env` and `auth.json` are not opened. The state of keys is what `hermes auth list` prints.
3. **What is not known is "—"**, not zero, and an estimate is called one. A reader that fails returns "not known", and the card says so.
4. **A section fails alone.** Every one is called through `_safe()` in `build.py`; with `detail=False` where an error could quote private text.
5. **Data is text.** Everything from outside goes through `esc()`, values in SQL through parameters or `sql_str()`.
6. **The page of the plugin sends nothing** and runs only scripts with the word of its build (`cfg.nonce`).
7. **No private strings in the repository.** The demo and the tests are made up; the hygiene test looks for the rest.

## To add a card

1. Read and count in `gen_<name>.py`, in a function without HTML; draw in another one.
2. Call it in `build.py` through `_safe()`.
3. Every text through `_()`, then `python tools/extract_strings.py all` and the eight files in `locales/`.
4. Data for it in `tools/make_demo.py`: `python tools/make_demo.py demo` shows it without an agent.
5. A test of what the reader should see, also with no data, with an old `state.db` and in Arabic, where the page is mirrored.
6. A field Hermes writes and nobody read before: also in `contract/`, which runs against the real Hermes.

Tests: `python -m unittest discover -s tests`. `main` takes changes by pull requests with green checks, releases too.
