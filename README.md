# Uypocessor

Uypocessor runs Uypocode 6.1 from the command line or Python. A project defines its vocabulary, rules and starting state in `.uypo` files. The same processor can allocate farm supplies, model a greenhouse or order tasks by prerequisite.

[Master Dictionary v7](docs/master_dictionary_v7.md) runs on both v6 consoles. Import it with `Import Master_Dictionary@"7.0.0" as M` in the standalone runner. The [example](examples/master_v7.uypo) compares how v6 and v7 handle a missing relation.

## Quick start

Use Python 3.11 or newer from the repository root. The examples run locally without a model.

```sh
python -m pip install -r requirements.txt
python -m uypocessor --run examples/farm_haven_fence.uypo --json
python -m uypocessor --run examples/release_plan.uypo --json
python -m uypocessor --list-dicts
```

The fence starts with an uncertain estimate of 42–48 boards. Measuring 11 panels at four boards each gives a demand of 44. The script records the evidence and moves 44 boards, leaving 2 in the barn.

The release plan uses [Dependency_Planning](dictionaries/modeling/dependency_planning.uypo) to compute independent groups. Writing notes and building can start together. Verification follows the build. Publishing waits for verification and notes. The dictionary detects missing prerequisites, duplicate tasks and cycles before returning a plan.

## Try a persistent project

```sh
python -m uypocessor --project examples/greenhouse --schema
python -m uypocessor --project examples/greenhouse --run scripts/water.uypo --preview
python -m uypocessor --project examples/greenhouse --run scripts/water.uypo --json
python -m uypocessor --project examples/greenhouse --run scripts/shortage.uypo --json
python -m uypocessor --project examples/greenhouse --eval "Tank.Liters"
```

On a fresh workspace the tank starts at 40 liters. The preview calculates the change without saving it. Watering six beds takes 18 liters. The shortage script intentionally exits with status 1 and `Insufficient_Water`. Its first withdrawal rolls back too. The final query returns 22.

`--run` resolves files relative to the selected project. `--db :memory:` gives one fresh session. With neither a project nor a database path, the processor also runs in memory. Use an explicit `--db` to keep separate experiments.

## Make your own project

1. Create a folder containing `dictionaries/` and, optionally, `start.uypo`. See the [greenhouse dictionary](examples/greenhouse/dictionaries/irrigation.uypo) and its [startup file](examples/greenhouse/start.uypo).
2. Put one dictionary in each library file. Declare its version, language, exports and boundary. Put project commands outside the dictionary folder. Use pinned imports for dependencies and list them under `Depends` when useful. A dependency declaration establishes load order. An explicit import gives the code a name to use.
3. Run `python -m uypocessor --project PATH`. Use `:dicts` to discover modules, `:schema` to inspect visible signatures or `:run scripts/example.uypo` to run a file. Add `--dict-path PATH` for each additional shared library.

This complete session uses only the built-in library. Enter each line at the console.

```uypo
Import Systems@"0.1.0" as S
Bin := S.Default_Stock("Bin", "parts", 12)
S.Assess_Supply(Bin, 10..16)
Bin.Advance(S.Flow.New(Outflow = 4))
Bin.Level
```

The range produces an uncertain assessment. The explicit outflow changes the level to 8. To import selected names, use `Import Systems@"0.1.0".{Stock, Flow}`. The console exposes only the chosen names. Aliases and transitive dependencies stay local to their import scope. If multiple versions are available, pin the one you want.

## Diagnose a missing relation

Run a lookup against the greenhouse in memory. This intentionally exits with status 1 because the relation is absent.

```sh
python -m uypocessor --project examples/greenhouse --db :memory: --language 7.0 --mode Open --eval "Tank.Can_Water(6, 3)" --json
```

The [resolver](uypocessor/relation_resolver.py) preserves the original stall. The additional [resolution](docs/master_dictionary_v7.md#capture-a-missing-operation) identifies `Irrigation.Reservoir.Can_Water` and reports the v7 policy for the call.

[Relation discovery](docs/relation_discovery.md) first looks for existing expressions. Here it suggests `Tank.Liters >= Garden.Required(6, 3)` from the first check in `Water`. Suggestions are advisory. No model runs, no water is consumed and the call stays unresolved.

If you want a reusable definition after reviewing those suggestions, [draft a relation](docs/relation_generator.md) with `:relation` in a v7 Open console or `Processor.generate_relation` in Python. Supply a declaration yourself or request one from local Ollama. The generator returns a candidate and its required checks. It never runs or installs the declaration.

[Validate the draft](docs/relation_validator.md) with `:validate` or `Processor.validate_relation`. Supply two independent test cases. The validator runs them in disposable workspaces, checks for changes through aliases and repeats each test from the journal. A passing trial requests review. The original call stays unresolved.

[Review a validated relation](docs/relation_reviewer.md) with `:review Accept` or `:review Reject`, or call `Processor.review_relation`. A decision applies to one candidate and trial in this session. Acceptance requests a separate installation step. The processor leaves the dictionary, journal and original call unchanged.

## Input and review

- Files and batch expressions use strict Uypocode by default. The console and `--guided --eval` also accept precise English such as `What is Tank.Liters?`. Loose shorthand such as `Structure Table : legs=4, top=flat` produces a deferred sketch.
- `:preview Tank.Water(2, 3)` evaluates against current state and discards the changes. A failed file also discards its bindings, mutations, imports and buffered output.
- To experiment with language input, run `python -m uypocessor --project examples/greenhouse --ollama-model ornith-1.5:9b` with an installed local model. The `:ask` command sends your request, visible names, types and public dictionary signatures to the local Ollama endpoint on port 11434. It displays the proposed Uypocode and previews it. Use `:accept` or `:reject`. A changed workspace invalidates the proposal.
- The standard host grants buffered `Emit` only. A dictionary's `Requires` metadata does not grant capabilities. Operations requiring external tools or a semantic provider remain unavailable to deterministic code. Use trusted projects and databases. This interpreter is not a security sandbox.

## Python interface

```python
from uypocessor.processor import Processor

with Processor("examples/greenhouse", db=":memory:") as processor:
    result = processor.run("scripts/water.uypo")
    assert result.ok and result.value["Left"] == 22
    assert not processor.run("scripts/shortage.uypo").ok
    assert processor.execute("Tank.Liters").value == 22
```

The JSON interface returns `ok`, `value`, `stall`, `emitted`, `surface` and `revision`. Successful batch commands exit with 0. A stall exits with 1. The default budget is 50,000 evaluation steps per submission. Adjust it with `--max-steps`.

## State and compatibility

Project startup initializes a new SQLite journal at `.uypocessor/workspace.db`. Every successful submission, including a query, stores canonical input, a seed for stable object IDs, the step budget and loaded dictionary versions and hashes. Reopening a project replays this history in order with output suppressed. This preserves logic closures and snapshot identity. Startup and rollback time grow with history length. Keep the journal private because it contains source text. Select a fresh `--db` when changing initialization or a pinned dictionary. A preview discards the submitted command after project initialization.

The [original v6 console](Uypo-cessor/readme.md) remains available with its own FIFO queue, confidence gate and SQLite format. Run `python Uypo-cessor/processor.py --db legacy.db --no-ollama` to try it separately. Keep the v6 and v6.1 databases separate. There is no automatic migration or background model sweep in the v6.1 runner.

The [standalone language core](uypocessor/) and [shared dictionary library](dictionaries/README.md) were adapted from [Uyportal fbfb8fa](https://github.com/TedMcFerg/Uyportal/tree/fbfb8faee52950d6b9f5b35bb81b89519f144dfd/uyportal). Uypocessor has no runtime dependency on that repository, its server, or its world data.

## Kernel home folder, arbitrary `.uypo` loading & external RPG mode

Uypocessor now ships with its own self-contained processor home layout (`kernel/`, `dictionaries/`, `workspace/`):

- `kernel/kernel_manifest.json` declares the default `general` kernel runtime (`kernel/runtime_kernel.uypo`), built-in dictionary paths, catalog lookup paths (`catalog/`, fallback `../Dictionaries`), `kernels/`, `uypos/`, `workspace/`, guardrails, and prompt templates (`kernel/prompts/`).
- Boot into the streamlined **Human Boot Launcher** whenever no `.uypo` program is loaded yet (compact status header with `[1] Run a Uypo`, `[2] Resume Workspace`, `[3] Switch Kernel`, `[0] Quit`):

```sh
python -m uypocessor
python -m uypocessor --boot --kernel strict
```

- Use the extensive **Machine Interface** (`uypocessor.machine_interface` / `--machine` / `external_cli`) when other programs, scripts, or agents need full structured access to discovery, kernel inspection/switching, catalog queries, add-on scaffolding, session RPC, or batch execution:

```sh
python -m uypocessor --machine --action capabilities
python -m uypocessor --machine --action status
python -m uypocessor --machine --request "{\"action\": \"list_uypos\", \"kind\": \"app\"}"
python -m uypocessor --machine --stream
python -m uypocessor.machine_interface --no-ollama --stream
```

- Quick one-off query flags also remain available (`--list-kernels`, `--list-uypos`, `--catalog "search feedback"`).

- Selectable kernel profiles live in [kernels/](kernels/README.md) (`general`, `strict`, `builder`, `world`, `inquiry`), and runnable `.uypo` programs/apps live in [uypos/](uypos/README.md).
- Load any `.uypo` file, `World_Manifest.json`, or world folder directly from the Uypocessor CLI:

```sh
python -m uypocessor --home . --load /path/to/program.uypo --db workspace/session.db
python -m uypocessor --home . --load /path/to/World_Manifest.json --provider gemini --model gemini-2.5-flash --db workspace/haven.db
```

- Defaults to local Ollama (`ornith-1.5:9b`). Supported LLM providers (`--provider` or `provider:model` syntax): `ollama`, `openai` (and OpenAI-compatible endpoints via `--api-base` / `UYPOCESSOR_API_BASE`), `gemini`, `anthropic`, and `none` / `--no-ollama` (offline deterministic fallback).
- Plug directly into Animals' `play.py --external` over JSON stdin/stdout envelopes:

```sh
python play.py World_Manifest.json --external "python -m uypocessor.external_cli --dir /path/to/Uypocessor" --save haven.db
```

## Verification

```sh
python -m unittest discover -s tests -v
python -m uypocessor --run tests/dictionary_cases.uypo --json
python -m uypocessor.uypo_parser --selftest
python -m uypocessor.uypo_loader --selftest
python -m uypocessor.evaluator --selftest
python -m uypocessor.uypo_writer --selftest
python Uypo-cessor/uypo_parser.py --selftest
```

The console and relation generation tests simulate Ollama responses. The test suite runs offline.
