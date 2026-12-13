# Discover existing relations

When the resolver finds a missing instance call in Guided or Open mode, [discovery](../uypocessor/relation_discovery.py) looks for ways to express it using visible vocabulary. It runs before rollback, while the receiver, local bindings and import aliases are still available. Only the immutable suggestions leave the call scope.

## Try the greenhouse

```sh
python -m uypocessor --project examples/greenhouse --db :memory: --language 7.0 --mode Open --eval "Tank.Can_Water(6, 3)" --json
```

The command exits with status 1 because the requested call is still missing. Three separate results explain what happened.

| Result | Meaning |
| --- | --- |
| `stall.reason` | The original evaluator reports `Missing_Field`. |
| `resolution` | This was a `Missing_Relation`. The v7 Open policy permits requesting a draft. |
| `discovery` | `Review_Suggestions` offers `Tank.Liters >= Garden.Required(6, 3)` before considering a new declaration. |

The [reservoir's Water relation](../examples/greenhouse/dictionaries/irrigation.uypo) computes the requirement and checks the tank level before it consumes water. Discovery reads that first check from its syntax tree. It substitutes the actual arguments and locates the same helper under the caller's `Garden` alias. It never invokes `Water`, runs the helper, or spends any water.

## Python interface

```python
from uypocessor.processor import Processor

with Processor("examples/greenhouse", db=":memory:", language="7.0", mode="Open") as p:
    result = p.execute("Tank.Can_Water(Beds, Per_Bed = Rate)")
    if result.discovery:
        for hit in result.discovery.suggestions:
            print(hit.kind, hit.expression, hit.origin, hit.version, hit.effect, hit.reason)
```

For a second example, bind `Bin` to a `Systems.Stock` and use `Import Systems as S`. The call `Bin.Assess_Supply(4)` can be expressed as `S.Assess_Supply(Bin, 4)`. For `Bin.Can_Dispatch(4)` the same expression is only a related lead. It returns a record about supply and cannot establish whether a shipment is allowed.

## Reading the results

- `Review_Suggestions` returns up to five expressions. Exact name matches and field reads come first, followed by preconditions, similar names and compatible inputs. Ties use expression text for deterministic order.
- `No_Match` means the supported rules found nothing in scope. Other compositions may still exist.
- `Needs_Context` means discovery declined to infer a receiver or arguments. Examples include a receiver returned by a call, unknown variables, nested calls, lambdas and deferred blocks.
- `None` in Python or an absent JSON key means there is no discovery result. This includes Strict mode, ordinary field reads, known failures, handled stalls and successful calls.

Direct matches use positional and named parameters, defaults, nullable parameters, known argument types and inheritance. A candidate function must accept the receiver as its first typed parameter. A zero-argument `Get_Field()` can suggest reading `Field`. For `Can_X`, discovery recognizes a leading comparison in a write relation `X`, optionally preceded by one local binding to a visible helper. Later preconditions can still fail.

The search respects selective imports, shadowing, declared effects and module capability requirements. The effect describes the suggested expression. A precondition may originate in a write relation while the expression itself only reads data. This is a limited static search. It does not prove a whole call graph safe or validate intent, units or equivalence.

Review a suggestion in its original scope. Temporary bindings can disappear during rollback. Never automatically run, approve or install a suggestion. No model or external service is involved.

Run [the discovery tests](../tests/test_relation_discovery.py) with `python -m unittest discover -s tests -p test_relation_discovery.py -v`.
