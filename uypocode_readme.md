# Uypocode (v7.0.1)

**A lightweight, dual-surface modeling and semantic-execution language built for human–AI collaboration.**

Uypocode bridges the gap between human readability and LLM backend precision. Instead of forcing humans to write heavy boilerplate—or forcing AI agents to guess through loose, ambiguous prose—Uypocode provides a **Dual-Surface, Single-Core** architecture where **Precise English (CNL)** and **Canonical Uypocode** compile to the exact same semantic graph.

`master_dictionary_v7_0_1.uypo` is a drop-in, backwards-compatible contract supporting `Language = "6.0"`, `"6.1"`, and `"7.0"` programs without silently upgrading pins or altering legacy failure paths.

---

## Package Contents

| File | Role |
| :--- | :--- |
| `master_dictionary_v7_0_1.uypo` | Authoritative v7.0.1 language contract (Sections 0–6): kernel model, types, effects, Precise English CNL, LLM runtime protocol, and v7 relation review. |
| `README.md` | High-level orientation, architecture, compatibility matrix, and quick start (this file). |
| `TUTORIAL.md` | Step-by-step, hands-on lessons taking newcomers from their first `.uypo` block to writing dictionaries and using Precise English. |
| `LLM_NOTES.md` | Directives, runtime protocol, prompting templates, and guardrails for running or authoring Uypocode with AI models. |
| `Uypocode Dictionary Creation Guide.txt` *(optional companion)* | Authoring standard, composable submodule patterns (`*_Core` + `Default_*`), and pre-delivery audit checklist for building new dictionaries. |

---

## Core Architecture

### 1. Dual-Surface, Single-Core

| Layer | Role | Optimization |
| :--- | :--- | :--- |
| **Human Frontend** *(Precise English CNL)* | Authoring, querying, and refining models | Low friction, readable intent, deterministic compilation via `Core.English.Compile()` |
| **The Middle** *(Canonical v6/v7 Core)* | Shared source of truth (`Structure`, `Instance`, `Relation`, `Stall`) | Minimal syntax, symbolic identity, explicit state transitions |
| **LLM Backend** *(Agent Runtime Protocol)* | `Translator`, `Evaluator`, and `Collaborator` roles | Strict separation of execution vs. inference, epistemic guardrails, low token overhead |

### 2. The Three-Way Runtime Boundary & Object Model

Every entity in Uypocode is an **`Object`** with three independent dimensions: **`Identity`** (immutable handle), **`Contents`** (payload/docstring), and **`Metadata`** (typed fields, modifiers, contracts).

Execution is divided across three strict authorities:
* **Registry (Immutable Declarations):** Stores loaded `Dictionary`, `Structure`, `Relation`, and `Function` definitions. Loaded atomically and version-pinned per run.
* **Workspace (Mutable Runtime State):** Owns allocated instances, lexical bindings, `Snapshot` captures, active stalls, and pending proposals.
* **Host (Concrete Capabilities):** The runtime environment—either `Deterministic` (formal engine) or `Simulated` (LLM agent)—that gates concrete capabilities (`Emit`, `Capture`, `Clock`, `Random`, `File_Read`, `File_Write`, `Network`, `Semantic_Provider`, `External_Tool`).

> **Epistemic Boundary:** Declaring a concept in a dictionary never establishes empirical truth, grants host permissions, or turns conceptual models into physical facts.

---

## Language Profiles & Backwards Compatibility (`v7.0.1`)

Each program declares its own `Language` header (`"6.0"`, `"6.1"`, or `"7.0"`). Loading `Master_Dictionary` v7.0.1 preserves legacy semantics per profile:

| Feature / Behavior | `Language = "6.0"` | `Language = "6.1"` | `Language = "7.0"` |
| :--- | :--- | :--- | :--- |
| **Precise English CNL** | Supported | Supported | Supported |
| **Partial Values (`Approx`, `Band`, `Sketch`)** | No | Yes | Yes |
| **`When` Pattern Separators** | `,` | `,` and `\|` | `,` and `\|` |
| **Custom Pure/Read `.Inspect() -> Record`** | No (unshadowable) | Yes | Yes |
| **`not` Operator Precedence** | Unary (above `* / %`) | Above `and` | Above `and` |
| **Missing-Member Failure Codes** | `Unknown_Member` | `Unknown_Member` | `Missing_Field`, `Missing_Relation`, `Missing_Export` |
| **`Open` Mode on Missing Relation** | Exploratory `Semantic_Proposal` | Exploratory `Semantic_Proposal` | Section 6 `Request_Relation_Draft` |

*Tip: When authoring reusable libraries, `Language = "6.0"` is the maximum-portability default unless you specifically need v6.1 partial values or v7.0 relation review.*

---

## Quick Start: Canonical vs. Precise English

Both examples below compile to the exact same type constraints, default `Strict` mode, and `Write` effect contract.

### Canonical Uypocode
```uypocode
Structure Counter {
    "Counter state"
    Value: Number = 0
}

Relation Counter.Increment() -> Counter : Write {
    Self.Value = Self.Value + 1
    Self
}

C := Counter.New(Value = 2)
3.Times { C.Increment() }
```

### Precise English (CNL)
> Define a `Counter` structure representing "Counter state" with `Value`: Number = 0.
> Define a Write relation `Increment` on `Counter` returning `Counter`: increase its `Value` by 1; return itself.
> Create `C` as a new `Counter` with `Value` 2.
> Repeat 3 times: run `C.Increment`.

### Dictionary Header Example
```uypocode
// @uypo-kind: dictionary
Dictionary Plant_Signals {
    "Causal vocabulary for inter-plant chemical and electrical signaling"
    Version  = "1.0.0"
    Language = "6.0"
    Mode     = Strict
    Depends  = [Systems@"1.0.0"]
    Requires = ["Emit"]
    Exports  = [Signal, Channel, Communication_Event]

    Boundary {
        Models         = "Traceable records of plant signaling pathways and evidence status"
        Does_Not_Grant = ["Diffusion_Solver", "Clock", "Intentional_Plant_Language"]
    }
}
```

---

## Master Dictionary v7.0.1 Overview

`master_dictionary_v7_0_1.uypo` is organized into seven sections:

* **Section 0 — Kernel, Identity, Modules & Capabilities:** `Object` model, `Core` namespace, implicit `Session` module, atomic loading, `Source_Profile()`, and `Capabilities()`.
* **Section 1 — Ontology, Values, Structures & Core Operations:** Value vs. Instance semantics, single inheritance, `Snapshot`/`Diff`/`Restore`, inference modes, and `Operations()`.
* **Section 2 — Relations, Resolution, Effects & Access:** Dot-operator `Resolution_Order()`, `Lookup_Outcome()`, `Compat_Reason()`, and the orthogonal `Pure < Read < Write` + `External` effect lattice.
* **Section 3 — Grammar, Evaluation, Control Flow & Epistemic Controls:** Scoping (`:=` vs `=`), scoped pronouns (`Self`, `It`, `Item`, `Index`), `If`/`When`/loops, `Try`/`On_Stall`, `Must`, and `Transaction`.
* **Section 4 — The Precise English Bridge (CNL) & Diagnosis:** `CNL_Rules()`, `CNL_Operators()`, `CNL_Forms()`, `Input_Policy()`, `Route()`, and version-aware `Diagnose()`.
* **Section 5 — Workspace Budgets & LLM Agent Runtime Protocol:** Resource budgets (`Max_Steps`, `Max_Call_Depth`, `Max_Allocations`), `Stall_Policy` (`Halt`/`Continue`), and the three LLM agent roles.
* **Section 6 — v7 Controlled Relation Extension & Review Protocol:** Evidence-gated `Relation_Request`, `Candidate`, `Check`, `Review`, `Required_Checks()`, and `Next_Step()` for `Language = "7.0"` in `Mode = Open`.

---

## Where to Go Next

* **Learning Uypocode as a human?** Start with [`TUTORIAL.md`](./TUTORIAL.md).
* **Running or authoring Uypocode with an LLM?** Load `master_dictionary_v7_0_1.uypo` and [`LLM_NOTES.md`](./LLM_NOTES.md) into your model's context.

---

## Quick Glossary

| Term | Meaning |
| :--- | :--- |
| **`Stall`** | Ordinary recoverable suspension (missing data, type mismatch, missing capability, budget exceeded). Short-circuits and is caught by `Try`/`On_Stall`. |
| **`Productive_Stall`** | Intentional, non-failing open boundary or irreducible tension carrying `Reason` and `Yield`. Passes through `Try` untouched and commits in `Transaction`. |
| **`Semantic_Proposal`** | Boxed candidate inference produced in `Guided` or `Open` mode. Inert until explicitly approved with `.Accept()`. |
| **`Boundary.Does_Not_Grant`** | Active negative guardrail listing capabilities, empirical claims, or side effects a dictionary refuses to grant. |
| **`Host.Profile`** | Active execution mode: `Deterministic` (formal engine) or `Simulated` (LLM agent; must report status as `Simulated`, never `Completed`). |
| **`Snapshot`** | Immutable deep value copy of an Instance's fields for `.Diff()` auditing and `.Restore()` rollback. |