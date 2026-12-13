# Shared Uypocode 6.1 dictionaries

Use `python -m uypocessor --list-dicts --json` at the repository root for the full exported names. Import only the modules you need. To inspect active boundaries and signatures, enter `:schema` in the console.

| Dictionary | Version | What it computes or represents |
| --- | --- | --- |
| [Master_Dictionary](core/master_dictionary_v7.uypo) | 7.0.0 | [Language rules, v6 compatibility, missing calls and relation review](../docs/master_dictionary_v7.md) |
| [Computer_Basics](core/computer_basics.uypo) | 1.0.0 | Queues, stacks, sets, bounded sequences and reproducible draws |
| [Test_Harness](core/test_harness.uypo) | 1.0.0 | Fixtures, expected stalls, assertions and per-case results |
| [Processor_Kernel](core/processor_kernel.uypo) | 0.1.0 | FIFO scheduling, attention budgets and advisory confidence decisions |
| [Host_Broker](core/host_broker.uypo) | 2.0.0 | Host capability checks and budget accounting |
| [Persistence_Bridge](core/persistence_bridge.uypo) | 2.0.0 | Snapshot metadata, schema checks and restoration to the original instance |
| [Systems](modeling/systems.uypo) | 0.1.0 | Stocks, capacity, flows, transfers and uncertain supply |
| [Recursion](modeling/recursion.uypo) | 0.1.0 | Bounded feedback, convergence, folds and cascades |
| [Dependency_Planning](modeling/dependency_planning.uypo) | 1.0.0 | Prerequisite validation, ready tasks and topological layers |
| [Evidence_And_Inquiry](cognitive/evidence_and_inquiry.uypo) | 1.0.0 | Evidence sources, support, challenges, falsifiers and audits |
| [Entity_Epistemics](cognitive/entity_epistemics.uypo) | 0.1.0 | Provenance, confidence, alternatives and stress tests |
| [Attention_Router](cognitive/attention_router.uypo) | 1.0.0 | Focus, salience, interruptions and bounded windows |
| [Memory_Store](cognitive/memory_store.uypo) | 1.0.0 | Working, episodic and semantic memory with provenance |
| [Emotions](cognitive/emotions.uypo) | 1.0.0 | Relational appraisal and affect state |
| [Character_Suit](cognitive/character_suit.uypo) | 1.0.0 | Character profiles, voice constraints and session state |

## Portability

The two version 2.0.0 interfaces replace the original portal-specific host dispatch and room storage APIs. The Python runner owns SQLite persistence. A Uypocode program can inspect its host grants and work with snapshots without a database path or a SQL capability.

`Processor_Kernel` models a scheduling policy you can experiment with inside Uypocode. Its classification results are data. The standalone console always requires explicit approval of local model drafts. `Character_Suit` works offline for profiles and local state. Its external semantic operations require a separately granted provider.

## Extending the library

Keep reusable algorithms under this directory and project terminology in the project's own `dictionaries/` folder. Give each module a unique name and version. Export constructors, functions and structures that callers need. Relations on an exported structure are invoked through its instances. Helper functions stay private.

The [native suite](../tests/dictionary_cases.uypo) shows fixtures and assertions for success and failure. The [greenhouse](../examples/greenhouse/) shows a new project adding behavior with no Python changes.
