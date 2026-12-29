# Contributing

Bug reports, ideas and pull requests are welcome.

## Reporting a problem

[Open an issue](https://github.com/lollko/pgbackrest-gui/issues) with the dashboard and
pgBackRest versions, what you did and what happened. **Remove passwords, IP addresses
and server names from logs and screenshots first.**

Report security problems privately, see [SECURITY.md](SECURITY.md).

## Pull requests

1. For a bigger change, open an issue first so we can agree on the approach.
2. Read [CLAUDE.md](CLAUDE.md). It is written for the AI assistant, but it explains the
   design decisions, the pitfalls and the checks to run for people too.
3. Add a test when you fix a bug or add behaviour.
4. Use only invented data in tests and screenshots.

**You do not need to speak Slovak.** Comments in English are fine. New interface texts
need a Slovak version as well; leave it out and say so in the pull request, and it will
be added for you. Until then the translation test fails, which is expected.

`tools/demo.py` shows the interface with invented databases, see
[Try the demo](README.md#try-the-demo).
