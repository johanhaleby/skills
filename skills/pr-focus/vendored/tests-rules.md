The question is whether a broken change would fail a test.

- For each behaviour the diff changes, name the test that goes red when that behaviour is wrong.
  Mutate the changed line in your head: flip the condition, drop the call, move a boundary by one,
  return the old value. A changed behaviour no test catches is a finding, and its impact is the
  regression that would ship unnoticed.
- Check where each changed test gets its expected value. A test that derives it the way the code does
  (the same formula, the same rounding, a constant imported from the production class, a mock that
  answers with whatever the code asked for) shares the code's mistake and passes whether or not
  either is right. The expectation should come from an independent source: the ticket, a worked
  example, a hand-computed number, the domain rule. Name that source in the finding.
- A test the diff weakens, by a removed or loosened assertion, a widened matcher, a skipped or deleted
  test, or an expected value edited to match the new output, needs the behaviour change that justifies
  it. One without that change is a finding, because the test was changed to pass rather than the code.
- Check each changed test's level against the repository's test conventions: the testing section of
  `AGENTS.md` or `CLAUDE.md`, and the source sets and base classes the existing tests use. A behaviour
  a client reaches through an endpoint is tested through that endpoint, in an API or REST test. A
  behaviour that runs through real collaborators, such as a repository, a broker or the Spring
  context, is tested with them, in an integration test. A test one level below where the convention
  puts the behaviour is a finding that names the level and the convention sentence.
- A test that mocks a repository, a client or a broker runs on stubs, also when the stubs only supply
  its input, since an integration test would run those collaborators for real. The finding names
  them and the level the conventions give. Count the mocks and read what the assertions check: when
  they mostly verify that a mock was called, or the mocks answer whatever the code asks, the test stays
  green with the behaviour broken. Mocks of plain values or pure functions are fine.
- Changed code that commits, rolls back, opens a new transaction, holds a lock, publishes after commit
  or retries on an optimistic-lock failure needs a test that controls the transaction boundaries. Such
  a test commits between its steps, through a `TransactionTemplate` or a transaction-test source set
  such as `transactiontest`. A test annotated `@Transactional` rolls back at its end and never
  sees the commit, so it cannot show what a second transaction reads. A change with no such test is a
  finding.
- Look for groups of independent assertions where the first failure hides the later ones. If
  `SoftAssertions`, `assertSoftly` or JUnit `assertAll` would make a failure more useful without
  making the test harder to read, report one representative `Nit` and say the pattern applies to the
  rest.
