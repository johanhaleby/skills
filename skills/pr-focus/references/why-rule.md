# The why rule

A summary or a look that states a design choice also says why, and names where the reason is written. A reason is never invented. When nobody wrote it down, the page says so, which tells the reviewer to ask the author.

## The forms

Each `why` is one of these. A field takes one why or a list of them.

| Form | Use when | Checked by `validate` |
| --- | --- | --- |
| `{source: "adr", path, quote, text?}` | An ADR holds the reason. Also `doc`, `kdoc`, `comment` and `rule`, which differ only in the label. `kdoc` is the label for every doc comment, Javadoc, JSDoc and Python docstrings included. | The quote is in the file at the head. The link goes to the line of the quote, with `?plain=1` for markdown. |
| `{source: "commit", sha, quote}` | A commit message holds the reason. | The commit is in the pull request and its message holds the quote. |
| `{source: "pr-body", quote}` | The pull request description holds the reason. | The body holds the quote. |
| `{unwritten: true, about}` | The text states a choice and no source gives the reason. `about` names the choice. | Nothing to check. The page says "No reason is written down for ...". |
| `{no_choice: "note"}` | The text only describes, or points at code to read. The note says why no choice is stated. | A warning when the text uses a word that signals a choice, such as so that, because, since, instead of, must, never or only when. |

`text` is optional and puts the reason in your words next to the link. Without it the page shows the quote.

## Quoting

Quote the sentence that holds the reason, not the line around it. Matching ignores line breaks and comment marks (`*`, `//`, `#`, `;`, `>`, `-`), so a KDoc or comment quote can be written as one line. A quote that does not match is an error, and the fix is to read the file again and copy the words.

A quote is still true at the head. `validate` checks that the words are there, not that the code still does what they say. A pull request body or a doc written early, and contradicted by a later commit, is cited from the later source, the commit message or the KDoc it changed. The stale text is reported as a finding about the pull request, with the quote and the commit that contradicts it, so the author can fix the description or the doc.

## Finding the commit

A long history keeps its reasons in commit messages. Search them in `DIR/sources.json`, or in git, before reading commits one by one:

```bash
jq -r '.commits[] | select(.message | test("claim"; "i")) | .sha + " " + (.message | split("\n")[0])' DIR/sources.json
git log --format='%h %s' -i --grep='claim' BASE..HEAD
```

## Choosing the source

1. An ADR or doc the change adds or links to, then a rule file.
2. The KDoc, Javadoc, JSDoc or docstring of the class or module, then a code comment next to the line.
3. The pull request description, then a commit message.
4. `unwritten`.

An ADR or doc the change neither adds nor links to ranks after a code comment.

Where the text of a summary states a reason you cannot source, take the reason out of the text and keep the fact, or mark it `unwritten`. The reviewer should never be told a reason that the author did not write.

## Where the rule applies

Every node `summary` and every look `text`. The executive summary and the story `where` lists describe and carry no why.
