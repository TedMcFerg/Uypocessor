# Master Dictionary v7

[Master_Dictionary 7.0.0](../dictionaries/core/master_dictionary_v7.uypo) turns the language rules into functions that a Uypocode program can query. It spans identity and imports, values, lookup, effects, recovery, input modes and review of a proposed relation.

The dictionary version is `7.0.0`. Its `Language = "6.1"` declaration identifies the source grammar. The implementation uses syntax shared with the original v6.0 parser. It has no dependencies or required host grants. Existing programs can keep their source, language declarations and import pins.

## Run the example

From the repository root, after installing the project requirements, run the [comparison](../examples/master_v7.uypo).

```sh
python -m uypocessor --run examples/master_v7.uypo --json
```

Or enter these lines in `python -m uypocessor`.

```uypo
Import Master_Dictionary@"7.0.0" as M
M.Specification()
M.Source_Profile("6.0")
M.Operations("List")
M.Check_Import("Systems", ["0.1.0", "0.2.0"], "0.1.0")
M.Diagnose("7.0", "Open", "Call", "Instance", "Absent", "Missing_Field")
```

The last query returns `Observation = "Missing_Relation"`, `Original_Reason = "Missing_Field"` and `Action = "Request_Relation_Draft"`. The caller supplies the syntax and lookup result. Changing the first argument to `"6.0"` or `"6.1"` preserves the stall. Loading the dictionary alone never changes how an ordinary failed call is handled.

## Use the original v6 console

Use a separate database for the original FIFO console. Its registry exposes names directly. Use a plain import and named arguments for structure construction. The newer console supports scoped imports and positional construction too.

```sh
python Uypo-cessor/processor.py --db legacy-v7.db --no-ollama --load dictionaries/core/master_dictionary_v7.uypo
```

```uypo
Import Master_Dictionary@"7.0.0"
Specification()
Diagnose("6.0", "Open", "Call", "Instance", "Absent", "Missing_Field")
Required_Checks("Read")
```

The v6 console and the newer journal use different SQLite formats. There is no database conversion step. The [original v6 specification](../Uypo-cessor/Uypocode_Master_Dictionary_v0_6.md) and [v7 draft](../drafts/v7/) remain available. The draft uses a different version pin and requires an explicit dictionary path.

## Distinguish a missing relation from a failed call

Suppose a tank has a `Water` relation but no `Can_Water` relation. A v6 evaluator can report `Missing_Field` for both a field read and an absent method. Pass the form, receiver kind, lookup state and original reason to `Diagnose`. The action depends on which operation the caller attempted.

| Program or observation | Profile | Mode | Recommended action |
| --- | --- | --- | --- |
| `Tank.Can_Water(6, 3)` is absent | 6.0 or 6.1 | Any | `Propagate_Stall` |
| Same missing call | 7.0 | Strict | `Propagate_Stall` |
| Same missing call | 7.0 | Guided | `Suggest_Existing_Composition` |
| Same missing call | 7.0 | Open | `Request_Relation_Draft` |
| `Tank.Pressure` is absent | 7.0 | Open | `Request_Clarification` |
| `Tank.Water(100, 3)` fails with `Insufficient_Water` | All | Any | `Propagate_Stall` |

## Query the contract

| Exports | Purpose |
| --- | --- |
| `Specification`, `Source_Profile`, `Check_Import` | Inspect the grammar, source policy and exact dependency selection. |
| `Vocabulary`, `Operations`, `Evaluation` | Discover value families, portable spellings, precedence and control flow. |
| `Resolution_Order`, `Lookup_Outcome` | Distinguish reads, calls, absent receivers, private names and non-callable values. |
| `Effect_Allows`, `Check_Access` | Check an effect ceiling, required capabilities and transaction restrictions. |
| `Input_Policy`, `Route`, `Diagnose` | Choose a response to a surface form or classified observation. Use `Diagnose` for version-aware decisions. |
| `Relation_Request`, `Candidate`, `Check`, `Review` | Record intent, source, examples, evidence and a decision for one trial. |
| `Required_Checks`, `Next_Step` | List required evidence and decide whether to revise, test, review or request installation. |

A proposed relation needs an example and a counterexample. For `Can_Water(6, 3)`, 18 liters should suffice and 17 should fail. Both calls must leave the tank unchanged. Only `Pure` and `Read` proposals qualify. A complete trial needs every required check exactly once. An acceptance must match the candidate and trial. Changes to the base revision or context make the proposal stale.

The returned actions are data. The host must verify evidence, approval and the current workspace before any installation. This dictionary never calls a model, executes a candidate, installs a relation or retries a failed operation.

## Compatibility checks

```sh
python -m unittest discover -s tests -p test_master_v7.py -v
python -m unittest discover -s tests -v
```

[Regression tests](../tests/test_master_v7.py) run the unchanged tank example in both consoles, exercise the review sequence, parse and reformat original v6 sources, and load four legacy dictionaries alongside v7. The tests also reopen a v6.0 project in the newer journal and check rollback, lazy recovery and quoted proposals. The [native contract cases](../tests/v7_contract.uypo) run against both the archived draft and the release through the Python suite.

For v6.0 modules, absent `Exports` and `Exports = All` expose directly declared functions and structures. Explicit `Exports = []` stays private. Supply only one copy of each name and version to a loader. Archival Markdown can contain independent examples, so use complete modules as library inputs.

For a missing key, `R.Get("Reading").Try(12)` returns `12` in a function defined in a v6.0 dictionary. The same expression returns `Null` in v6.1 and in the standalone runner's top-level workspace. An explicit `Reading = Null` returns `Null` in both. For portable behavior at the top level, check `R.Has("Reading")` before the lookup.
