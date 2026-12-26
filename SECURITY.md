# Security

The dashboard reads the private data of an agent: its conversations are counted, its memory may be shown. A hole here matters.

**Please report it in private**: [Security → Report a vulnerability](https://github.com/itpartypattaya/hermes-agent-dashboard/security/advisories/new)
on GitHub, not in an open issue. Say which version, how to repeat it and what one gets by it. Made-up data is enough; do not send pages or files of your
own agent. This is the project of one person: expect an answer within a week, not within an hour. Fixes go into the latest release only.

What counts as a hole, for example:

- text of a conversation, a key, a password or an id on a page or in a log that says it has none;
- a forgotten fact, or a memory map that was switched off, that is still on a page after the next build;
- a page or the data in it that runs a script, or sends anything anywhere;
- the settings page writing outside its own files, or obeying a request of another site;
- a build that starts something other than what the README lists.

What the pages show on purpose, and who can open them, is described in the README:
[the plugin inside Hermes](plugin/README.md#what-it-reads-runs-sends-and-keeps), [a separate installation](README.md#deployment-notes).
A separate installation has no login of its own: the password is that of your web server.
