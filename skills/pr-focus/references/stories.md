# Domain stories

A domain story is a picture of a business process, told as sentences: an actor does something with a work object. The map shows the stories this change touches, with the changed sentences marked in red.

## The subagent

Step 4 runs in the subagent of the `stories` entry in `DIR/dispatch.json`. Its prompt is this file's path with `DIR`, the checkout, the head and the pull request number filled in. It loads the `domain-storytelling` skill, reads `DIR/sources.json` for the pull request body, the commit messages and the KDoc, and opens code only to place a step, reading it at the head with `git show <head>:<path>`, since the checkout may be at another commit. The body may describe an earlier head, so a name it gives is checked in the code. It writes the specs to `DIR/stories/` and may render each with `story2egn.py` into `DIR/stories/out/` to read the warnings, since `build` renders every spec again. It returns, and nothing else:

- the `stories` list for `content.json`, each entry with its `spec` and `where`, or the `stories_skipped` sentence,
- every warning the generator printed, each marked fixed or accepted with the reason.

## Writing them

1. Use the `domain-storytelling` skill, and read its `references/notation.md` and `references/spec.md` before the first spec.
2. Write each spec as JSON in `DIR/stories/`, with `"changed": true` on every sentence the change touches. The picture marks the change, so a reader does not compare two pictures by eye.
3. Draw the process as the user sees it. Name an actor by the screen or caller that triggers the step, and use the domain's verbs, such as `resolves` for a `resolve-...` endpoint. When the caller lives outside the repository, name its business role and where it acts. Use `Support in the admin portal` for a support agent in another service's portal or `Developer on call` for a person who reads an alert mail.
4. Draw one story per important alternative. A change that adds a second path, such as a person resolving what a job could not, is a second story.
5. Say in the story's description that it is drawn from the code and has not been checked with anyone who does the work.

## Generator warnings

`build` renders each spec through `domain-storytelling/scripts/story2egn.py` and prints its warnings. A warning about the notation, such as an actor with no activity or a work object nobody uses, is fixed in the spec. A layout warning the picture does not show, such as crowding on a story with two actors, may be accepted and named in the report with the story it is about. A story is done when every warning is fixed or accepted.

## Wiring them

In `content.json`:

```json
"stories": [
  {"spec": "stories/charge-under-claim.json",
   "where": [{"step": 1, "text": "`OrderChargingService.claimedOrder` and `ChargingClaim.takeFor`"}]}
]
```

`where` lists the code behind every changed step, one entry per step number. A code span that names a node, or `Node.member`, links to its drawer. `build` renders each spec through `domain-storytelling/scripts/story2egn.py` and inlines the board picture. A story drawn already as an SVG goes in as `{"svg": "stories/x.svg", ...}`.

## When there is none

A change with no process behind it, such as a refactoring, gets `"stories": []` and `"stories_skipped"` with the reason in one sentence. The section is left out of the page.
