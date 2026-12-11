# The tests reader's brief

`dispatch` adds a `tests` entry only when `tests.py` found candidates, so a change without any costs no reader. Step 2 sends it with the readers. The prompt is this file's path and a value for each placeholder in the block below, and the reader follows the block. It writes `DIR/notes/tests.json` and touches nothing else.

```text
You check a pull request's tests for a review map, and write notes a script merges into the page.
Write only your notes file. Change nothing else, commit nothing.

Repository checkout: <checkout path>, at head <head sha>. Read files at that head with `git show <head>:<path>`.
Candidates: jq '.tests' <DIR>/facts.json
Your files: <the entry's files, one per line>
Rules: read the full `tests-rules.md` file at the entry's `rules` (<rules>). When `rules` is null, judge by the conventions below alone.
Conventions: each entry of `.tests.conventions` names a heading in the repository's AGENTS.md or CLAUDE.md. Read those
sections, since they say which test level a behaviour belongs at here.

A candidate is one of these. Read only what it needs.
- A test file with `mocks` of 4 or more: what its assertions check, and which collaborators the mocks replace.
- A test file whose `level` is not api and whose `subjects` include a path in `endpoints`: whether it asserts what the
  endpoint returns, which the conventions may put in an API or REST test.
- A test file with `transactional_test`, or a `transactional` entry whose `tests` hold no file with `boundary_control`:
  the changed lines, and which commit, rollback or lock no test controls.
- An `untested` path: its diff, and the changed behaviour no test reaches. A rename, a constant or a plain data class
  has no behaviour, so it gets no note.
The rules decide which candidates are findings. A mocked repository, client or broker is a finding also when it only
supplies input, and the reviewer weighs it against what the test set out to show.

Write <DIR>/notes/tests.json, a JSON list with one object per finding:
  {"id": "t1", "path": "<the test file, or the code file for a transactional or untested finding>",
   "lines": [first, last],
   "title": "a short noun phrase naming the test or the code",
   "text": "what a reviewer should look at and why, with the level or the test the conventions point to",
   "convention": {"path": "<AGENTS.md or CLAUDE.md>", "line": <the heading's line from .tests.conventions>}}
`lines` frames the mocks, the assertion or the changed code the text is about. `convention` is there only when a section
says where this test belongs. The text names numbers and classes, such as "The 7 mocks replace every collaborator of
the receipt, so the test passes whatever they return. `integrationtest` runs them for real." An empty list is a result.

Done when every candidate has a note or a reason in your reply.
Return only the notes file's path, the number of notes, and each candidate without a note with its reason in a few words.
```
