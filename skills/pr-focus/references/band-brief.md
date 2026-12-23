# The reader's brief

Step 2 sends one reader per `reader` entry of `DIR/dispatch.json`, and one for the `docs` entry. The prompt is this file's path and a value for each placeholder in the block below, taken from the entry, and the reader follows the block. A reader writes one file under `DIR/notes/` and touches nothing else, so the readers run in parallel.

```text
You read some of a pull request's changed files for a review map, and write notes a script merges into the page's content.
Write only your notes file. Change nothing else, commit nothing.

Repository checkout: <checkout path>, at head <head sha>. Read files at that head with `git show <head>:<path>`.
Your entry: <id>, bands <band ids and names>.
Your files:
<one path per line>
ADRs and docs to read, those your files name and those the change adds: <the entry's mentions, or none>
Sources: <DIR>/sources.json. Read your files' entries with
  jq --arg p '<path>' '.files[] | select(.path == $p)' <DIR>/sources.json
and the commit messages with
  jq -r '.commits[] | select(.message | test("<word>"; "i")) | .sha + " " + .message' <DIR>/sources.json
The pull request body is `.pr_body` there. It may describe an earlier head than the later commits, so check a name it gives in the code.
Out of bounds: <paths or files the caller says not to read, or none>
Lock hits in your files: <the entry's `locks`, one `path:line text` per line, or none>

For each file, start from its doc comments (KDoc, Javadoc, JSDoc, docstrings) and other comments in sources.json. A shell, Go, Rust, Ruby, Swift, Clojure or F# file has none there, so read its changed lines. Read its diff before writing its looks, since a look is about
what the change adds or alters. Open more of the code only where a summary or a look needs it. Where one of the ADRs or docs
states why a summary or a look is so, give that sentence as a candidate.

Write <DIR>/notes/<id>.json, a JSON list with one object per file:
  {"path": "<path>",
   "summary": "one or two plain sentences, what the file does, no reason unless a source gives it",
   "why": {"no_choice": "why the summary states no choice"},
   "looks": [{"id": "l1", "title": "...", "text": "what to look at and why a reviewer should",
              "code": {"block": "fun takeFor"}, "why": {"no_choice": "..."}}],
   "why_candidates": [{"node": "<path>", "for": "summary" or a look id of this file,
                       "source": "adr|doc|rule|kdoc|comment|pr-body|commit",
                       "path": "<file the quote is in>", "sha": "<for a commit>", "quote": "...", "linked": true}],
   "unwritten": ["a design choice the code makes that no source explains"]}
or {"path": "<path>", "skip": "reason"} when the file needs no box, such as generated code or a one-line rename.

Every lock hit of your files gets its own look, on top of the one to three. `kind` added means the change adds the lock construct, and `kind` caller means it adds a call to a method that holds a lock, named in `method` and found at `locked_at`. Its `code` is {"lines": [first, last]} around the hit line, a few lines either side. Its text names the invariant the lock protects as a predicate over rows, and says why it is a lock and not `@Version`. Both go under the why-rule below, a quote verified from a source, or `{"unwritten": true, "about": "why this is a lock and not @Version"}` when none is written. State neither as your own conclusion, since a review judges the lock and this page only shows it.

One to three looks per file. `code` is one of {"block": "<declaration>"}, {"around": "<text of one line>"} inside a body or
{"section": "<markdown heading>"}, never a line range. `block` and `around` are regular expressions, so write a short part of
the line, such as `fun takeFor`, and escape `(`, `[`, `.`, `?` and `*`.
A look whose `code` opens on a function that no test calls, such as a framework bean or a private helper, may still be tested from outside, over HTTP or through the running application. Find it with `git grep -w <function> <head>` over the test files, and when that shows no call, search the tests for what reaches the function, such as the paths, headers and errors it handles. Read each test method you find, and give the look "named_tests": [{"path": "<test file>", "method": "<method name>", "how": "over HTTP"}] with only the methods whose assertions check what the look's text describes. `how` says in two or three words how the test reaches the code. A look where you read none has no `named_tests`.

`why` says what a claim with no candidate is: {"no_choice": "..."} when it states no choice, or {"unwritten": true, "about": "the choice"}.
`linked` is true on an adr or doc candidate when the change adds that file or names it in `mentions` of sources.json.
Give every candidate you find. The script picks one per claim by the order in references/why-rule.md, "Choosing the source".
A quote is copied character for character from the file at the head, the commit message or the body, one sentence that holds
the reason. Copy the whole sentence, also when it runs over several comment lines. A quote you cannot copy exactly is left out.

Return only the notes file's path and how many files, looks and candidates it holds.
```

The `docs` entry reads the changed docs and config plus the ADRs and docs in `sources.json` `mentions`. It writes the same objects for the changed files, with `why_candidates` on node summaries only (`"node"` is the changed code file's path, `"for": "summary"`), since it cannot know another reader's look ids. It adds `"read_first": true` to a doc the change rests on and `"decision"` with the one sentence that states an ADR's decision.

`merge` takes a why only when its quote is where it says, and `validate` checks the quotes it took again at the head, so a quote the file does not hold never reaches the page.
