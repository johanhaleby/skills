# The content file

`DIR/content.json` holds what you write. `pr_focus.py validate` checks every field below against `facts.json` and the files at the head, and `content.skeleton.json` lists every changed file as a node with each field set to `TODO`. A leftover `TODO` is an error.

## Top level

| Key | Holds |
| --- | --- |
| `title` | The page heading, such as `Reading map for widget-service PR 106`. |
| `page_title` | Optional. The browser tab title, two to four words. Defaults to `<repository> #N` without a `-service` suffix, such as `shop #2434` or `widget #106`. |
| `architecture` | `{style, source}`. `style` is `hexagonal`, `layered`, `feature-folders` or `unstructured`. `source` is a `why` that names where the project writes its layers down: a rule file, an ADR or a doc. `{unwritten: true}` is allowed when none exists, and an `unstructured` project needs no source. |
| `executive_summary` | `{heading, paragraphs}`, with plain strings. Two to seven paragraphs. |
| `stories_intro` | Optional. Added after the fixed text that explains how to read a story. |
| `stories` | A list of `{spec or svg, where}`. See `stories.md`. Empty only when `stories_skipped` holds the reason there is none. |
| `read_first` | Node ids of the ADR or doc the change rests on, shown as the "Background reading" row. Not skim nodes. |
| `reading` | Every node that is not `skim`, once each, in the order to read them, starting with `read_first`. |
| `skim` | `{items}`, a list of sentences for "Changes to skim". |
| `skipped` | `[{path, reason}]` for a changed file without a box. Every changed non-test file has a node or an entry here, and so does every changed test file when no other code changed. See "Small changes" below. |
| `nodes` | One box per changed non-test file, and per changed test file when no other code changed. |
| `stored_data` | `{finding id: why}`, for the findings under `stored_data` in `facts.json`. See "Stored data" below. |
| `tests` | Written by `merge` from `DIR/notes/tests.json`, a list of `{id, path, lines, title, text, convention}`. `tests-brief.md` has the fields. Edit the prose only after the last `merge`. |

## Stored data

When the change alters how data is stored, `facts.json` holds a finding per change, with an `id`, a `level`, a `reason`, `before`, `after` and the lines as `evidence`. The page shows them in a "Stored data" section after the executive summary. Every `breaking` finding needs a why that says why the change is safe or deliberate, such as a migration the PR runs first or a deploy order. `check` and `compatible` findings show without one and may carry one.

The why has the forms of `why-rule.md`, a source with its quote or `{unwritten: true, about}`. `no_choice` is an error here. The skeleton lists every breaking finding with a `TODO`.

## A node

| Key | Holds |
| --- | --- |
| `id` | Lower-case letters and digits, starting with a letter. Used in `[[id]]` links and the page's `#id` anchors. |
| `path` | The changed file. One node per path. |
| `anchor` | Optional. A fragment such as `#L10-L40` added to the link to the file. |
| `title` | Optional. The box title. Defaults to the file name without its extension for code, `ADR 14` for an ADR, and the file name for any other doc or config. |
| `summary` | What the file or its class does, in plain words. |
| `why` | One why or a list of them for the reason the summary states. See `why-rule.md`. |
| `important` | `true` for the big boxes. At least one, and more than four draws a warning. |
| `skim` | `true` for a small file. It gets a small box and no reading number. |
| `tag` | Optional. A short label on the box, such as `rules` or `caller`. |
| `looks` | At least one look. |

## A look

| Key | Holds |
| --- | --- |
| `title`, `text` | What to look at and why it needs a reviewer's eye. |
| `why` | The reason the text states, or `no_choice`. |
| `code` | An excerpt selector. Exactly one of `lines: [s, e]`, `block: regex` (with optional `to`), `around: regex` (with `before` and `after`, cut at the ends of the file), `section: heading` (the heading's text, with or without its hashes, and optional `last`) or `whole: true`. A `path` key reads another file than the node's. |
| `callers` | Optional. Without it the page lists who calls the function the excerpt opens with, up to the endpoint, listener or job where the call starts, and leaves the list out when the name is so common that it leads to more than 40 call sites. A symbol name, or `{symbol, receiver}` with a regex for the receiver when several classes declare the name, asks for that function's callers whatever their number. "Called from" is what shows a reviewer where the changed code runs, so keep it on every excerpt that opens on a function, private helpers and functions passed as values included. `false` leaves the list out, for an excerpt that opens on a type, a field or a comment, or for a list you saw in the built drawer and found wrong, and the report says which. `validate` warns on `false` over a function. `false` also leaves the scan's "Tested by" rows out, and `{symbol, receiver}` applies the receiver to the tests of that function. |
| `named_tests` | Optional. Tests that check this code without calling it by name, as `{path, method, line, how}`: a Kotlin, Java or Python test file at the head and one of its test methods. `line`, the `fun` or `def` line, picks one of several methods with that name. `how` is two or three words such as `over HTTP`. "Tested by" lists them first, as "named by the reader", with or without a scan. Name only a method you have read that checks what the look's text describes. |

## Lock looks

When `facts.json` holds `locks.hits`, each hit is a changed line that adds a lock construct (`kind` added) or a call to a method that holds a lock (`kind` caller). The node of its file needs a look whose `code` covers the hit's line, and `validate` reports an error for each hit left uncovered. The skeleton adds a one-line look per hit. The look's text says what the lock protects as a predicate over rows, and why it is a lock and not `@Version`. Both have a `why` under `why-rule.md`, a quote from a source or `{unwritten: true, about}`. The look states no verdict.

```json
{"title": "Lock on the open orders of an account", "code": {"lines": [41, 47]},
 "text": "The lock keeps the sum of open orders of one account under its credit limit. Two orders on one account write different rows, so a version on one order cannot stop both.",
 "why": {"unwritten": true, "about": "why the limit is a lock and not a version on the account"}}
```

`facts.json` also holds `cycles` and `diagrams`. The page draws them from the facts and `content.json` has nothing to add for them.


## Markup in text

Text fields take `` `code` ``, `[[id]]` and `[[id|words]]`. A code span equal to a node title, or to `Title.member`, links to that node's drawer. Anything else is plain text.

## Small changes

A small change to code that another changed class uses, or that uses one, is a `skim` node, such as a one-line addition to `ApiLinks` or a new field on `OrderLog`. Its small box keeps its arrows on the map, and one look with a `lines` excerpt shows the change. A file with nothing for a reviewer to read is a `skipped` entry: a deleted file, generated code, a build file, a version bump. A file moved or renamed with no other change is a `skipped` entry whose reason names the commit that moved it.

A changed rule file, such as `AGENTS.md`, `CLAUDE.md` or a lint config, is a doc node when the change adds a rule the code in this PR follows, and a `skipped` entry otherwise.

## Choosing excerpts

Prefer `block` or `lines` over `whole` for a class with more than 60 lines. The excerpt should hold what the look text points at, and the GitHub link under it opens the same lines. For a markdown file use `section`.

The page marks the lines the PR changed inside every excerpt by itself, so no field asks for it. An excerpt of a file the PR adds is labelled "New file" and carries no marks. Pick an excerpt for what the look text points at, and let the marks show the reviewer which of its lines are new.
