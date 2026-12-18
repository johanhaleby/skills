# The event-model format

An event model is one YAML file named `<stem>.eventmodel.yml`. It describes a change as a row of slices read left to right in time. Each slice holds one decision. Either a person on a screen asks for a command that records events, a view is built from events, or an automation reacts to events. A change that runs through more than one process splits its slices into flows, one row each, as described under Flows.

Check every edit with `scripts/validate.py MODEL [--stories DIR | --steps FILE]`. Its findings name the line, the rule and the fix.

## A worked example

This is `examples/order-coffee.eventmodel.yml` cut down. It links to the domain story `examples/coffee-order.story.json` beside it, titled "Order coffee", so it validates without `--stories`.

```yaml
eventmodel: 1
title: Order coffee
before:
  - {name: Drink added to menu, stream: Menu}
slices:
  - name: Menu on the till
    type: stateView
    readmodel: {name: Menu, on: [Drink added to menu]}
    screen: {name: Till, to: Barista, shows: [Menu], asks: [Drink, Size]}
  - name: Ring up the order
    type: stateChange
    step: {board: Order coffee, n: 2}
    screen: Till
    command: {name: Ring up order}
    events:
      - {name: Order rung up, stream: Orders}
    scenarios:
      - name: A flat white is rung up
        when: {Ring up order: {drink: flat white}}
        then: [Order rung up]
  - name: Amount due on the terminal
    type: stateView
    readmodel: {name: Amount due, on: [Order rung up]}
    screen: {name: Card terminal, to: Customer, shows: [Amount due]}
  - name: Pay by card
    type: stateChange
    step: {board: Order coffee, n: 3}
    screen: Card terminal
    action: Tap to pay
    command: {name: Pay order}
    events:
      - {name: Order paid, stream: Payments}
    scenarios:
      - name: A paid order is not paid twice
        given: [Order rung up, Order paid]
        then: {error: The order is already paid}
  - name: Print the receipt
    type: automation
    step: {board: Order coffee, n: 4}
    readmodel: {name: Receipts to print, on: [Order paid, Receipt printed]}
    automation: {name: Receipt printer, on: [Order paid]}
    command: {name: Print receipt}
    events:
      - {name: Receipt printed, stream: Payments}
```

`screen: Card terminal` in the fourth slice is a reference. The screen is defined once, in the slice that introduces it, and named everywhere else.

The third and fourth slices are the usual way a person decides something. Amount due fills the Card terminal, the customer reads it and taps to pay. The view and the command stay two slices, since each is one decision with its own scenarios, and the picture draws them in one column with one page between them, as Screens describes.

## Grammar

Every mapping takes only the keys below. Required keys are in bold.

| Where | Keys |
|---|---|
| top level | **`eventmodel`** (`1`), **`title`**, `description`, `before` (list of event definitions), and exactly one of **`slices`** (at least one) and **`flows`** (at least one) |
| flow | **`name`** (unique), `description`, **`slices`** (at least one) |
| every slice | **`name`** (unique in the file), **`type`**, `step`, `scenarios` |
| `stateChange` slice | **`screen`**, **`command`**, **`events`**, `action` (the words on the screen's button) |
| `stateView` slice | **`readmodel`**, **`screen`** |
| `automation` slice | **`automation`**, `readmodel` (the list it reads), **`command`**, **`events`** |
| `step` | **`board`** (a story title), **`n`** (a sentence number from 1) |
| screen | **`name`**, **`to`** (the actor using it), `shows`, `asks` (lists of text) |
| command | **`name`**, `fields` |
| event in `before` or `events` | **`name`**, **`stream`** (the system or bounded context it belongs to), `fields`, `class` (the published event's class name, see Published events) |
| readmodel | **`name`**, **`on`** (the events it is built from), `fields` |
| automation | **`name`**, one of `on` (events) or `schedule` (five-field cron), `wait` (only with `on`) |
| field | **`name`**, **`type`**, `optional`, `list`, and `generated` on an event's field only, each of the last three `true` or `false` |
| `wait` | **`until`** (text, "a minute later"), `unless` (events that cancel it) |
| scenario | **`name`**, `given` (event entries), `when`, **`then`** |

A slot (`screen`, `command`, each item of `events`, `readmodel`, `automation`) holds either a definition, a mapping with `name`, or a reference, a string naming an element of that kind defined in another slice, in the same flow or another one. `on`, `unless` and scenario entries are always references.

A command takes what it needs from the screen that sends it or from the automation that sends it, so a command never names a read model. The person reads the read model on the screen, so a `stateView` slice that shows it goes right before the `stateChange` slice on the same screen. A screen that lists anything under `shows` needs that slice, and R15 reports the screen without it. An automation reads its read model through its slice's `readmodel`. A command's `reads`, which once said this, is an R1 finding.

The model says what happens in the business's words. Which code does it belongs to the change that builds it, so keep that mapping with the change, not in the model. The element keys `by`, `commits` and `example` that once held it are R1 findings.

An event entry is an event name, or a one-key map from the name to its data, `{Order rung up: {order: 17}}`. In `stateChange` and `automation` slices, `when` names the slice's command the same way and may be left out. `then` lists events from the slice's own `events` or from `before`, or is `{error: <text>}`. In a `stateView` slice, `given` names events from the readmodel's `on`, there is no `when`, and `then` is a mapping holding the answer the view gives.

## What an event is

An event is a state change the system records, whatever the storage: an event store, or a row in a table. Only a saved fact is an event. Looking at a page, opening a list or picking something on a screen saves nothing, so it is no event and no command.

Ask of every step "what does the system save here?". When the answer is nothing, the step is a `stateView` slice, a screen and its read model. The choice a person makes there travels as a field of the next command that does save something, and that command's event records it. Picking a drink from the menu is a `stateView` slice showing the drinks. The drink is then a field of Ring up order, and Order rung up records it.

## Flows

A model whose change runs through more than one process lists them under `flows` in place of `slices`. Each flow has a `name`, an optional `description` and its own `slices`, and `render.py` draws each flow as its own picture. Keep a model to six flows or fewer, since a viewer that shows every flow at once gets crowded beyond that.

```yaml
eventmodel: 1
title: Order coffee
flows:
  - name: Pay at the counter
    description: The order is rung up, paid and printed.
    slices:
      - name: Ring up the order
        # the slices of the worked example
  - name: Card declined
    slices:
      - name: Decline the card
        type: stateChange
        screen: Card terminal
        command: {name: Decline card}
        events:
          - {name: Card declined, stream: Payments}
```

Each element is still defined once in the file. `Decline the card` names the Card terminal that `Pay at the counter` defines, and its picture draws it with a dashed outline, the same as any reference. Slice names are unique across the file, because a check cites a slice by its name alone.

Give each process the change runs through its own flow, and keep `slices` for a change that runs through one. An alternative flow is a flow named for what differs, such as `Card declined`, and it gets its own flow only when it takes slices the main flow does not have. A command refusing a request is a scenario with `then: {error: ...}` in that command's slice.

Each flow's pictures are named after the flow's id, which R4 makes from its name the way it makes every id.

| Model | Event model picture | Scenario grid |
|---|---|---|
| `slices` | `<stem>.eventmodel.svg` | `<stem>.eventmodel.scenarios.svg` |
| `flows`, for the flow `Card declined` | `<stem>.eventmodel.card-declined.svg` | `<stem>.eventmodel.card-declined.scenarios.svg` |

A `slices` model is one flow named after its title, and its picture names carry no flow id. `export.py` writes one document for the whole file in both forms, with each flow of a `flows` model as a chapter.

## Workshop mode

In a workshop the stories live in the workshop, not as `*.story.json` files, and the model has no story files beside it. the workshop tool exports the stories as one JSON list, and `--steps FILE` hands it to `validate.py`, `render.py` and `export.py` in place of `--stories`. The two options cannot be combined.

```json
[{"title": "Order coffee", "key": "order-coffee",
  "sentences": [{"n": 1, "text": "Customer orders Flat white from Barista"}]}]
```

`title` is what a `step.board` names, `key` is the workshop's id of the story, and each sentence has its number `n` (a whole number from 1) and its `text`. Rule R10 reads titles, numbers and texts from the list, so no story2egn and no domain-storytelling skill are needed. A model written in a workshop always has its story, so every slice must carry a `step`, and a `step` is never removed or renumbered to silence R10.

`render.py --steps` heads each column with the sentence from the list and marks the root `<svg>` of each event model picture with five attributes. The scenario grids get none, and render.py writes them beside every event model picture all the same.

| Attribute | Value |
|---|---|
| `data-em-steps` | JSON `[{"board", "n", "text"}]`, the sentences the whole model is drawn against, each once in the order the slices first name it. Every picture of a model carries the same list. |
| `data-em-story-steps` | JSON `[{"board", "n", "text"}]`, every sentence of every board the model names, exactly as `--steps` gave them when the picture was drawn, in board order then `n` order. Every picture of a model carries the same list. Compare it with `data-em-steps` by `(board, n)`: a sentence whose `(board, n)` is in this list and not in `data-em-steps` existed when the picture was drawn and no slice names it, while one in neither was added after. Two sentences may share a number, and `data-em-steps` joins their texts where this list gives each its own entry. A character XML cannot hold is written as a `\uXXXX` escape inside the JSON, so a reader gets the text back as given. |
| `data-em-flow` | the flow's id, empty for a `slices` model |
| `data-em-flow-index` | the flow's place in the YAML from 1, which the file names cannot tell, since they are sorted by flow id |
| `data-em-flow-count` | how many flows the model has |

The workshop's view document is where readers see the model, and render.py draws the pictures again from the YAML, so in this mode they are not kept beside the YAML. Render into a new empty folder with `-o FOLDER/<stem>.eventmodel.svg` each time. render.py deletes nothing it wrote before, so an old flow's picture left in a reused folder would be taken for part of the new set. Look at every picture the run writes there, the scenario grids too, headless as the skill's Draw step says.

Every box, a screen too, is `<g class="em-el" data-element="<kind>:<name>" role="button">` with a `<title>`, so the room can point at one. A screen's `data-element` is `screen:<name>`.

## Fields

A command, an event and a readmodel can list the data they hold under `fields`. Each field has a `name` and a `type`.

```yaml
command:
  name: Ring up order
  fields:
    - {name: drink, type: string}
    - {name: size, type: string}
events:
  - name: Order rung up
    stream: Orders
    fields:
      - {name: order, type: integer, generated: true}
      - {name: drink, type: string}
      - {name: size, type: string}
      - {name: amount, type: decimal, generated: true}
```

| Key | What it says |
|---|---|
| `name` | the field's name, unique within the element |
| `type` | one of `string`, `boolean`, `integer`, `long`, `decimal`, `double`, `date`, `dateTime` and `uuid`, or any other word, such as `money` |
| `optional` | `true` when the value can be missing |
| `list` | `true` when the field holds a list of values of its type |
| `generated` | on an event's field only, `true` when the system makes the value, such as a timestamp or an id |

In the example, Ring up order sends the drink and the size, and Order rung up adds the order number and the amount, which the till works out, so R13 finds a source for every field.

Since R13 skips an element until it and its sources list `fields`, a model can add fields one element at a time.

A value the model works out from events, such as a count, a status or a total, has no event field to come from, so leave it out of `fields`. R13 would find no source for it.

`fields: []` declares an element with no fields, and R13 judges it like any other list. A read model built on such an event gets a finding for each of its fields.

A field can't hold fields of its own. The picture doesn't draw fields, and `export.py` writes them to the export as `references/eventmodelschema/README.md` describes.

## Quoting and what YAML reads

Quote a value that holds `: ` or starts with one of `*` `&` `!` `[` `{` `|` `>` `%` `@` `` ` `` or `#`. A cron schedule is the usual case, `schedule: "*/5 * * * *"`.

The loader keeps YAML 1.2 core scalars. `true` and `false` are booleans, decimal numbers are numbers, `null`, `~` and an empty value are null, and everything else stays text, so `on`, `Yes`, `No`, `1:30` and `2026-10-13` come back as written. `.nan`, `.inf` and explicit tags such as `!!timestamp` are refused, since JSON cannot hold them, and so is an alias such as `*base`, so every value is written where it stands. A key written twice in one mapping is refused with both lines. These loader findings are tagged `[YAML]`.

## Rules

Every finding is one line, `<file>: line <n>, <where>: <problem>. <fix>. [R<k>]`, and one run reports all of them. A broken slot skips only the scenario checks that read it, so a missing screen does not hide an empty `then`. A line break inside a name is written as an escape such as `\n`, so a finding never spans two lines. A finding about the whole file names `top level`, and one about a story file names that file, in place of the line.

- **R1, keys.** Every mapping has its required keys and no others. `eventmodel` is `1`. The top level has exactly one of `slices` and `flows`. A list or a mapping stands only where the grammar puts one, outside the text slots of R3.
- **R2, slice type.** `type` is `stateChange`, `stateView` or `automation`. The slice has the slots its type requires and no slot of another type, and only a `stateChange` slice has `action`.
- **R3, text.** Every name, `title`, `description`, `to`, `stream`, `shows` and `asks` item, `action`, `until`, `schedule`, error, `step.board`, event `class`, field `name` and `type` is non-empty text. A list, a mapping, a number or a boolean there is an R3 finding, and a number or boolean gets "Quote it". `step.n` is a whole number from 1, and a field's `optional`, `list` and `generated` are `true` or `false`.
- **R4, ids.** Every name turns into an id the same way: NFKD, combining marks dropped, lowercased the Unicode way, every run of characters outside `a-z` and `0-9` turned into one hyphen, ends trimmed. `Straße` gives `strasse`, `Smørrebrød` gives `sm-rrebr-d`, and a name in CJK alone gives an empty id, which is refused. The id sources are the title, flow names, slice names, element names per kind, streams, screen `to` values, and scenario names within a slice. Two spellings that give one id in one of those groups are refused, such as streams `Payments` and `payments`. Event ids must be unique across definitions in `before` and in slices. Declare each prior event once and remove it from `before` once a slice records it. Field names within an element are compared as written, so two fields named `order` are an R4 finding and `orderId` beside `order_id` is not. A flow whose id is `scenarios`, ends in `-scenarios`, or is `board` or `egn` is refused too, because its picture would get the file name of a scenario grid or a story board.
- **R5, definitions.** Each element is defined once in the file. A slot reference names an element of its kind defined in another slice of any flow. Each entry in `before` defines an event for the whole model.
- **R6, event modeling order.** A command records at least one event. Readmodel and automation `on`, wait `unless` and scenario `given` and `then` may name events in `before`. A readmodel's `on` names at least one event and only events. An automation has exactly one of `on`, naming events, or `schedule`, five cron fields that are each `*`, a number, a range `a-b` or a comma list of them, with an optional `/step`, inside minute 0 to 59, hour 0 to 23, day 1 to 31, month 1 to 12 or `JAN` to `DEC`, and weekday 0 to 7 or `SUN` to `SAT`. `wait` comes only with `on`. `unless` is non-empty, and `on`, `unless` and a scenario's `then` each name an event once.
- **R7, timeline.** An automation's `on` and an automation slice's readmodel reference name elements defined in this slice or an earlier one of the same flow. An element defined in another flow counts as defined earlier. Events in `before` count as defined and recorded before every slice in every flow. Each event in a readmodel's `on` that a flow records is recorded no later than the last slice of that flow that shows the readmodel, so its arrow points forward in time. A slice shows a readmodel when it is a `stateView` naming it, or an automation that defines it or names one its flow defines in no earlier slice. An automation naming a readmodel defined earlier in its flow reads that earlier box and shows nothing new. A readmodel that is built on a later event shows again in a `stateView` slice after it. An event that only another flow records counts as recorded earlier. A wait's `unless` and scenario entries may name any defined event.
- **R8, generated.** Only an event's field has `generated`.
- **R9, scenarios.** Scenario names are unique within a slice and each scenario follows the rules under Grammar.
- **R10, story steps.** `step.board` matches the `title` of exactly one `*.story.json` in the stories directory, which is `--stories DIR` or else the model's own directory. `step.n` is one of that story's sentence numbers, an explicit `n` or the sentence's 1-based position. Specs are read with story2egn, so a spec it refuses is a finding naming the file, and so is a spec whose `title` is not text or whose `n` is not a whole number from 1. With `--steps FILE` in place of `--stories`, the same checks read the file's list, see Workshop mode: `step.board` must be the `title` of exactly one entry, `step.n` one of its sentence numbers, and every slice must carry a `step`. Two entries sharing a title are a finding when a slice names that title.
- **R11, placeholders.** No text value is `TODO screen N`, `TODO command N` or `TODO event N`, N being a number. `from_story.py` writes those where it cannot know a name, so a skeleton fails until every one is replaced. Only values count, not keys, and `TODO: refund flow`, scenario data such as `TODO` and `Fix TODO later` are fine.
- **R12, names are words.** The `title`, each flow `name`, each slice `name` and each screen, command, event, readmodel and automation name that has no whitespace and holds a `(`, an `_`, a `.` between two letters or a lower-case letter directly followed by an upper-case one, in any alphabet, reads as a code identifier, so `ZoneActivation.activate`, `activateZone`, `zone_activation` and `iPhone` fail. Write `Activate zone` and name the component in `components.yml` in a change folder. A brand written in one word, such as `PayPal`, fails too, so give it a second word, as in `PayPal payment`. A name of two or more words never fails, and `action`, scenario names, `to`, `stream` and data are not checked.
- **R13, data completeness.** Every field of a readmodel is a field of at least one event in its `on`, and every field of an event is a field of each command that records it, or has `generated: true`. Two fields match on `name`, `type` and `list`, whatever `optional` says. A readmodel is judged only when it and every event in its `on` list `fields`. This includes events from `before`. Check an event against a command only when both list `fields`.
- **R14, event class.** An event's `class` has no whitespace and ends in `Event`, so `OrderPaidEvent` and `OrderPaidIntegrationEvent` pass and `OrderPaid` and `Order paid event` fail. R12 never reads `class`, so the class name stays in code form while the event's `name` stays in business words.
- **R15, read before acting.** A `stateChange` slice whose screen lists `shows` comes right after a `stateView` slice of the same flow that has that screen, so the person reads a read model before asking for the command. An automation slice whose automation has `on` has a `readmodel`, the to-do list it works through. Every event in that automation's `on` is also in the `on` of its slice's `readmodel`, because an event reaches an automation only through its read model. A `schedule` automation is not checked, and a screen without `shows` needs no view.

## Lanes

Lanes come from each flow and are never declared. A flow's lanes hold the screens and events its picture draws, which are its slots, the events each read model it draws is built `on` and the events each automation it draws reacts to. From top to bottom:

1. One actor lane per distinct screen `to`, in the order the file defines the screens.
2. An "Automations" lane, when the flow has an automation slice.
3. A "Commands and views" lane, always.
4. One lane per distinct event `stream`, in the order the file defines the events.

Columns are the flow's slices in file order, and lanes follow the order the file defines elements, so for a flow that defines what it draws, slice order is the control over lane order. Two flows of one model can have different lanes. The `ok:` line of `validate.py` counts the lanes of the whole file. The seven lanes in the example are Barista, Customer, Automations, Commands and views, Menu, Orders and Payments.

## Automations

An automation is named as the processor that runs, such as the example's Receipt printer, and not as the step it takes, which is its command Print receipt. The picture draws it with a double outline and a gear left of its name.

In the method, a processor never reads an event. It works through its to-do list, a read model, and sends its command for each item. This grammar starts an automation on an event or on a schedule, so a listener or a subscription in a project is an automation `on` the events it receives. Its slice gets that to-do list as the `readmodel`, and the automation reads the list before it sends the command. The list is built from the event that adds an item and, when items leave it, the one that marks them done. The automation's `on` is a shorthand for the item-adding events, so each of them is also in the `on` of the `readmodel`, and R15 reports one that is not. The better grammar drops `on` from the automation, since the to-do list is the trigger. It stays because `wait` and `unless` hang off `on`, and moving them is a change of its own.

In the example, Order paid adds an item to Receipts to print and Receipt printed removes it, so the list drains. The Receipt printer reads it and sends Print receipt. A processor that only polls its list is an automation with a `schedule`, and it needs no `readmodel`. An automation `on` an event always has a `readmodel`, even when it only listens. Its list holds one item per event it reacts to, so the picture runs event, read model, automation, command, and no arrow leaves an event for the automation. R15 reports an automation `on` events with no `readmodel`.

The picture shows no component names. A box holds the element's name, a scheduled automation also its `cron` line and a published event also its `class`.

## Outside systems

The model covers our system. A system outside it, such as Google for a sign-in, appears only where it meets ours, through the method's automation and translation patterns, so its lane holds its external events and nothing else.

- **Going out.** An automation works through a to-do list of requests waiting to go and sends the command to the outside system. The slice's `events` are what comes back, the outside system's reply, an event whose `stream` names that system. A field of the reply that only the outside system knows is `generated: true`, so R13 passes. The story sentence that sends the request links its `step` to this slice. Its scenario's `then` names the reply, as the method's automation spec does. Given the to-do list, when the command goes out for an item, then these events are expected back.
- **Coming back.** The translation is a read model built on the external event. The next automation or `stateChange` slice reads it and records an event of ours, in our words and our stream, so the rest of the model and its scenarios reason over our facts.
- **Inside the outside system.** What happens there, such as a person approving on Google's consent page, reaches the model only as the reply. A story sentence that happens there gets no slice and no `step`. R10 checks only that each slice's `step` names a sentence, so a sentence no slice links passes. The model draws our screens, read models and commands only.

In a sign-in story, sentence 2 sends the request, sentence 3 is the player approving at Google and gets no slice, and sentence 4 hands the identity back to the game:

```yaml
  - name: Send the sign-in request to Google
    type: automation
    step: {board: Sign in with Google, n: 2}
    readmodel: {name: Sign-ins to send to Google, on: [Google sign-in started, Sign-in request approved]}
    automation: {name: Google sign-in starter, on: [Google sign-in started]}
    command: {name: Send sign-in request}
    events:
      - name: Sign-in request approved
        stream: Google
        fields:
          - {name: sign-in, type: uuid}
          - {name: email, type: string, generated: true}

  - name: Take the identity Google returns
    type: automation
    step: {board: Sign in with Google, n: 4}
    readmodel: {name: Approved sign-ins to take, on: [Sign-in request approved, Player identity received]}
    automation: {name: Google callback, on: [Sign-in request approved]}
    command: {name: Accept player identity}
    events:
      - {name: Player identity received, stream: Accounts}
```

## Data from before the story

Declare each fact that already holds when the story starts as an event under top-level `before`. Give it a name, its owning stream and the fields the read model needs. Add no slice, screen, button, command, actor or step for the prior fact.

```yaml
before:
  - name: Drink added to menu
    stream: Menu
    fields:
      - {name: drink, type: string}
      - {name: price, type: decimal}
```

Build the read model `on` that event, as in `readmodel: {name: Menu, on: [Drink added to menu]}`. Each flow draws the event once in its stream lane, with a dashed outline to the left of the first read model or automation that reads it. A flow that never reads it omits it from the diagram.

A model with an existing setup flow stays valid. Once the workshop includes the setup story, record its events in that story's slices and remove them from `before`.

## Published events

`class` marks an event the system already publishes as a class, and holds that class's name with its suffix. Its kind follows from the suffix. A class ending in `IntegrationEvent` is an integration event, published for other bounded contexts, and any other class ending in `Event` is a domain event. An event without `class` is named only in this model, and has no published class yet. Leave `class` out until the class exists.

```yaml
events:
  - name: Order paid
    stream: Payments
    class: OrderPaidIntegrationEvent
```

The event model picture and the scenario grid draw each kind its own way, and a dashed copy the same way as its definition:

| Kind | Sticky | Legend row |
|---|---|---|
| domain | the event fill, a `D` badge in the top right corner, the class name in small type under the name | Domain event |
| integration | the same with an `I` badge, and a darker band along the bottom | Integration event |
| no `class` | a paler fill, no badge and no class line | Event named only in this model |

Each picture's legend shows a row only for a kind it draws. The scenario grid finds an event by its name among the model's events. A viewer page that reads the `data-element` attributes can show a panel for an event, which says "Domain event" or "Integration event" with the class under the name, or "Named only in this model, no published event".

## Arrows

Inside a slice the boxes run left to right in the order information moves through it. No arrow runs left anywhere along its path, inside a slice or between slices, since an arrow pointing back reads as going back in time. The command sits under the right end of the screen whose button sends it, so the arrow from the button runs straight down into it, the way the blueprint draws it. A slice's input events each sit one step right of the one below, since each was recorded earlier than the next, so the arrow up from each has a way past the others. The events its command records happen at the same moment, so they stack at one x, in whichever order crosses the fewest arrows, and the arrows down to them share one trunk just left of them.

| Slice | Left to right |
|---|---|
| `stateChange` | the screen, its command, the events the command records |
| `stateView` | the events the read model is built `on`, the read model, the screen |
| `stateView` with the `stateChange` on its screen | the events the read model is built `on`, the read model, the screen, the command, its events |
| `automation` | the events the automation and its read models are built `on`, the read models, the automation, its command, its events |

The model decides every arrow, so nothing in the YAML declares one:

- Each event in a read model's `on` that is recorded before the read model's slice or in it has an arrow into the read model.
- An event reaches a screen or an automation only through a read model, and one event may feed several read models, each for its own screen or automation.
- No arrow runs from an event into an automation. In an automation slice, the slice's own `readmodel` has the one dashed arrow into the automation, labelled with the automation's `wait` text, and none into the command, because the automation reads it before it sends the command.
- An event the slice records and its own `readmodel` is built on gets no box or arrow in the read model's column. The event shows once, under the command that records it. The list drains in a later slice that shows it again, or in its scenario.
- The screen's button has an arrow into the command, and in a `stateView` the read model has one into the screen.
- The command has an arrow to each event in the slice's `events`.

A read model is drawn from the events recorded before its slice or in it, since a view shows the state at its point in time. An event the read model is built `on` that a later slice of the flow records, by definition or by reference, gets no box and no arrow there, and that includes the `stateChange` sharing its column. R7 asks for a later slice that shows the read model again, where that event's arrow is drawn. An event that another flow records is drawn once on the left of the slice, with a dashed outline, even when two read models are built on it.

The renderer stacks the read model and the command of one column, an automation's or a shared column's, in the Commands and views lane, and tries the other order when arrows cross. It stops searching a slice after a fixed number of path checks, so a slice that can't be drawn without crossings takes about a second. When none of the orders it tries keeps two arrows apart, it still writes the picture and prints a `warning:` line on stderr naming each slice where arrows cross and how many. A shared column is named by both its slices, as `Amount due on the terminal / Pay by card`. The line splits the count in two, like `warning: slice 'Pay order': 2 arrow crossings inside it, 3 where arrows pass over it`, and omits a part that is zero.

Arrows run between the slices of a flow, so a reader can follow data from the slice that records it to the slice that reads it. Each of these references gets an arrow from the box in the earlier slice that defines the element, and no dashed copy:

- an event in a read model's or an automation's `on`
- an automation slice's `readmodel`

In the example, Drink added to menu feeds Menu, Order rung up feeds Amount due and Order paid feeds Receipts to print. The Receipt printer reads Receipts to print.

An arrow can't run backwards in time, so R7 refuses a read model built on an event that its flow records only after the last slice showing the read model. Amount due is built on Order rung up alone. It holds the amount of each rung-up order, and the Card terminal shows the one being paid. Pay by card records Order paid only after the amount is shown. A model that needs the view as it is after a later event shows it again in a later `stateView` slice that names the read model, and that slice gets an arrow from the event, the way the event modeling blueprint draws one read model twice on its timeline.

These arrows run through a corridor below the last stream lane, one track per arrow, so they stay clear of the arrows inside the slices they pass. The arrow that spans the fewest slices takes the top track, so a short arrow nests inside a longer one without crossing it. A flow without such arrows has no corridor.

An arrow leaves the bottom of its event or read model, drops to its track, runs along it to the slice that reads, and rises into the bottom of the read model, the automation or the command. When rising straight would cross a box or another arrow, it goes up the slice's left margin into the side of its box instead. An arrow with a `wait` label always takes the margin, with its label beside the rise.

An arrow between slices is part of the slice that reads, so the viewer's slice highlight marks it with that slice. Two arrows between slices whose spans overlap without one holding the other cross once, and the warning counts that crossing where arrows pass over a slice. It is expected, so leave the slice order as it is for it.

The time arrow runs left to right across every column in a band labelled Time, between the top lanes (the actor lanes and Automations) and Commands and views. No box connects to it.

## Screens

A screen is drawn as a page, twice as wide as the other boxes. Its title bar has three window dots and an address made from its name, in lower case and without a last word "page" or "screen", so the Card terminal gets `card-terminal`, and an address wider than its pill ends in an ellipsis. The name is the page's heading. Each item it `shows` is a label over a grey line standing in for the value, or over two grey lines when the item starts with "Each", since that reads as a list. Each item it `asks` is a label over an empty input. In a `stateChange` slice the page ends in one filled button at the bottom right, as wide as its words, which are the slice's `action`, or the command's name when the slice has no `action`. Words too long for one line wrap, and the button then takes the full width of the page. `asks` lists what the user fills in, so the words on the button go in `action`.

A screen defined in another slice is drawn in full, with its `shows`, its `asks` and this slice's button, where a `stateChange` slice names it, since that is the page the user acts on. Its outline is dashed, as on every reference. A `stateView` slice that names it draws only a dashed box with its name, unless the next slice acts on it, as described below.

The arrow into the command leaves the bottom of the button, the control the user clicks.

A `stateView` slice followed directly by a `stateChange` slice of the same flow that names the same screen is drawn as one column. The read model has an arrow into the page, and the page's button has an arrow into the command, so the reader sees what the person reads before they click. In the example, `Amount due on the terminal` and `Pay by card` share a column, and the Card terminal shows Amount due over a Tap to pay button.

The column is headed with both slice names, and with the sentence once when both slices link the same one. The page is drawn from whichever of the two slices defines it, with a dashed outline when neither does, and with the `stateChange` slice's button. Only the `stateChange` right after the view shares its column, so a second `stateChange` from the same screen draws the page again in a column of its own.

The SVG still has one `<g class="em-slice">` per slice, so a viewer that highlights a slice finds one group for each. The page and the arrow into it are in the `stateView` slice's group, and the command, its events and the arrow from the button are in the `stateChange` slice's group.

## Scenarios

`render.py` draws each flow's scenarios in a picture of their own, named as the table under Flows lists, since seven scenarios under one 150 pixel slice column would make the event model several times taller. The example's grid is `examples/order-coffee.eventmodel.scenarios.svg`.

Each slice gets a heading in file order, and each scenario one row under it. A sticky is one of the coloured boxes the event model draws, at the same width. A slice without scenarios says so under its heading. The row starts with the scenario's name, then has three columns.

| Column | What it holds |
|---|---|
| Given | One event sticky per `given` entry. |
| When | One command sticky naming the command in `when`, or the slice's command when the scenario has no `when`. A `stateView` row has none. |
| Then | One event sticky per listed event, one sticky with a dark outline for `{error: <text>}`, or in a `stateView` row one read model sticky holding the answer. |

A sticky starts with the event's or the command's name. Data on the entry follows as one `key: value` line per key. A nested mapping or list goes on the lines under its key, two spaces further in, and a list item starts with `- `. A list item that is a mapping reads as YAML writes it, its first key on the `- ` line and the rest under it, so `offers: [{offer: 7, driver account: 12}]` gives `offers:`, `- offer: 7` and `driver account: 12` one step further in. A sticky shows at most 8 lines, then a `+N more` line counting the name lines and data lines left out, a data line counting once however far it wraps. `{Ring up order: {drink: mead, size: large}}` gives a command sticky reading Ring up order, then `drink: mead` and `size: large`.

## PyYAML

The scripts need PyYAML. When the interpreter running them lacks it, they relaunch once through `scripts/run_with_yaml.py`, which tries `EVENT_MODEL_PYTHON` first. When no interpreter has it, the launcher prints an `UNSUPPORTED:` line naming `EVENT_MODEL_PYTHON` and the script exits 2.

## Coming from Oscar's Flow

| Flow key | Here |
|---|---|
| `on` | readmodel `on` and automation `on`. A command is set off by its slice's screen or automation. |
| `reads` | a `stateView` slice on the screen right before the command's slice. An automation reads through its slice's `readmodel` slot. |
| `by`, `commits`, `example` | left out. Keep the mapping from elements to code with the change that builds them. |
| `wait` | automation `wait: {until, unless}`. Flow's `wait.after` is the automation's `on`. |
| `otherwise` | `wait.unless`. |
| `group` | a slice. |
| `checks` | left out. A consumer cites a scenario by its name. |

A Flow step with several notes becomes several slices, one decision each.
