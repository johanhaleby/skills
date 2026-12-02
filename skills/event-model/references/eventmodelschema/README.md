# The eventmodelschema copy

`eventmodeling.schema.json` is a byte copy of the JSON Schema that [eventmodelschema](https://github.com/JamesTryand/eventmodelschema) publishes. `scripts/export.py` checks every document it writes against it before the file exists. The copy is read by whoever maintains the export, and no run path loads this README.

| | |
|---|---|
| Upstream file | `schema/eventmodeling.schema.json` in https://github.com/JamesTryand/eventmodelschema |
| Commit | `5056283f109d2b3dcb39d72be286b3a68606e4e1`, committed 2026-10-12 |
| Fetched | 2026-10-14 |
| Size | 39523 bytes |
| sha256 | `ee5648c209f0d230c0772c974f761e3eb689f603d97a4cc4c7d6d6e12a561426` |
| Dialect | JSON Schema draft 2020-12 |

## License

The upstream repository has no license file, and the GitHub API returns no license for it. Under copyright law the author keeps all rights, so nothing here grants you the right to reuse the copy outside this skill. I bundled it unchanged and with attribution because `scripts/export.py` checks every document against it, and I'm asking upstream to add a license. If the author asks for the copy to go, I'll remove it and the export will stop checking its documents against the schema.

## Updating the copy

Fetch the new upstream file into an empty directory and compare it with the copy. To replace the copy, change the commit, the dates, the size and the sha256 above in the same commit. `scripts/test_export.py` fails when the digest here and the digest of the file differ.

Every version string in the exports comes from the copy, so none lives in the scripts. The document's `$schema` is the schema's `$id`, and `eventModelingSchemaVersion` is the default of that property in the copy.

## What the export writes

`export.py MODEL` turns the model into one eventmodelschema document, every flow of a `flows` model included. Every name becomes an id the way the validator's rule R4 turns it into one, so `Order rung up` is `order-rung-up`.

| Model | Document |
|---|---|
| `title`, `description` | `name`, and `description` when the model has one. `id` is the id of the title. |
| each event `stream` | one entry in `swimlanes`, `kind: system`, in the order the events are defined |
| each screen `to` | one entry in `actorLanes`, in the order the screens are defined |
| each event | an entry in `events` with `swimlaneId`, the id of its stream |
| each command and automation | an entry with its `name` in `commands` or `automations` |
| each readmodel | an entry in `readModels`, its `on` as `builtFromEventIds` |
| each screen | an entry in `screens`, `actorLaneId` the id of its `to` |
| each command's, event's and readmodel's `fields` | `fields`, each with `name` and `type`, `optional` when the model sets it, and `cardinality` as `list` or `single` when the model sets `list`. A `type` that is not one of the schema's field types is `custom`. |
| `flows` | one entry in `chapters` per flow, keyed by the flow's id, with its `name` and its `description` when it has one. A `slices` model has no `chapters`. |
| each slice of a flow | `chapterId`, the id of its flow |
| each slice | an entry in `slices` with `id`, `name`, `pattern` (the slice's `type`) and `status: created` |
| a slice's `swimlaneId` | the stream of its first event, and for a `stateView` the stream of the readmodel's first `on` event |
| `stateChange` slot names | `screenId`, `commandId` and `eventIds` |
| `stateView` slot names | `screenId` and `readModelId` |
| a `stateView` and the `stateChange` after it on one screen, which the picture draws in one column | two slices with the same `screenId`, since the schema keeps one pattern per slice and lists each screen once |
| `automation` slot names | `automationId`, `commandId` and `resultEventIds`, and `readModelId` only when the slice has a `readmodel` |
| automation `on` | `triggerEventIds` |
| automation `schedule` | `schedule.cron`, with the whitespace between the fields reduced to single spaces |
| automation `wait` | `delay.at` holding `until`, only when `wait` is set, and `delay.cancelledByEventIds` holding `unless`, only when `unless` is set |
| each scenario | an entry in the slice's `scenarios` with the id `<slice id>-<scenario id>` |
| a scenario's `then` | `kind: stateChange` for a list of events, `kind: error` for `{error: text}`, and `kind: stateView` in a `stateView` slice |
| a scenario's `given` | event references, always written because the schema requires it, so an empty list when the model has none |
| a scenario's `when` | always written because the schema requires it, `{commandId}` of the slice's command, or `{readModelId}` in a `stateView` slice |
| data in `given`, `when` and `then` | `data` on the event reference or the `when`, only for an entry written as a map, and `result` for a `stateView`'s answer |

## Not exported

The schema has no place for these, so they are left out and the export does not say so per run:

- `step`, the link to the domain story sentence
- a screen's `shows` and `asks`, and a `stateChange` slice's `action`
- a field's `generated`, since the schema's field has no key for it
- an event's `class`, since the schema's event has no key for it

The format also never fills the schema's `ingresses`, `outcomes`, automation `effect`, `hotspots` and `partitioning`.
