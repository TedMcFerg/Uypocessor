# Uypocode v7 · draft 1

**When a computation cannot continue, what is missing?** A measurement, a binding, a permission and a relation each require a different response. V7 should let the processor identify which one it needs before asking a person or model for help.

Start with [master_dictionary_v7.uypo](master_dictionary_v7.uypo). It expresses the proposed v7 contract in the existing 6.1 grammar. It has no dependencies or host grants. Placing the draft outside the default dictionary directory keeps current projects and their pins unchanged.

## A first computation

A grower asks whether a reservoir can water six beds at three liters each. The existing [Irrigation dictionary](../../examples/greenhouse/dictionaries/irrigation.uypo) already calculates the required water. Its `Water` relation spends the water. A question about feasibility should leave the tank alone.

| Input | What the processor knows | Proposed response |
| --- | --- | --- |
| `Tank.Liters` | The field exists | Return the measurement |
| `Tank.Pressure` | A field is missing | Ask for the measurement or schema in Guided mode |
| `Tank.Water(100, 3)` | The relation exists and the supply is insufficient | Preserve `Insufficient_Water` |
| `Tank.Can_Water(6, 3)` | The receiver exists and this relation is absent | Consider a new relation in Open mode |

**Try existing vocabulary first.** Guided mode can offer `Tank.Liters >= Garden.Required(6, 3)`. If the user wants a reusable question, Open mode can propose this declaration against the project's pinned `Garden` alias.

```uypo
Relation Irrigation.Reservoir.Can_Water(Beds: Number, Per_Bed: Number) -> Boolean : Read {
    Self.Liters >= Garden.Required(Beds, Per_Bed)
}
```

This implementation reuses the existing validation rules. An 18-liter tank answers true. A 17-liter tank answers false. Zero beds still produces `Invalid_Beds`. The answer must depend on `Self`, even when the original `Tank` binding still points to a third reservoir.

## What runs today

From the repository root, with the dependencies installed, run the draft tests.

```sh
python -m uypocessor --dict-path drafts/v7 --run tests/v7_contract.uypo --json
python -m unittest discover -s tests -p test_v7_draft.py -v
```

To inspect the rules interactively, start `python -m uypocessor --dict-path drafts/v7` and enter each line.

```uypo
Import Master_Dictionary@"7.0.0-draft.1" as M
M.Specification()
Gap := M.Lookup_Outcome("Call", "Instance", "Absent")
M.Route("Strict", Gap)
M.Route("Guided", Gap)
M.Route("Open", Gap)
M.Required_Checks("Read")
```

The three routes return `Propagate_Stall`, `Suggest_Existing_Composition` and `Request_Relation_Draft`. These calls simulate policy decisions. The runner still uses its existing input modes. It does not invoke a model, alter a registry or publish code when evaluating this dictionary.

The [native cases](../../tests/v7_contract.uypo) use constructed evidence and reviews to exercise decisions. The [processor tests](../../tests/test_v7_draft.py) separately parse the example declaration and try it in disposable greenhouse previews. They check two independent receivers, the original tank, a failed precondition and removal of the previewed definition.

## Proposed implementation order

### 1. Preserve the failed operation

In [evaluator.py](../../uypocessor/evaluator.py), carry the distinction between a member access and the callee of a call through lookup. Capture the source span, qualified receiver type, owner version, member, argument syntax and original stall. Resolve the receiver once. Leave argument expressions unevaluated when lookup fails. Keep the original diagnostic for existing clients.

**Exit test** — `Tank.Can_Water` and `Tank.Can_Water(6, 3)` currently both report `Missing_Field`. Only the second becomes eligible for a relation draft. A private member, invalid argument, denied operation or failed precondition cannot start generation.

### 2. Define the request before drafting

In [processor.py](../../uypocessor/processor.py), ask whether an existing composition satisfies the intent. For an explicitly requested new relation, capture one example, a counterexample, an effect ceiling and the visible public signatures. Freeze the project revision, alias map, module versions, source hashes, budget and capability profile. Permit either a human or a model to supply the same candidate format.

**Exit test** — A human can submit the greenhouse candidate entirely offline. A draft containing a second declaration, a top-level action or a different receiver fails before evaluation. The host computes the candidate identity from canonical source and the frozen request.

### 3. Verify behavior in isolation

Use the [parser](../../uypocessor/uypo_parser.py), [writer](../../uypocessor/uypo_writer.py) and [test harness](../../dictionaries/core/test_harness.uypo). Resolve dependencies and check name collisions, effects, defaults and nested calls. Start with `Pure` and `Read`. Reject unresolved effects and external operations. Run host-owned fixtures in a disposable workspace, then repeat from the same starting state. Capture the observed outputs, stalls and state differences for one trial.

**Exit test** — The greenhouse probe passes twice without a mutation. A candidate that always returns true, reads the wrong tank or delegates to `Water` fails. A generated assertion alone cannot establish success. The current preview facility is useful for trusted experiments. Untrusted execution needs separate resource and isolation controls.

### 4. Review and install locally

Extend the [console](../../uypocessor/__main__.py) to show the original request, full declaration, effect, dependency pins and actual trial results. Keep authoritative evidence and approval outside candidate-controlled bindings. Validate candidate and trial identities and recheck the workspace revision under the commit lock. On acceptance, journal only the approved definition. Leave execution of the original request to a separate user action.

**Exit test** — Rejection, an edited candidate, mixed trials or another writer's commit leaves the definition unavailable. After acceptance, the project reopens with the same definition and no additional model call. A second project cannot see it.

### 5. Promote a proven definition

Produce a reviewable change to a new version of the owning dictionary. Resolve project aliases in the owner's scope. In this example the owner uses `Relation Reservoir.Can_Water` and its own `Required` function. Carry the positive and negative fixtures into the module suite. Run old and new projects against their respective pins. Require a separate decision to publish or migrate.

**Exit test** — A fresh project can import the new version and ask the same question without a model. The original project can still replay its old version. Migrating a local extension cannot leave two competing definitions.

## First milestone

Implement stage 1 against the three greenhouse cases and a second domain such as `Systems.Stock`. Keep the grammar, existing dictionary files and successful evaluation paths stable. Measure success by whether the processor can explain **why** it stopped before adding a generator.
