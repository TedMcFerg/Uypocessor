# Uypocessor — Uypocode v6 FIFO Cognitive Processor

Uypocessor is a standalone, SQLite-backed **Uypocode v6** runtime that pairs a deterministic Lark LALR(1) parser and local Python evaluator with a confidence-gated local LLM adapter (`ornith-1.5:9b` via Ollama). It is built around a persistent **FIFO instruction queue** and a machine-oriented **SQLite WAL workspace**, letting deterministic Uypocode v6 and Precise English (CNL) commands execute in Python at zero LLM token cost while routing ambiguous or natural-language input through a Lark-verified semantic loop.

---

## Architecture

```text
  Incoming Input (Canonical v6 / Precise English / Natural Prose / .uypo / .md)
                                     │
                                     ▼
            [ 1. Soft CLI Pre-Normalizer & Lark LALR(1) Parser ]
                   (uypo_parser.py + soft_normalize_cli_input)
                      ├── Valid Canonical / CNL ──────────┐
                      └── Natural Prose (Guided/Open) ────┤
                                                          ▼
         ┌────────────────────────────────────────────────────────────────┐
         │              SQLite Machine Workspace (workspace.db)           │
         │                                                                │
         │  instruction_queue (FIFO) ──► state_envelopes & bindings       │
         │  registry_modules & structures │ snapshots (append-only)       │
         │  epistemic_records (Stalls / Productive_Stalls / Proposals)    │
         │  execution_log (append-only, trigger-protected)                │
         └───────────────────────────────┬────────────────────────────────┘
                                         │ Pop oldest Pending seq (FIFO)
                                         ▼
                           [ 2. Router & Context Slicer ]
                    (Focus_Pointer steers project_for_llm() slice)
                        ┌────────────────┴────────────────┐
          deterministic_local                       llm_semantic
            (0 LLM tokens)                      (ornith-1.5:9b JSON)
                        │                                 │
                        ▼                                 ▼
          [ Python Seed Evaluator ]           [ Confidence Gate (>= 0.50) ]
           • Types, Effects, Budgets            ├── < Threshold -> Productive_Stall
           • SAVEPOINT Transactions             │     (revisited by Passive Sweeper)
           • Snapshots / Diff / Restore         └── >= Threshold -> Lark Loopback
                        │                             (up to 3 syntax retries)
                        │                                 │
                        │                   Accepted -> Re-enqueue as LLM_Feedback
                        └────────────────┬────────────────┘
                                         ▼
                     [ Atomic SQLite Commit + Audit Log ]

```



---

## Core Mechanics

* **Dual-Surface, Zero-Token Fast Path:** `uypo_parser.py` compiles both Canonical Uypocode v6 and a deterministic subset of Precise English (CNL) into frozen, span-annotated ASTs. In `guided` or `open` CLI modes, `processor.py` also applies a lightweight single-line normalizer (e.g., `Save X = 5`, `What is X?`, `Increase Tank.Level by 2`) before Lark parsing so routine operations bypass the LLM entirely.


* **Normalized Confidence Gate & Lark Loopback:** Natural-language inputs that do not parse deterministically are routed to `OrnithConfidenceProvider` (`ornith-1.5:9b`). The model returns a normalized confidence score (`0.0–1.0`) alongside candidate Canonical v6 code or a direct conversational reply. Any proposed Uypocode action must pass **Lark loopback verification** before touching the Workspace; syntax failures automatically requeue for up to 3 refinement passes before settling as a `Productive_Stall`.


* **Focus Pointer & Focused Context Slicer:** A persistent `Focus_Pointer` instance (`Address`, `Label`, `Description`, `Pinned`) tracks the active binding, instance, or stall and appears in the REPL prompt (`uypo[Label]>`). When the registry exceeds the prompt character budget, `build_focused_slice()` uses the `Focus_Pointer` to keep `Boundary.Does_Not_Grant` guardrails and relevant structure schemas inside the LLM slice while stripping function bodies.


* **Productive Stalls & Passive Background Sweeper:** Ambiguous or underspecified inputs accumulate in a `Clarification_Chunk` stored as a persistent `Productive_Stall` instead of crashing or forcing a guess. A background daemon thread (`uypo-passive-sweeper`) wakes up after 12 seconds of inactivity (configurable via `--idle-sec`) to passively re-evaluate open `Productive_Stall` records against updated workspace state. Fresh unrelated commands can supersede prior fragments so old stalls do not poison new turns.


* **Silent Action Commits:** With `quiet` mode enabled by default, committed workspace mutations (declarations, bindings, field writes, snapshots, restores, deletes) execute silently unless `Host.Emit(...)` or a conversational answer produces output, keeping interactive sessions uncluttered.


* **Append-Only Auditability & Transactional Rollback:** `Transaction { ... }` blocks map onto SQLite `SAVEPOINT`s (blocking `Host.Emit` inside transactions and rolling back automatically on any unhandled `Stall` or failed `Must`). Database triggers forbid `UPDATE` and `DELETE` on `execution_log` and `snapshots`, raising `Ledger_History_Rewrite`.



---

## Project Layout

Note: Two dictionary filenames below use the prefixes visible in the project folder; adjust them if your exact local suffix differs.

| Path | Category | Role |
| --- | --- | --- |
| `processor.py` | Runtime | FIFO cognitive processor host, Python seed evaluator, `OrnithConfidenceProvider`, passive sweeper, and Rich REPL |
| `uypo_parser.py` | Runtime | Standalone Lark LALR(1) parser, post-lexer, CNL fast-path compiler, canonical pretty-printer, route classifier, and AST prompt projector |
| `workspace_db.py` | Runtime | SQLite WAL persistence layer, FIFO `instruction_queue`, checksummed `state_envelopes`, epistemic store, and Markdown debug dumper |
| `workspace.db` | Data | Live SQLite WAL workspace database |
| `Uypocode_Master_Dictionary_v0_6.md` | Core Spec | Uypocode v6.0 Master Dictionary specification |
| `uypocode_processor_kernel_bootstrap.md` | Core Spec | `Processor_Kernel` bootstrap dictionary (`Focus_Pointer`, `Confidence_Gate`, `Clarification_Chunk`) |
| `Host_Broker.md` | Infrastructure Dict | Capability dispatch, proposal confirmation gate, and turn-budget governance |
| `Persistence_Bridge.md` | Infrastructure Dict | SQLite state envelope, ledger cursor, and immutability contracts |
| `Uypocode_Computer_Basics.md` | Infrastructure Dict | Filesystem, JSON/Base64/SHA-256, structured time, HTTP, allowlisted processes, and collection primitives |
| `uypocode_memory_store_dictionary_v1_0.md` | Infrastructure Dict | Memory store dictionary (v1.0) |
| `uypocode_attention_router_dictionary_v*.md` | Infrastructure Dict | Attention router dictionary |
| `uypocode_test_harness_dictionary_v1_0.md` | Infrastructure Dict | Test harness dictionary (v1.0) |
| `entity_epistemics_dictionary_v0_1_0.md` | Epistemic / Domain Dict | Entity epistemics and provenance tracking (`Source_Record`, `Ledger_Diff`) |
| `uypocode_evidence_and_inquiry_diction*.md` | Epistemic / Domain Dict | Evidence and inquiry modeling dictionary |
| `Uypocode_Emotions_Dictionary_v1.0.md` | Epistemic / Domain Dict | Zero-dependency relational emotional processing submodule (`Affective_Core`) |
| `Uypocode_Character_Suit_Dictionary v1.md` | Epistemic / Domain Dict | Persona / character suit modeling dictionary (v1) |
| `Uypocode_Systems_Dictionary_v0_1.md` | Legacy / Earlier Dict | Systems modeling dictionary (v0.1) |
| `Uypocode_Recursion_Dictionary_v0_1.md` | Legacy / Earlier Dict | Recursion & strange-loop modeling dictionary (v0.1) |
| `debug.md` | Diagnostics | Debug notes / rendered workspace snapshot |
| `Uypocessor.zip`, `Old Files/`, `__pycache__/` | Artifacts | Packaged snapshot, archived files, and Python bytecode cache

 |

---

## Requirements & Setup

* **Python:** 3.10+ (uses PEP 604 union types and walrus expressions)


* **Python Packages:** `lark` and `rich`


* **Optional Local LLM:** [Ollama](http://localhost:11434) running `ornith-1.5:9b` (or another JSON-capable model specified via `--ollama-model`)



```bash
pip install lark rich

# Verify the standalone parser grammar, CNL compiler, and AST projector
python uypo_parser.py --selftest

```



---

## Running the Processor

```bash
# Default interactive REPL (SQLite workspace.db + Ollama ornith-1.5:9b + threshold 0.50)
python processor.py --db workspace.db

# Run completely offline (deterministic Canonical v6 + CNL only; natural prose held as Productive_Stalls)
python processor.py --db workspace.db --no-ollama

# Auto-load one or more .uypo files, .md dictionaries (extracts ```uypocode blocks), or folders on startup
python processor.py --db workspace.db --load Uypocode_Emotions_Dictionary_v1.0.md --load Uypocode_Computer_Basics.md

# Manual FIFO stepping with verbose action output and human proposal confirmation
python processor.py --db workspace.db --manual --quiet-off --confirm-proposals

```



### CLI Flags (`processor.py`)

| Flag | Default | Description |
| --- | --- | --- |
| `--db <path>` | `workspace.db` | SQLite machine workspace file |
| `--ollama-model <name>` | `ornith-1.5:9b` | Local Ollama model name (pass `off`/`none` or use `--no-ollama` to disable) |
| `--no-ollama` | `False` | Run fully offline without Ollama |
| `--ollama-url <url>` | `http://localhost:11434` | Base URL for the local Ollama API |
| `--mode <strict|guided|open>` | `guided` | CLI parsing/strictness mode (`strict` rejects non-canonical/non-CNL input immediately) |
| `--threshold <0.0..1.0>` | `0.50` | Normalized `Confidence_Gate` threshold for executing LLM-translated actions |
| `--quiet-off` | `False` | Print return dicts for silent workspace actions (bindings, writes, declarations) |
| `--confirm-proposals` | `False` | Hold verified LLM proposals as `Waiting_Proposal` until approved with `:accept <id>` |
| `--idle-sec <seconds>` | `12.0` | Idle time before the background sweeper revisits a persistent `Productive_Stall` |
| `--no-sweep` | `False` | Disable the passive background `Productive_Stall` sweeper |
| `--manual` | `False` | Enqueue instructions without auto-draining; advance manually via `:step` or `:run` |
| `--load <path>` | `[]` | Repeatable flag to load a `.uypo` file, `.md` file, or directory on startup

 |

### Standalone Parser CLI (`uypo_parser.py`)

```bash
python uypo_parser.py --selftest
python uypo_parser.py path/to/file.uypo --ast
python uypo_parser.py path/to/file.uypo --canonical
python uypo_parser.py path/to/file.uypo --route
python uypo_parser.py path/to/file.uypo --project --max-chars 2400
python uypo_parser.py --dump-grammar > uypocode_v6.lark

```



---

## Interactive REPL Commands

Multiline blocks (such as `Dictionary`, `Structure`, `Relation`, or `Transaction` declarations) buffer automatically until `{` and `}` brace depth returns to zero.

| Command | Action |
| --- | --- |
| `:load <file|dir>` | Load a `.uypo` file, a `.md` file (extracting fenced ````uypocode` / ````uypo` blocks), or all `.uypo`/`.md` files in a directory |
| `:focus [addr label desc | pin | unpin | clear]` | Inspect, set, pin/unpin, or reset the `Focus_Pointer` (passing an existing instance binding resolves to its `instance_id`) |
| `:threshold [0..1]` | Show or update `Confidence_Threshold` and `Confidence_Gate.Threshold` |
| `:mode [strict|guided|open]` | Show or switch CLI strictness mode |
| `:quiet [on|off]` | Toggle silent action commits |
| `:confirm [on|off]` | Toggle manual `:accept` confirmation for confidence-passed LLM proposals |
| `:sweep [now|on|off]` | Trigger an immediate `Productive_Stall` sweep or toggle the background sweeper |
| `:clear` | Detach the active `Clarification_Chunk` buffer (prior `Productive_Stall` rows remain persisted in SQLite) |
| `:step` / `:run` | Pop and execute one FIFO item (`:step`) or drain the entire pending queue (`:run`) |
| `:queue` | Display the 20 newest `instruction_queue` rows |
| `:logs` | Display the 20 most recent append-only `execution_log` events |
| `:state` | Print the current `Focus_Pointer`-weighted registry and workspace slice |
| `:stalls` | List all persistent `Productive_Stall` records with confidence scores and reasons |
| `:proposals` | List pending `Semantic_Proposal` records awaiting approval |
| `:accept <id>` / `:reject <id>` | Approve (re-enqueueing verified Canonical v6 into the FIFO queue) or reject a pending proposal |
| `:dump [out.md]` | Render a full human-readable Markdown snapshot of `workspace.db` (defaults to `workspace_dump.md`) |
| `:quit` (or `:q`, `:exit`) | Stop the background sweeper and exit the REPL

 |

---

## Input Surfaces & Examples

### 1. Canonical Uypocode v6 (0 LLM Tokens)

```uypocode
Structure Tank {
    Level    : Number = 0
    Capacity : Number = 10
}

Relation Tank.Fill(Amount: Number) -> Tank : Write {
    Must (Self.Level + Amount) <= Self.Capacity Else "Overflow"
    Self.Level = Self.Level + Amount
    Self
}

T := Tank.New(Level = 2)
Base := T.Snapshot(Label = "Initial")
T.Fill(5)
Host.Emit(T.Diff(Base))

```



### 2. Precise English & Soft CLI Shortcuts (0 LLM Tokens)

```text
Create T as a new Tank with Level 2, Capacity 10.
Increase T.Level by 3.
Save Threshold_Note = "Nominal"
What is T.Level?
Inspect T.
Restore T from Base.

```



### 3. Guided Natural Prose (Confidence-Gated Ollama)

* **Clear intent (`confidence >= 0.50`):** Translated to Canonical v6, verified by Lark, and re-enqueued into the FIFO queue (or queued for `:accept` if `--confirm-proposals` is active).


* **Conversational question (`confidence >= 0.50`, empty `action_uypo`):** Emits a concise reply without mutating workspace state.


* **Underspecified fragment (`confidence < 0.50`):** Held as a persistent `Productive_Stall` (`pstl-...`) and focused via `Focus_Pointer`; follow-up fragments append to the active chunk until confidence clears the threshold or the passive sweeper resolves it.



---

## SQLite Workspace Schema (`workspace.db`)

All state lives in a single WAL-mode SQLite file managed by `workspace_db.py`:

| Table | Purpose |
| --- | --- |
| `meta` | Monotonic workspace `tick` counter |
| `registry_modules` | Loaded dictionaries/structures/callables keyed by `(module_name, version)` with SHA-256 hash and AST JSON |
| `structures` | Compiled structure schemas, single-inheritance `parent_name`, mode, and `: Extensible` / `: Read_Only` / `: Abstract` flags |
| `instruction_queue` | Persistent strict-FIFO queue (`Pending`, `Running`, `Done`, `Stalled`, `Waiting_Proposal`, `Rejected`) |
| `state_envelopes` | Live workspace instances (`inst-...`) with canonical JSON payloads, 16-char SHA-256 checksums, and soft-delete `tombstoned` flags |
| `bindings` | Top-level session bindings (including `Focus_Pointer`, `Confidence_Gate`, `Confidence_Threshold`, and `Last_Stall`) |
| `epistemic_records` | First-class `Stall` (`stl-...`), `Productive_Stall` (`pstl-...`), and `Semantic_Proposal` (`prop-...`) records |
| `snapshots` | Immutable point-in-time instance captures (`snap-...`) — protected by `BEFORE UPDATE`/`BEFORE DELETE` triggers |
| `execution_log` | Append-only audit trail of every enqueue, commit, stall, refinement, and proposal event — protected by `BEFORE UPDATE`/`BEFORE DELETE` triggers

 |

---

## Operational Notes & Current Boundaries

* **Loading Markdown Dictionaries:** `:load` extracts only fenced ````uypocode` or ````uypo` blocks from `.md` files. Earlier v0.1 dictionaries (such as `Uypocode_Systems_Dictionary_v0_1.md` and `Uypocode_Recursion_Dictionary_v0_1.md`) predate the v6 grammar and will stall on strict parsing unless migrated to v6 syntax.


* **Built-In Host Capabilities:** The current Python seed evaluator directly implements `Host.Emit(...)` and `Workspace.Stalls()`, while other `Host.*` calls (such as `Host.Invoke_Tool(...)`, `Host.Now()`, or filesystem/network hooks referenced by `Computer_Basics` and `Host_Broker`) return `Stall(Reason = "Missing_Capability")` until wired into the host dispatch table in `processor.py`.


* **Execution Budget:** Each deterministic queue item is bounded by `max_steps = 5000` (configurable on `UypoProcessor`) to prevent runaway loops.



Would you like me to export this as a downloadable `README.md` file or trim/expand any specific section (such as adding a guide for wiring new `Host.Invoke_Tool` handlers for `Computer_Basics` or `Host_Broker`)?