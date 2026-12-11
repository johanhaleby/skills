# Architecture detection

`facts` sorts every changed main file into a band. It decides three things: the project's style, what the project calls each layer, and the order of the layers.

## Style

`facts.json` `architecture.detected_style` is the majority style of the changed modules, and `styles_by_module` has one per module.

| Style | Recognised by |
| --- | --- |
| `hexagonal` | Most files sit directly below the module's package root in layer packages, and the layers include `adapter/in`, `adapter/out`, `port/...` or both `domain` and `application` next to an `adapter` package. Adapter and port packages must also hold at least a quarter of the files in layer packages. |
| `layered` | Most files sit below the root in layer packages such as `controller`, `service`, `repository`, without the hexagon's adapters. |
| `feature-folders` | The layer words sit below a feature package (`payment/service`, `refund/api`), or there are two or more top packages and no layer word. The feature is the group, and layers order within it. |
| `unstructured` | None of the above. |

Layer words are in `LAYER_WORDS` in `scripts/layers.py`, with a rank from the outside in that breaks ties only between layers without a dependency between them.

## Order

The order comes from the dependency graph and from nothing else. `layers.py` orders the layers with a greedy feedback arc ordering, so every edge points down where the graph allows it. Two exceptions keep the page readable:

- Driving adapters (`adapter/in`) sit first and driven adapters (`adapter/out`, persistence, clients) sit last. In a hexagon a driven adapter depends on the domain by design and the domain never names it, and this keeps the domain from sinking below them.
- A layer with more than eight files is cut into bands by dependency depth. A band takes the layer name and the package below the layer when more than two thirds of its files are in that package, such as `Domain model`, and the layer name alone when its files are mixed. `part 1`, `part 2` are added where two bands still share a name, so mixed bands read `Domain, part 1` and `Domain, part 2`. Inside a band the boxes of one package sit next to each other.

A layer with no role, such as `infrastructure`, takes its position from its dependencies. If the layer depends on the application and the domain, it sits above them. A rules file that gives a scheduler package the `driving` role moves it up next to the driving adapters.

`against_band_order` in `facts.json` lists the edges that point up. An empty list is normal. A non-empty one means either a real layering violation in the change, which belongs in a look, or a misdetected layer, which `rules.json` fixes.

## Names

Take band names from the project. In order of trust:

1. ArchUnit or Konsist rules. `facts.json` `architecture.rule_lines` holds every rule line found in test code, with path and line. When the rules name the layers, the style's `source` in `content.json` is a `rule` why that quotes one of those lines.
2. An ADR or doc that describes the layers. Read it in step 2 and quote it.
3. Module names. A Gradle or Maven module named after a layer (`order-domain`, `billing-api`) is that layer.
4. Package names. The package words in the table above.
5. None. An unrecognised project gets unnamed bands in dependency order, and `architecture.style` is `unstructured`.

## Overriding with `rules.json`

When the packages hide a layer, write `DIR/rules.json` and run `facts` again. It is read before the package words, and the first matching rule wins:

```json
[
  {"name": "Use cases", "match": ["..application.usecase..", "app/orders"], "role": null, "rank": 2},
  {"name": "Message listeners", "match": ["..messaging.in.."], "role": "driving", "rank": 1}
]
```

`match` takes an ArchUnit package pattern (`..adapter.in..`) or a path glob (`adapter/in`, `**/gateway/**`). `role` is `driving`, `driven` or null. `rank` breaks ties and defaults to 2. Say in the report that a rules file was needed and what it stood in for.
