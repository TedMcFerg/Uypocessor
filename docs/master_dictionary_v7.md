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

The last query returns `Observation = "Missing_Relation"`, `Original_Reason = "Missing_Field"` and `Action = "Request_Relation_Draft"`. The caller supplies the syntax and lookup result. Changing the first argument to `"6.0"` or `"6.1"` recommends `Suggest_Existing_Composition` in Open mode. Loading the dictionary alone never changes how an ordinary failed call is handled.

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
| `Tank.Can_Water(6, 3)` is absent | 6.0 or 6.1 | Strict | `Propagate_Stall` |
| Same missing call | 6.0 or 6.1 | Guided or Open | `Suggest_Existing_Composition` |
| Same missing call | 7.0 | Strict | `Propagate_Stall` |
| Same missing call | 7.0 | Guided | `Suggest_Existing_Composition` |
| Same missing call | 7.0 | Open | `Request_Relation_Draft` |
| `Tank.Pressure` is absent | 7.0 | Open | `Request_Clarification` |
| `Tank.Water(100, 3)` fails with `Insufficient_Water` | All | Any | `Propagate_Stall` |

## Capture a missing operation

The [resolver](../uypocessor/relation_resolver.py) runs when normal lookup exhausts the fields, relations, inherited members and built-ins of a live instance. It receives the parsed call site before argument evaluation. A failed submission still rolls back and retains its v6 stall. Only an unhandled lookup miss adds a separate `resolution` to the returned failure.

```python
from uypocessor.processor import Processor

with Processor("examples/greenhouse", db=":memory:", language="7.0", mode="Open") as p:
    result = p.execute("Tank.Can_Water(Beds, Per_Bed = Rate)")
    assert result.stall["reason"] == "Missing_Field"
    miss = result.resolution
    assert miss.observation == "Missing_Relation"
    assert miss.receiver_type == "Irrigation.Reservoir"
    assert miss.arguments[1].source == "Rate"
    assert miss.action == "Request_Relation_Draft"
    assert p.revision == miss.base_revision
```

The defaults are `language="6.1"` and `mode="Strict"`. The CLI equivalents are `--language` and `--mode`. These govern diagnosis only. The existing `--guided` flag controls input parsing. A nested call or deferred block can narrow the active profile. Calling a v6.1 reservoir from v7 Open is allowed. Entering a v6.1 function keeps the code inside that function on its legacy policy.

The frozen record includes the caller, effective language and mode, receiver identity, owning type and version, member, canonical source, one-based span in the parsed code, argument syntax, caller effect, transaction status and pre-submission revision. A session structure uses `Session` and `0.0.0-draft`. The source may contain literals from the call. Keep diagnostics private. A failed submission may have created temporary receivers that no longer exist after rollback.

The resolver never retries, evaluates missing-call arguments, grants effects, creates candidates or contacts a model. The recommendation is advisory. A known failure such as `Insufficient_Water`, a denied access, or a user-created `Stall(Reason = "Missing_Field")` carries no lookup evidence.

## Query the contract

| Exports | Purpose |
| --- | --- |
| `Specification`, `Core_Model`, `Source_Profile`, `Check_Import`, `Capabilities` | Inspect the grammar, source policy and exact dependency selection. |
| `Vocabulary`, `Structure_Modifiers`, `Operations`, `Evaluation`, `Epistemic_Rules` | Discover value families, portable spellings, precedence and control flow. |
| `Resolution_Order`, `Lookup_Outcome` | Distinguish reads, calls, absent receivers, private names and non-callable values. |
| `Effect_Allows`, `Check_Effect_Set`, `Check_Access` | Check an effect ceiling, required capabilities and transaction restrictions. |
| `CNL_Rules`, `Input_Policy`, `Route`, `Diagnose`, `Runtime_Protocol` | Choose a response to a surface form or classified observation. Use `Diagnose` for version-aware decisions. |
| `Relation_Request`, `Candidate`, `Check`, `Review` | Record intent, source, examples, evidence and a decision for one trial. |
| `Required_Checks`, `Validate_Relation_Candidate`, `Next_Step` | List required evidence and decide whether to revise, test, review or request installation. |

A proposed relation needs an example and a counterexample. For `Can_Water(6, 3)`, 18 liters should suffice and 17 should fail. Both calls must leave the tank unchanged. Only `Pure` and `Read` proposals qualify. A complete trial needs every required check exactly once. An acceptance must match the candidate and trial. Changes to the base revision or context make the proposal stale.

The returned actions are data. The host must verify evidence, approval and the current workspace before any installation. This dictionary never calls a model, executes a candidate, installs a relation or retries a failed operation.

## Compatibility checks

The expanded contract and the earlier release share the same version label. Fresh workspaces load the expanded contract. Journals pinned to the [earlier source](../compat/master_dictionary_v7_6747a12.uypo) keep that exact dictionary for replay and subsequent imports. In those workspaces the older `M.Diagnose` retains its original legacy stall policy. The host resolver uses the expanded rules independently. Use a fresh database to try the expanded contract without altering an existing journal.

```sh
python -m unittest discover -s tests -p test_master_v7.py -v
python -m unittest discover -s tests -p test_relation_resolver.py -v
python -m unittest discover -s tests -v
```

[Regression tests](../tests/test_master_v7.py) run the unchanged tank example in both consoles, exercise the review sequence, parse and reformat original v6 sources, and load four legacy dictionaries alongside v7. The tests also reopen a v6.0 project in the newer journal and check rollback, lazy recovery and quoted proposals. The [native contract cases](../tests/v7_contract.uypo) run against both the archived draft and the release through the Python suite.

For v6.0 modules, absent `Exports` and `Exports = All` expose directly declared functions and structures. Explicit `Exports = []` stays private. Supply only one copy of each name and version to a loader. Archival Markdown can contain independent examples, so use complete modules as library inputs.

For a missing key, `R.Get("Reading").Try(12)` returns `12` in a function defined in a v6.0 dictionary. The same expression returns `Null` in v6.1 and in the standalone runner's top-level workspace. An explicit `Reading = Null` returns `Null` in both. For portable behavior at the top level, check `R.Has("Reading")` before the lookup.
