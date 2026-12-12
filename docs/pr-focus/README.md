# pr-focus

`pr-focus` turns a pull request into an interactive review guide. Instead of reading a diff file by file in alphabetical order, the reviewer opens one page that shows the change as a map.

## What you get

- **A layered map.** The changed files sit in bands of architecture layers, one box per file, with arrows from a file to what it uses.
- **Look closely at.** Cards on the files that need a careful read, each with the reason the code is the way it is, quoted from a source or marked as unwritten.
- **Tests to read.** The tests a reviewer should check, such as ones with heavy mocking, a test placed one level below where the repository's conventions put it, or changed code no test names.
- **Domain stories.** The stories the change touches, with the changed steps marked.
- **An executive summary.** A plain-language account of what the change does and where a mistake costs money.
- **Callers and diff marks.** Each file's drawer shows its code with the changed lines marked, and who calls it.
- **Line notes.** The reviewer can leave notes on any line and send them back to Claude as questions or change requests.

## Why it helps

You know where to start, what matters and why the code looks the way it does, so you lose less time in the diff.

## See it in use

The examples use [Occurrent PR 1560](https://github.com/johanhaleby/occurrent/pull/1560).

Hovering a class on the map shows what it uses and what uses it. Clicking opens its drawer.

![Hovering over StartupWriteAdmission on the map and opening its drawer](map-and-drawer.gif)

A Look closely at card opens the code excerpt and its callers.

![Opening the code excerpt and its callers from the Look closely at card](look-closely.gif)

The tests section explains what to read in the tests and why.

![Reading the test notes for startup replay, subscription registration and catch-up reads](tests.gif)

## Setup

`pr-focus` works in Claude Code only. It publishes the guide as a Claude artifact and sends review notes back to Claude.

Install it from the plugin marketplace:

```
/plugin marketplace add johanhaleby/skills
/plugin install pr-focus@johanhaleby-skills
```

It needs these on your `PATH`:

- `python3` 3.9 or later
- `git`
- `gh`, authenticated with `gh auth login`
- `jq`

`node` is optional. Only pr-focus's own tests use it.

It also needs the [Impeccable](https://github.com/pbakaus/impeccable) skill, which checks the finished page. Install it in Claude Code with

```
/plugin marketplace add pbakaus/impeccable
```

then open `/plugin`, choose Discover and install Impeccable. Its README lists other ways to install it.

### Check your setup

Ask Claude Code for `pr-focus doctor`. It checks `python3` 3.9 or later, `git`, `jq`, `gh` and its login, and the Impeccable skill. For each missing piece it says what it is for and gives the command that installs it. `node` and the optional read button are reported as optional. The check exits with 1 when something required is missing, so you can also run `python3 scripts/doctor.py` from the skill's folder.

## Use it

From a checkout of the repository, ask Claude Code for a review guide of a pull request:

```
Give me a review guide for PR 1560
```

Claude reads the pull request, writes the summaries and reasons, builds the page, verifies it and replies with an artifact link. The checkout is only read, and nothing is committed or checked out.

Kotlin, Java, Python, TypeScript and JavaScript files get arrows between them. Shell, Clojure, F#, Go, Rust, Ruby and Swift files get a box each without arrows.

## Review notes

Click a line number in any code excerpt to pick a line, or shift-click to pick a range, then write a note. The tray at the bottom of the page sends all notes to Claude, which answers a question in its thread or makes a requested change on the PR's branch. Outside Claude, the notes are copied as a prompt instead.
