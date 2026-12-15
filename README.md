# Uypocessor

A minimal, deterministic, folder-first Uypocode processor (`v6.1` / `v7.0 Open`) with a thin, provider-agnostic LLM agent loop.

## Design

- **Folder-first**: Mount one or more folders (`--folder PATH`, repeatable, or `UYPOCESSOR_FOLDERS`). Uypocessor discovers `.uypo` dictionaries and scripts automatically and runs `start.uypo` in the first folder if present.
- **Deterministic core**: Strict lexical scoping, effect checks (`Pure`/`Read`/`Write`), atomic `Transaction` rollback, `Snapshot`/`Diff`/`Restore`, v6.1 imprecision (`~x`, `a..b`, `c +- s`, `Sketch`), SHA-256 module pinning, and an append-only SQLite replay journal.
- **Open mode by default**: Missing instance relations stall cleanly and return a structured `missing_relation` diagnostic (`receiver_type`, `member`, `arity`, `arguments`, `call_source`, `span`) ready for an LLM or future synthesis step.
- **LLM does the NL/planning work**: `Agent` connects any LLM provider (Ollama, OpenAI-compatible, Gemini, Anthropic - stdlib HTTP only) to the exact deterministic toolset (`list_dicts`, `describe_dict`, `schema`, `state`, `query`, `preview`, `execute`, `run`, `undo`).
- **One dependency**: `lark`. Everything else uses the Python 3.11+ standard library.

## Quick start

```sh
pip install -e .

# Evaluate Uypocode directly
python -m uypocessor --eval "X := 2 + 3; X * 4" --json

# Mount one or more folders of .uypo dictionaries & scripts
python -m uypocessor -f path/to/dictionaries -f path/to/project --list-dicts
python -m uypocessor -f path/to/project --db workspace.db --run scripts/step.uypo --json

# Dry-run without committing
python -m uypocessor -f path/to/project --db workspace.db --eval "Tank.Water(2, 3)" --preview --json

# Run an LLM agent over mounted folders
python -m uypocessor -f path/to/dictionaries -f path/to/project --provider ollama:ornith-1.5:9b --agent "Check the tank and water 2 beds"

# Machine NDJSON pipe
python -m uypocessor -f path/to/project --stdio
```

## Python API

```python
from uypocessor import Uypocessor, Agent, create_llm

with Uypocessor(folders=["path/to/project", "path/to/dictionaries"], db="workspace.db") as proc:
    res = proc.execute("Tank.Water(6, 3)")
    assert res.ok
    print(proc.query("Tank.Liters").value)
    proc.undo()

    # Optional LLM agent over the same deterministic session
    agent = Agent(proc, create_llm("ollama:ornith-1.5:9b"))
    turn = agent.run("How much water is left?")
    print(turn.reply)
```

## Verification

```sh
python -m unittest discover -s tests -v
```
