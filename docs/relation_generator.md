# Draft a reusable relation

[Discovery](relation_discovery.md) suggests a way to check one reservoir with `Tank.Liters >= Garden.Required(6, 3)`. If several callers need that same rule, request a draft that takes the bed count and rate as parameters. The [generator](../uypocessor/relation_generator.py) uses the failed call to identify the receiver and member. You supply the intended behavior and two contrasting examples.

## Try it offline

Run this from the repository root. Supplying `source` keeps the entire process offline.

```python
from uypocessor.processor import Processor

with Processor("examples/greenhouse", db=":memory:", language="7.0", mode="Open") as p:
    failure = p.execute("Tank.Can_Water(6, 3)")
    print(failure.discovery.suggestions)
    candidate = p.generate_relation(
        failure,
        intent="Check supply without consuming water.",
        example="18 liters covers six beds at three liters each.",
        counterexample="17 liters falls short for the same six beds.",
        source="""Relation Irrigation.Reservoir.Can_Water(Beds: Number, Per_Bed: Number) -> Boolean : Read {
            Self.Liters >= Garden.Required(Beds, Per_Bed)
        }""",
    )
    print(candidate.source)
    print(candidate.required_checks)
```

The declaration uses the owning dictionary name `Irrigation` in its target and the visible import alias `Garden` for its helper. For a session structure such as `Box`, write `Relation Box.Double`. The request records its type as `Session.Box`.

## Request a draft from Ollama

Replace `NAME` with an installed model and start the interactive console.

```sh
python -m uypocessor --project examples/greenhouse --db :memory: --language 7.0 --mode Open --ollama-model NAME
```

Submit the first line, review the discovery results, then enter the second line if you want a reusable definition.

```text
Tank.Can_Water(6, 3)
:relation {"intent":"Check supply without consuming water.","example":"18 liters covers six beds at three liters each.","counterexample":"17 liters falls short for the same six beds."}
```

To use a human draft in the console, add a `source` string to the JSON. You can then omit the model flag. In Python, supply exactly one of `model="NAME"` or `source=...`. The missing call itself never sends a request.

Model generation makes one request to `127.0.0.1:11434/api/generate`. It includes the original call **including literals**, contract, discovery results, target, field and argument types, selected boundary metadata and visible helper signatures. It omits instance contents, helper bodies and unrelated variable values. Use a trusted local model and keep sensitive data out of the inputs. The response must contain a JSON object with a single string field named `source`. There are no automatic retries.

## When a request is eligible

Use the latest failed submission from the same processor. The v7 Open resolver must report `Missing_Relation` and `Request_Relation_Draft`. Review any suggestions before asking for a new definition. A `Needs_Context` result requires a simpler call with a bound receiver and explicit arguments. Language versions 6.0 and 6.1 retain their existing behavior.

A new submission replaces the previous lookup. The generator rechecks the call after rollback and checks the journal revision and workspace context before and after drafting. If the journal changes, submit the call again. Reopen the project if a pinned dictionary changes on disk. Python raises `GenerationError` for rejected drafts.

## What remains to check

A candidate must parse as one declaration for the requested member, match the call with typed parameters, declare a return type and specify either `Pure` or `Read`. To require `Pure`, set `max_effect` to `"Pure"`. The default is `"Read"`. The syntax checks reject direct writes, host calls, captured workspace variables and unsupported helpers. A declaration can still compute the wrong value or call a helper with unexpected behavior.

`candidate.to_dict()` provides the [v7 master dictionary](master_dictionary_v7.md) fields. The candidate ID binds the canonical declaration, contract, required checks, origin, revision and context. The console prints these fields under `candidate`, alongside `required_checks` and `next_step`.

**Run_Checks** means the checks are pending. The example and counterexample are text describing expected behavior. Use the [validator](relation_validator.md) to supply concrete test cases, check effects and state, and replay the candidate before review. Generation leaves the original call unresolved and the journal untouched. It never evaluates, approves or installs the candidate. The console clears any pending `:ask` draft when you use `:relation`, so `:accept` cannot apply a relation candidate.

Run the [offline tests](../tests/test_relation_generator.py) with `python -m unittest discover -s tests -p test_relation_generator.py -v`.
