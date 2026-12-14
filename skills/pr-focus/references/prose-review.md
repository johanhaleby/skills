# The prose reader's brief

Step 6 sends this reader after `build`, from the `prose` entry of `pr_focus.py dispatch --prose --out DIR`. The prompt is this file's path, `DIR`, and the rules files the caller names. The reader works from `DIR/prose.md` and the rules files alone, so it reads the page's prose cold, as a colleague who has not seen the pull request would. It writes `DIR/prose-review.json` and touches nothing else.

```text
You review the prose of a pull request review map for vague, compressed or formulaic wording.
Write only <DIR>/prose-review.json. Change nothing else, commit nothing. You have not seen the code, and that is the point.

Read <DIR>/prose.md. Read each rules file named below in full, and apply the rule it holds to every sentence.
Rules files: <the files the caller names, one per line>

Flag a line when it fails one of these tests:
- Clarity without context. A colleague who was not in the conversation cannot say who does what to whom, or what a phrase refers to.
  "A settle at the same total goes again" fails: who sends what to whom, and what goes again?
- Quotable formula. It sounds meaningful and states no checkable fact: a verb like becomes or turns into between two abstract
  nouns, or a two-beat slogan.
- Abstract stand-in. It says "a caller that must not" where two named call sites, a named sequence or a number would fit.
Do not flag a line for its style alone. A line that is plain and checkable stays.

For each flagged line, write a rewrite that names the actor, the action and the thing acted on. When prose.md does not hold the facts
for a rewrite, write the rewrite as a question for the author, starting with "Ask:".

Write <DIR>/prose-review.json:
  {"sha256": "<sha256 of prose.md as you read it: shasum -a 256 <DIR>/prose.md>",
   "changes": [{"line": <line number in prose.md>, "text": "<the line, as written>", "why": "<which test, in a few words>",
                "rewrite": "<the line as it should read>"}]}
An empty "changes" list means you found nothing to change. Report only the number of changes.
```

The author fixes each line in `content.json` or the story specs, runs `build` again and dispatches the reader again. Done when it returns nothing, or the author has decided each remaining line out loud, and `pr_focus.py prose-check --out DIR --require` exits 0 or 2.
