## Uypocode Master Dictionary — Specification v6.0

### Section 0.0: Kernel, Modules & Capabilities

---

#### 0.1 Specification Conventions & Epistemic Scope

* **Normative Keywords:** **MUST** and **MUST NOT** define mandatory requirements; **SHOULD** defines a recommended default with explicit exceptions; **MAY** defines optional behavior.
* **Single Core, Dual Surface:** Every canonical v6 construct has a deterministic **Precise English** equivalent (defined in Section 4.0 and previewed in §0.8). Both surfaces compile to the same internal semantic graph.
* **Epistemic Boundary:** Uypocode is a language for modeling structure, state, relations, and uncertainty. Declaring a concept in a dictionary never establishes empirical truth, grants host permissions, or turns philosophical models into verified facts.

---

#### 0.2 Core Model

Every entity in Uypocode is an **Object** defined by three independent dimensions:

| Dimension | Role | Rules |
| --- | --- | --- |
| **Identity** | Unique handle (`Path` or `Instance_ID`) | Immutable once created. Renaming or aliasing does not change identity; identical contents do not merge identity. |
| **Contents** | Primary payload (value, description, or body) | Immutable on registered declarations; mutable on runtime instances unless marked `Read_Only`. |
| **Metadata** | Typed fields, contracts, and annotations | Governed by schema, mutability, and mode rules (Section 1.0). |

The system maintains a strict three-way boundary:

1. **Registry (Immutable Declarations):** Stores loaded `Dictionary`, `Structure`, `Relation`, and `Function` definitions. Once committed, registered declarations are immutable (append-only for new versions).
2. **Workspace (Mutable Runtime State):** Stores allocated instances, lexical bindings, snapshots, and active stalls.
3. **Host (Concrete Capabilities):** The runtime environment (deterministic engine, tool runtime, or LLM backend) that supplies concrete facilities—such as I/O, clocks, numeric profiles, files, or semantic inference—independently of what any dictionary declares.

---

#### 0.3 Kernel Primitives & The `Core` Namespace

The `Core` namespace is preloaded at startup, immutable, and permanently reserved. User dictionaries **MUST NOT** claim `Core` or shadow reserved kernel operations.

| Category | Core Symbols | Role |
| --- | --- | --- |
| **Root** | `Object` | Abstract ancestor of all structures and values |
| **Values** | `Number`, `Text`, `Boolean`, `Null`, `List`, `Record`, `Reference`, `Logic`, `Callable` | Built-in data and executable types |
| **Epistemic & State** | `Stall`, `Productive_Stall`, `Semantic_Proposal`, `Snapshot` | Suspended execution, open questions, candidate inferences, and immutable state captures |
| **Services** | `Workspace`, `Host`, `English` | Runtime state handle, capability/profile handle, and Controlled Natural Language compiler |

`Core` symbols are visible everywhere without an explicit import unless shadowed by a local lexical binding (reserved operations remain unshadowable; see Section 2.0).

---

#### 0.4 Symbolic Namespaces & Module Scoping

Uypocode v6 uses **symbolic-first addressing**. Canonical identity is a dot-delimited semantic path rather than a manually assigned numeric address:

```text
<Module>.<Symbol>
<Module>.<Submodule>.<Symbol>

```

* **Identifier Grammar:** Identifiers start with a Unicode letter and continue with letters, digits, or `_`. Identifiers are **case-sensitive** (`Stock` and `stock` are distinct).
* **Lexical Resolution Order:** Unqualified names resolve in strict order:
1. Innermost lexical block (`Local`)
2. Enclosing function, relation, or structure scope
3. Current module declarations
4. Directly imported symbols
5. `Core` namespace


* **Optional Registry IDs:** Source code **SHOULD NOT** hardcode numeric addresses. A host, compiler, or archival registry **MAY** attach an auto-generated, read-only `: Registry_ID` metadata field for serialization or indexing.
* **Implicit `Session` Module:** For lightweight authoring and interactive LLM sessions, top-level declarations written outside a `Dictionary` block automatically register into an ephemeral module named `Session` (`Version = "0.0.0-draft"`, `Mode = Strict`, `Exports = All`). Distributed or reusable libraries **MUST** use an explicit `Dictionary` declaration.

---

#### 0.5 Dictionary Declarations & Imports

A **Dictionary** is Uypocode's unit of modularity, versioning, and epistemic scope. Inside a `Dictionary` block, bare fields bind directly to the dictionary without repeating its name.

```uypocode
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

**Header Contract & Defaults:**

| Field | Required | Default | Meaning |
| --- | --- | --- | --- |
| *Leading Text* | No | `""` | Human-readable purpose stored as the dictionary's `Contents` |
| `Version` | Release only | `"0.0.0-draft"` | Semantic version (`Major.Minor.Patch`) |
| `Language` | Release only | `"6.0"` | Target Master Dictionary specification version |
| `Mode` | No | `Strict` | Default inference mode (`Strict`, `Guided`, `Open`) for contained declarations |
| `Depends` | No | `[]` | Pinned dictionary dependencies (`Name@"Version"`) |
| `Requires` | No | `[]` | Host capability tokens needed to execute effectful operations in this module |
| `Exports` | Release only | `All` (in draft) / explicit list (in release) | Public symbols exposed to importers; unlisted symbols remain module-private |
| `Boundary` | Recommended | *None* | Explicit separation of what the module models vs. what it does not grant |

**Import Forms:**

```uypocode
Import Systems@"1.0.0"               // Import module exports under Systems.<Symbol>
Import Plant_Signals as Plants       // Alias namespace to prevent collision or shorten paths
Import Systems.{Stock, Flow}         // Selective unqualified import into current module scope

```

* **No Transitive Leakage:** Importing `A` when `A` depends on `B` does **not** expose `B`'s symbols or relations to the caller. Dependencies must be imported directly to be used directly.
* **Namespace Collisions:** Two loaded modules **MUST NOT** claim the same root namespace without an explicit `as <Alias>`. Unaliased collisions reject the load atomically.

---

#### 0.6 Capability Boundaries & Host Profiles

A dictionary's vocabulary is strictly separated from a host's execution power.

**Standard Host Capability Tokens:**

| Token | Grants Access To |
| --- | --- |
| `"Emit"` | Standard output / formatted display |
| `"Capture"` | Interactive user input (`Capture`, `Prompt`) |
| `"Clock"` | Wall-clock timestamps (`Created_At`, `Captured_At`) |
| `"Random"` | Nondeterministic or stochastic generation |
| `"File_Read"` / `"File_Write"` | Local file system access |
| `"Network"` | External network or API requests |
| `"Semantic_Provider"` | `Guided` and `Open` inference (`Semantic_Proposal` generation) |
| `"External_Tool"` | Host-registered external compute engines or solvers |

**Enforcement Rules:**

1. **Graceful Inspection:** If a dictionary declares `Requires = ["Clock", "Diffusion_Solver"]` and the Host lacks them, the dictionary **MAY** still load for structural modeling and inspection. However, invoking any operation that exercises an unavailable capability **MUST** return an ordinary `Stall(Reason = "Missing_Capability", Capability = <Name>)`.
2. **Negative Boundary Guardrail:** Entries in `Boundary.Does_Not_Grant` serve as active constraints for LLM agents and tooling. An agent **MUST NOT** fabricate, simulate as empirical fact, or silently substitute any capability or claim listed in `Does_Not_Grant`.
3. **Host Execution Profiles:** Every run declares its active `Host.Profile`:
* **`Deterministic`:** Evaluated by a formal runtime engine enforcing exact state transitions and host bindings.
* **`Simulated`:** Evaluated by an LLM agent reasoning over the specification without a deterministic host engine. Under `Simulated`, the agent **MUST** enforce all type, mode, and stall rules honestly, **MUST NOT** claim `External` capabilities it cannot actually invoke, and **MUST** report run outcomes as `Simulated` rather than `Completed`.



---

#### 0.7 Atomic Loading & Registration Rules

Loading a dictionary or program unit follows a strict all-or-nothing contract:

1. **Parse:** Validate canonical syntax (or compile Precise English into canonical AST) and record source spans.
2. **Resolve Dependencies:** Verify all `Depends` entries match pinned versions and contain **no cyclic module dependencies**. (Mutual references *within* the same module are allowed via forward reference `->`.)
3. **Check Namespaces & Capabilities:** Reject unaliased root collisions; record available vs. missing `Requires` capabilities in `Host` diagnostics.
4. **Commit Atomically:** Install the validated module into the immutable Registry. Any failure in steps 1–3 rejects the entire loading unit with zero partial definitions committed.
5. **Version Locking:** Once a module is loaded into an active run, its version and exported symbol heads are pinned for the duration of that run.

---

#### 0.8 Precise English Surface (Section 0.0 Forms)

The following controlled English patterns map deterministically to Section 0.0 canonical syntax. An LLM Translator **MUST** compile these forms directly without generating a `Semantic_Proposal`:

| Precise English Form | Canonical v6 Compilation |
| --- | --- |
| *"Define dictionary `<Name>` [version `<V>`] for `<Purpose>`."* | `Dictionary <Name> { "<Purpose>" Version = "<V>" }` |
| *"Import `<Module>` [version `<V>`] [as `<Alias>`]."* | `Import <Module>[@"<V>"] [as <Alias>]` |
| *"Import `<A>` and `<B>` from `<Module>`."* | `Import <Module>.{<A>, <B>}` |
| *"Require host capability `<Cap>`."* | `Requires = ["<Cap>"]` (appended to active module header) |
| *"Boundary: models `<X>`; does not grant `<Y>`."* | `Boundary { Models = "<X>" Does_Not_Grant = ["<Y>"] }` |
| *"Export `<A>` and `<B>`."* | `Exports = [<A>, <B>]` |

**Round-Trip Example:**

> **Precise English:** Define dictionary Weather version 0.2.0 for "Local atmospheric state". Import Systems version 1.0.0. Require host capability Clock. Boundary: models "Qualitative weather snapshots"; does not grant "Numerical forecast solver".

Compiles deterministically to:

```uypocode
Dictionary Weather {
    "Local atmospheric state"
    Version  = "0.2.0"
    Language = "6.0"
    Depends  = [Systems@"1.0.0"]
    Requires = ["Clock"]

    Boundary {
        Models         = "Qualitative weather snapshots"
        Does_Not_Grant = ["Numerical_Forecast_Solver"]
    }
}

```

---


## Uypocode Master Dictionary — Specification v6.0

### Section 0.0: Kernel, Modules & Capabilities

---

#### 0.1 Specification Conventions & Epistemic Scope

* **Normative Keywords:** **MUST** and **MUST NOT** define mandatory requirements; **SHOULD** defines a recommended default with explicit exceptions; **MAY** defines optional behavior.
* **Single Core, Dual Surface:** Every canonical v6 construct has a deterministic **Precise English** equivalent (defined in Section 4.0 and previewed in §0.8). Both surfaces compile to the same internal semantic graph.
* **Epistemic Boundary:** Uypocode is a language for modeling structure, state, relations, and uncertainty. Declaring a concept in a dictionary never establishes empirical truth, grants host permissions, or turns philosophical models into verified facts.

---

#### 0.2 Core Model

Every entity in Uypocode is an **Object** defined by three independent dimensions:

| Dimension | Role | Rules |
| --- | --- | --- |
| **Identity** | Unique handle (`Path` or `Instance_ID`) | Immutable once created. Renaming or aliasing does not change identity; identical contents do not merge identity. |
| **Contents** | Primary payload (value, description, or body) | Immutable on registered declarations; mutable on runtime instances unless marked `Read_Only`. |
| **Metadata** | Typed fields, contracts, and annotations | Governed by schema, mutability, and mode rules (Section 1.0). |

The system maintains a strict three-way boundary:

1. **Registry (Immutable Declarations):** Stores loaded `Dictionary`, `Structure`, `Relation`, and `Function` definitions. Once committed, registered declarations are immutable (append-only for new versions).
2. **Workspace (Mutable Runtime State):** Stores allocated instances, lexical bindings, snapshots, and active stalls.
3. **Host (Concrete Capabilities):** The runtime environment (deterministic engine, tool runtime, or LLM backend) that supplies concrete facilities—such as I/O, clocks, numeric profiles, files, or semantic inference—independently of what any dictionary declares.

---

#### 0.3 Kernel Primitives & The `Core` Namespace

The `Core` namespace is preloaded at startup, immutable, and permanently reserved. User dictionaries **MUST NOT** claim `Core` or shadow reserved kernel operations.

| Category | Core Symbols | Role |
| --- | --- | --- |
| **Root** | `Object` | Abstract ancestor of all structures and values |
| **Values** | `Number`, `Text`, `Boolean`, `Null`, `List`, `Record`, `Reference`, `Logic`, `Callable` | Built-in data and executable types |
| **Epistemic & State** | `Stall`, `Productive_Stall`, `Semantic_Proposal`, `Snapshot` | Suspended execution, open questions, candidate inferences, and immutable state captures |
| **Services** | `Workspace`, `Host`, `English` | Runtime state handle, capability/profile handle, and Controlled Natural Language compiler |

`Core` symbols are visible everywhere without an explicit import unless shadowed by a local lexical binding (reserved operations remain unshadowable; see Section 2.0).

---

#### 0.4 Symbolic Namespaces & Module Scoping

Uypocode v6 uses **symbolic-first addressing**. Canonical identity is a dot-delimited semantic path rather than a manually assigned numeric address:

```text
<Module>.<Symbol>
<Module>.<Submodule>.<Symbol>

```

* **Identifier Grammar:** Identifiers start with a Unicode letter and continue with letters, digits, or `_`. Identifiers are **case-sensitive** (`Stock` and `stock` are distinct).
* **Lexical Resolution Order:** Unqualified names resolve in strict order:
1. Innermost lexical block (`Local`)
2. Enclosing function, relation, or structure scope
3. Current module declarations
4. Directly imported symbols
5. `Core` namespace


* **Optional Registry IDs:** Source code **SHOULD NOT** hardcode numeric addresses. A host, compiler, or archival registry **MAY** attach an auto-generated, read-only `: Registry_ID` metadata field for serialization or indexing.
* **Implicit `Session` Module:** For lightweight authoring and interactive LLM sessions, top-level declarations written outside a `Dictionary` block automatically register into an ephemeral module named `Session` (`Version = "0.0.0-draft"`, `Mode = Strict`, `Exports = All`). Distributed or reusable libraries **MUST** use an explicit `Dictionary` declaration.

---

#### 0.5 Dictionary Declarations & Imports

A **Dictionary** is Uypocode's unit of modularity, versioning, and epistemic scope. Inside a `Dictionary` block, bare fields bind directly to the dictionary without repeating its name.

```uypocode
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

**Header Contract & Defaults:**

| Field | Required | Default | Meaning |
| --- | --- | --- | --- |
| *Leading Text* | No | `""` | Human-readable purpose stored as the dictionary's `Contents` |
| `Version` | Release only | `"0.0.0-draft"` | Semantic version (`Major.Minor.Patch`) |
| `Language` | Release only | `"6.0"` | Target Master Dictionary specification version |
| `Mode` | No | `Strict` | Default inference mode (`Strict`, `Guided`, `Open`) for contained declarations |
| `Depends` | No | `[]` | Pinned dictionary dependencies (`Name@"Version"`) |
| `Requires` | No | `[]` | Host capability tokens needed to execute effectful operations in this module |
| `Exports` | Release only | `All` (in draft) / explicit list (in release) | Public symbols exposed to importers; unlisted symbols remain module-private |
| `Boundary` | Recommended | *None* | Explicit separation of what the module models vs. what it does not grant |

**Import Forms:**

```uypocode
Import Systems@"1.0.0"               // Import module exports under Systems.<Symbol>
Import Plant_Signals as Plants       // Alias namespace to prevent collision or shorten paths
Import Systems.{Stock, Flow}         // Selective unqualified import into current module scope

```

* **No Transitive Leakage:** Importing `A` when `A` depends on `B` does **not** expose `B`'s symbols or relations to the caller. Dependencies must be imported directly to be used directly.
* **Namespace Collisions:** Two loaded modules **MUST NOT** claim the same root namespace without an explicit `as <Alias>`. Unaliased collisions reject the load atomically.

---

#### 0.6 Capability Boundaries & Host Profiles

A dictionary's vocabulary is strictly separated from a host's execution power.

**Standard Host Capability Tokens:**

| Token | Grants Access To |
| --- | --- |
| `"Emit"` | Standard output / formatted display |
| `"Capture"` | Interactive user input (`Capture`, `Prompt`) |
| `"Clock"` | Wall-clock timestamps (`Created_At`, `Captured_At`) |
| `"Random"` | Nondeterministic or stochastic generation |
| `"File_Read"` / `"File_Write"` | Local file system access |
| `"Network"` | External network or API requests |
| `"Semantic_Provider"` | `Guided` and `Open` inference (`Semantic_Proposal` generation) |
| `"External_Tool"` | Host-registered external compute engines or solvers |

**Enforcement Rules:**

1. **Graceful Inspection:** If a dictionary declares `Requires = ["Clock", "Diffusion_Solver"]` and the Host lacks them, the dictionary **MAY** still load for structural modeling and inspection. However, invoking any operation that exercises an unavailable capability **MUST** return an ordinary `Stall(Reason = "Missing_Capability", Capability = <Name>)`.
2. **Negative Boundary Guardrail:** Entries in `Boundary.Does_Not_Grant` serve as active constraints for LLM agents and tooling. An agent **MUST NOT** fabricate, simulate as empirical fact, or silently substitute any capability or claim listed in `Does_Not_Grant`.
3. **Host Execution Profiles:** Every run declares its active `Host.Profile`:
* **`Deterministic`:** Evaluated by a formal runtime engine enforcing exact state transitions and host bindings.
* **`Simulated`:** Evaluated by an LLM agent reasoning over the specification without a deterministic host engine. Under `Simulated`, the agent **MUST** enforce all type, mode, and stall rules honestly, **MUST NOT** claim `External` capabilities it cannot actually invoke, and **MUST** report run outcomes as `Simulated` rather than `Completed`.



---

#### 0.7 Atomic Loading & Registration Rules

Loading a dictionary or program unit follows a strict all-or-nothing contract:

1. **Parse:** Validate canonical syntax (or compile Precise English into canonical AST) and record source spans.
2. **Resolve Dependencies:** Verify all `Depends` entries match pinned versions and contain **no cyclic module dependencies**. (Mutual references *within* the same module are allowed via forward reference `->`.)
3. **Check Namespaces & Capabilities:** Reject unaliased root collisions; record available vs. missing `Requires` capabilities in `Host` diagnostics.
4. **Commit Atomically:** Install the validated module into the immutable Registry. Any failure in steps 1–3 rejects the entire loading unit with zero partial definitions committed.
5. **Version Locking:** Once a module is loaded into an active run, its version and exported symbol heads are pinned for the duration of that run.

---

#### 0.8 Precise English Surface (Section 0.0 Forms)

The following controlled English patterns map deterministically to Section 0.0 canonical syntax. An LLM Translator **MUST** compile these forms directly without generating a `Semantic_Proposal`:

| Precise English Form | Canonical v6 Compilation |
| --- | --- |
| *"Define dictionary `<Name>` [version `<V>`] for `<Purpose>`."* | `Dictionary <Name> { "<Purpose>" Version = "<V>" }` |
| *"Import `<Module>` [version `<V>`] [as `<Alias>`]."* | `Import <Module>[@"<V>"] [as <Alias>]` |
| *"Import `<A>` and `<B>` from `<Module>`."* | `Import <Module>.{<A>, <B>}` |
| *"Require host capability `<Cap>`."* | `Requires = ["<Cap>"]` (appended to active module header) |
| *"Boundary: models `<X>`; does not grant `<Y>`."* | `Boundary { Models = "<X>" Does_Not_Grant = ["<Y>"] }` |
| *"Export `<A>` and `<B>`."* | `Exports = [<A>, <B>]` |

**Round-Trip Example:**

> **Precise English:** Define dictionary Weather version 0.2.0 for "Local atmospheric state". Import Systems version 1.0.0. Require host capability Clock. Boundary: models "Qualitative weather snapshots"; does not grant "Numerical forecast solver".

Compiles deterministically to:

```uypocode
Dictionary Weather {
    "Local atmospheric state"
    Version  = "0.2.0"
    Language = "6.0"
    Depends  = [Systems@"1.0.0"]
    Requires = ["Clock"]

    Boundary {
        Models         = "Qualitative weather snapshots"
        Does_Not_Grant = ["Numerical_Forecast_Solver"]
    }
}

```

---

### Section 1.0: Ontology & Values

---

#### 1.1 Value Taxonomy & Primitives

Every runtime datum in Uypocode is either an **Immutable Value** (compared by content via `==`) or a **Workspace Instance** (an identity-bearing entity created from a `Structure`, compared by handle identity).

| Type | Kind | Literal Syntax | Semantics & Rules |
| --- | --- | --- | --- |
| `Number` | Value | `42`, `-7`, `3.14` | Signed decimal/floating-point numeric value. |
| `Text` | Value | `"hello"`, `""` | Immutable UTF-8 character sequence; supports `\n`, `\t`, `\"`, `\\`. |
| `Boolean` | Value | `True`, `False` | Strict truth values. Other types **MUST NOT** implicitly coerce to `Boolean`. |
| `Null` | Value | `Null` | Explicit absence of a value. Distinct from `False`, `0`, `""`, and `Stall`. |
| `List` | Value | `[1, 2, 3]`, `[]` | Ordered, 0-indexed sequence. Value-semantic (operations return updated lists; no hidden shared mutation). |
| `Record` | Value | `(A = 1, B = "x")`, `()` | Unordered key-value map with identifier keys. Value-semantic; keys are unique. |
| `Reference` | Value | `-> Target` | First-class pointer to a declaration (`-> Stock`) or runtime instance without copying or evaluating it. |
| `Logic` | Value | `{ ... }` | Unevaluated statement block capturing its enclosing lexical scope; passed to control flow or stored as a rule. |
| `Callable` | Value | `-> Fn`, `-> Type.Rel` | Reference to an invocable `Function` or `Relation`. |
| `Snapshot` | Value | *(via `.Snapshot()`)* | Immutable point-in-time capture of an Instance's fields and schema version. |
| `Stall` | Value | *(via `Stall(...)`)* | Ordinary suspended computation carrying a reason and resume context. |
| `Productive_Stall` | Value | *(via `Productive_Stall(...)`)* | Non-failing, persistent open boundary or load-bearing paradox. |
| `Semantic_Proposal` | Value | *(via `Guided`/`Open`)* | Boxed candidate inference awaiting explicit acceptance or rejection. |
| `Instance` | Identity | *(via `Struct.New(...)`)* | Mutable (unless `: Read_Only`) runtime object instantiated from a `Structure`. |

**Type Annotations:**

* **`T`** — Requires an exact value of type `T` or an instance in `T`'s lineage (`List<T>` constrains list elements; bare `List` means `List<Any>`).
* **`T?`** — Nullable shorthand accepting either `T` or `Null`.
* **`Any`** — Accepts any non-`Stall` value. (Accepting a `Stall` explicitly requires `Stall` or `Inspect`; see Section 3.0.)

---

#### 1.2 Structures (Immutable Blueprints)

A **Structure** defines an immutable ontological template in the Registry. Inside a `Structure` block, bare field names bind directly to the structure without repeating its name.

```uypocode
Structure Plant_Organ : Extensible {
    "Functional plant subsystem belonging to an individual plant"
    Parent_Plant: Plant? = Null
    Organ_Type: Text = "Unspecified"
    Local_State: Record = ()
}

Structure Leaf extends Plant_Organ {
    "Above-ground organ capable of sensing and volatile emission"
    Organ_Type = "Leaf"              // Overrides inherited default
    Damage_Level: Number = 0
    Volatile_Profile: Record = ()
}

```

**Structure Header Modifiers (`:`):**
Behavioral metadata lives on the structure header rather than as reserved field names, preventing collisions with domain fields (such as a thermostat having a `Mode` field):

| Modifier | Default | Effect |
| --- | --- | --- |
| `Strict` / `Guided` / `Open` | Inherits module `Mode` (default `Strict`) | Sets the inference policy for instances of this structure (§1.4). |
| `Extensible` | `False` (closed schema) | Allows undeclared fields to be added to instances at runtime. Without it, writing an undeclared field triggers an ordinary `Stall`. |
| `Read_Only` | `False` | Instances become immutable immediately after `.New(...)` completes. |
| `Abstract` | `False` | Serves only as a base blueprint; calling `.New(...)` directly triggers an ordinary `Stall`. |

**Field Declaration Rules:**

1. **Forms:**
* `Field: Type = Default` — Typed field with default value.
* `Field: Type` — Required typed field (must be supplied in `.New(...)` or instantiation stalls with `Missing_Field`).
* `Field = Default` — Inferred type from non-`Null` default (or `Any` if initialized to `Null`).
* `Field` (inside a `Structure` with no type/default) — Required untyped (`Any`) field.


2. **Single Inheritance (`extends`):** A Structure **MAY** extend at most one parent Structure. The child inherits all parent fields, modifiers (except `Abstract`), and attached relations. Child declarations **MAY** override parent default values and **MAY** narrow a field's type (e.g., `Any` → `Number`, `Text?` → `Text`), but **MUST NOT** widen or contradict an inherited type.
3. **Composition Over Multiple Inheritance:** Multi-aspect entities (such as a system containing sub-layers or organs) **SHOULD** compose other structures via typed fields rather than multiple inheritance.
4. **Domain Tags:** Non-behavioral descriptors or ontological markers (e.g., `Measurable`, `Persistent`) are stored cleanly as metadata fields or boolean fields rather than untyped bare words, ensuring typos never silently become metadata.

---

#### 1.3 Instances, Identity & Equality

Instances are created in the **Workspace** via `<Structure>.New(...)` using named field arguments:

```uypocode
L1 := Leaf.New(Damage_Level = 2)
L2 := Leaf.New(Damage_Level = 2)
Ref := L1

```

**Instantiation Contract:**

1. Populate all declared fields (inherited first, then child) with defaults.
2. Apply named arguments from `.New(...)`, validating types and checking schema rules (unknown keys stall unless `: Extensible`).
3. Verify no required fields remain unset; otherwise return `Stall(Reason = "Missing_Field", Field = <Name>)`.
4. Allocate a unique, immutable `Instance_ID` in the Workspace and return the handle.

**Identity vs. Equality:**

* **Value Equality (`==`, `!=`):**
* For **Values** (`Number`, `Text`, `Boolean`, `Null`, `List`, `Record`, `Snapshot`, `Stall`), `==` performs deep structural comparison (`[1, 2] == [1, 2]` is `True`).
* For **Instances**, `==` compares identity handles (`L1 == L2` is `False`; `L1 == Ref` is `True`). To compare field contents between two distinct instances, use `L1.Diff(L2)` or `L1.Content_Equals(L2)`.


* **Strict Identity (`Identical`):** `A.Identical(B)` returns `True` if and only if `A` and `B` reference the exact same Workspace handle or immutable declaration.

**Built-In Instance Operations:**

| Operation | Effect | Behavior |
| --- | --- | --- |
| `Inst.Is(Struct)` | `Pure` | `True` if `Inst` was instantiated directly from `Struct`. |
| `Inst.Is_Lineage(Struct)` | `Pure` | `True` if `Inst` is an instance of `Struct` or any descendant via `extends`. |
| `Inst.Field("Name")` | `Read` | Dynamic field read by `Text` name (stalls if absent). |
| `Inst.Copy()` | `Write` | Allocates a new Instance with a fresh `Instance_ID` and shallow-copied fields. |
| `Inst.DeepCopy()` | `Write` | Recursively clones the Instance and any owned sub-Instances, preserving cycle graphs. |
| `Inst.Delete()` | `Write` | Marks the Instance tombstoned in Workspace; subsequent dereferencing stalls with `Deleted_Instance`. |

---

#### 1.4 Inference Modes (`Strict`, `Guided`, `Open`)

An object's **Mode** governs how the runtime and LLM backend respond when a field, relation, or Precise English clause does not match a registered declaration:

| Mode | Unknown Field / Relation | Ambiguous English Parse | LLM Backend Authority |
| --- | --- | --- | --- |
| **`Strict`** *(default)* | Immediate ordinary `Stall` | Immediate ordinary `Stall` | Deterministic mapping & evaluation only. Zero speculative inference. |
| **`Guided`** | Emits `Semantic_Proposal` bounded by module schema & `Boundary` | Emits `Semantic_Proposal` with candidate parses | May suggest relations/mappings consistent with declared structures; **MUST NOT** execute without explicit `.Accept()`. |
| **`Open`** | Emits `Semantic_Proposal` using broad semantic reasoning | Emits `Semantic_Proposal` | Free association and exploratory synthesis permitted, still boxed as `Semantic_Proposal` and constrained by `Boundary.Does_Not_Grant`. |

* **Safety Invariant:** Neither `Guided` nor `Open` may silently mutate Workspace state, bypass `Read_Only`, or fabricate missing `External` host capabilities. Inference proposes; the user or an explicit policy commits.

---

#### 1.5 Epistemic Values (`Stall`, `Productive_Stall`, `Semantic_Proposal`)

Epistemic states are first-class immutable values rather than untyped crash strings. (Their execution propagation and resolution rules are governed by Section 5.0.)

* **`Stall` (Ordinary Suspension):** Represents an incomplete, blocked, or invalid step that can potentially be resolved by supplying data, permissions, or code.
```uypocode
Stall(
    Reason = "Missing_Field",
    Source = "Leaf.New",
    Detail = "Required field 'Parent_Plant' was not provided",
    Resume_Hint = "Supply Parent_Plant = <Plant instance>"
)

```


* **`Productive_Stall` (Intentional Open Boundary):** Represents a deliberate philosophical boundary, irreducible self-reference, or load-bearing tension that **MUST NOT** be treated as a failure or silently "solved" by an LLM.
```uypocode
Productive_Stall(
    Reason = "Subject_Equals_Object",
    Yield  = "Iterative self-modeling",
    Notes  = "The map that includes itself remains one step behind the territory"
)

```


* Unlike an ordinary `Stall`, a `Productive_Stall` **does not** mark a run as failed, **does not** trigger error propagation, and persists as a valid inspectable field value.


* **`Semantic_Proposal` (Candidate Inference):** Represents a non-committed interpretation produced in `Guided` or `Open` mode.
```uypocode
Semantic_Proposal(
    Source_Text = "dampen the loop slightly",
    Candidate   = -> Loop.Attenuate(0.1),
    Confidence  = "Medium",
    Rationale   = "Mapped 'dampen' to Systems.Attenuate within Guided scope"
)

```


* A `Semantic_Proposal` remains inert data until explicitly inspected (`.Inspect()`) or promoted into execution (`.Accept()`).



---

#### 1.6 Snapshots & State Inspection

A **Snapshot** captures an immutable, deep value copy of an Instance's fields at a point in time, enabling safe branching, auditing, and rollback without mutating Structures.

```uypocode
Before := L1.Snapshot(Label = "Pre_Herbivory")
L1.Damage_Level = 4
Changes := L1.Diff(Before)          // Returns Record of changed fields: (Damage_Level = (From = 2, To = 4))
L1.Restore(Before)                  // Reverts L1's fields to snapshot state (preserves L1's Instance_ID)

```

* **Snapshot Fields:** `Target_ID`, `Structure_Path`, `Label` (`Text?`), `State` (`Record`), and `Captured_At` (`Text?`, populated only if the Host grants `"Clock"`, otherwise `Null`).
* **Immutability:** Snapshots cannot be modified after creation.
* **History:** `Inst.Snapshots()` returns the ordered `List<Snapshot>` taken on that instance within the active Workspace.
* **Schema Migration (`Migrate`):** If a new version of a `Structure` is loaded in a later session, `Inst.Migrate(New_Struct, Map = (...))` produces a validated instance conforming to `New_Struct`, stalling cleanly if required fields lack defaults or explicit mappings.

---

#### 1.7 Precise English Surface (Section 1.0 Forms)

The following controlled English patterns compile deterministically into Section 1.0 canonical constructs without requiring a `Semantic_Proposal`:

| Precise English Form | Canonical v6 Compilation |
| --- | --- |
| *"Define [an extensible / a read-only / an abstract] [guided / open] `<Name>` structure [extending `<Parent>`] [representing `<Desc>`] with `<F>`: `<Type>` [= `<Val>`], ..."* | `Structure <Name> [extends <Parent>] [: Modifiers] { "<Desc>" <F>: <Type> [= <Val>] ... }` |
| *"Create `<Var>` as a new `<Structure>` [with `<F>` `<Val>`, ...]."* | `<Var> := <Structure>.New(<F> = <Val>, ...)` |
| *"Set `<Target>.<Field>` to `<Val>`."* | `<Target>.<Field> = <Val>` |
| *"Snapshot `<Inst>` [as `<Var>`] [labeled `<Label>`]."* | `<Var> := <Inst>.Snapshot(Label = "<Label>")` |
| *"Restore `<Inst>` from `<Snap>`."* | `<Inst>.Restore(<Snap>)` |
| *"Mark `<Target>` as a productive stall because `<Reason>` [yielding `<Yield>`]."* | `<Target> := Productive_Stall(Reason = "<Reason>", Yield = "<Yield>")` |

**Round-Trip Example:**

> **Precise English:** Define a guided Stock structure representing "Accumulated quantity" with Level: Number = 0, Unit: Text, and Capacity: Number? = Null. Create Water as a new Stock with Level 50 and Unit "liters". Snapshot Water as Baseline labeled "Initial".

Compiles deterministically to:

```uypocode
Structure Stock : Guided {
    "Accumulated quantity"
    Level: Number = 0
    Unit: Text
    Capacity: Number? = Null
}

Water := Stock.New(Level = 50, Unit = "liters")
Baseline := Water.Snapshot(Label = "Initial")

```

---

### Section 2.0: Relations, Effects & Operations

---

#### 2.1 Relation & Function Declarations

Behavior in Uypocode is expressed through **Relations** (operations attached to a subject type) and **Functions** (standalone callables not bound to a subject). Both are immutable Registry declarations.

```uypocode
Relation Mediator_Organism.Relay(Sig: Signal) -> Signal : Write {
    "Transfer an incoming signal while recording mediator provenance"
    Contract = [
        "Mediator state may alter the incoming influence",
        "Output must preserve a provenance link to the incoming signal"
    ]

    Sig.Provenance = Sig.Provenance.Append(Self)
    Sig
}

Function Clamp(Val: Number, Min: Number, Max: Number) -> Number {
    "Restrict a number to the inclusive range [Min, Max]"
    If Val < Min { Min }
    Else If Val > Max { Max }
    Else { Val }
}

```

**Signature & Header Rules:**

* **Subject Binding:** Inside a `Relation`, `Self` binds to the receiver instance or value.
* **Parameters:** Parameters take the form `Name: Type [= Default]`. Omitting `: Type` defaults to `Any`. Required parameters **MUST** precede parameters with default values. Arguments may be passed positionally or by name (`Clamp(Val = 12, Min = 0, Max = 10)`).
* **Return Value:** The last evaluated expression in the body is the return value. Omitting `-> Type` defaults to `Any`. Returning a value that violates `-> Type` triggers an ordinary `Stall(Reason = "Return_Type_Mismatch")`.
* **Header Modifiers (`:`):** Effects (`Pure`, `Read`, `Write`, `External`), Mode overrides (`Strict`, `Guided`, `Open`), and algebraic markers (`Symmetric`) appear after `:` on the signature line.
* **Defaults:** Every `Relation` and `Function` defaults to `Pure` and inherits its enclosing module's `Mode` (default `Strict`).
* **Contracts (`Contract = [...]`):** Optional list of semantic invariants checked by reviewers, test harnesses, and LLM agents. Contracts document behavioral guarantees beyond static types; an LLM in `Simulated` mode **MUST** honor them and stall if an execution path would violate a declared contract.
* **No Field/Relation Shadowing:** A `Structure` **MUST NOT** have a `Relation` attached with the same name as one of its own declared fields; registration rejects the collision atomically.

---

#### 2.2 The Dot Operator (`.`) & Resolution Order

The dot operator navigates fields, invokes attached relations, and chains pipelines. To eliminate parsing ambiguity between humans and LLMs, `Target.Member` resolves in strict priority order:

1. **Stall Short-Circuit:** If `Target` is an ordinary `Stall` and `Member` is not a stall-aware operation (`.Inspect()`, `.Resume()`), immediately propagate the `Stall` without evaluating arguments.
2. **Reserved Core Operations:** Kernel operations (`.Inspect`, `.Is`, `.Is_Lineage`, `.Identical`, `.Snapshot`, `.Diff`, `.Restore`, `.Copy`, `.DeepCopy`, `.Delete`) always take precedence and **MUST NOT** be shadowed by user fields or relations.
3. **Direct Member Access:**
* On an `Instance`: reads or writes a declared (or extensible) field.
* On a `Record`: reads the value stored under key `Member`. (To access keys that collide with reserved operations or contain spaces, use `Rec.Get("Key")`.)


4. **Attached Relation Lookup:** Searches Relations attached to `Target`'s exact `Structure` (or primitive type), then walks upward through single-inheritance `extends` ancestors, then `Core` built-ins.
5. **Grammar & Control Operations:** Matches built-in structural operations (e.g., `.Times`, `.Each`, `.With`; see Section 3.0).
6. **Mode-Governed Fallback:** If no match is found:
* **`Strict`:** Returns `Stall(Reason = "Unknown_Member", Target = Target, Member = "<Member>")`.
* **`Guided` / `Open`:** Emits a `Semantic_Proposal` bounded by module scope and `Boundary.Does_Not_Grant` rather than guessing silently.



**Syntax Clarity Rules:**

* **Parentheses for Invocation:** Calling a `Relation` or `Function` **MUST** include parentheses—e.g., `C.Increment()` or `Signal.Attenuate(0.5)`—even with zero arguments. Bare `C.Increment` without `()` evaluates to a `Callable` reference (`-> Counter.Increment`) rather than executing it. *(Exception: single trailing `Logic` block arguments may omit empty parentheses, e.g., `3.Times { ... }`.)*
* **No Numeric Dot-Indexing:** `List.0` is invalid syntax because it collides with decimal literals. Use `List.At(0)`.
* **Line Continuation:** A dot at the start of a new line (or trailing at the end of a line) continues a pipeline cleanly across lines:
```uypocode
Signal
    .Propagate(Channel)
    .Attenuate(0.25)
    .Inspect()

```



---

#### 2.3 Hybrid Expressions & Operator Precedence

v6 pairs dot-chaining for relational pipelines with standard infix operators for math, comparison, and boolean logic. All infix operators have exact built-in behavior and **MUST NOT** perform implicit cross-type coercion (e.g., `"5" + 1` and `1 and True` both stall with `Type_Mismatch`).

**Precedence Table (Highest to Lowest):**

| Precedence | Category | Operators | Associativity | Notes |
| --- | --- | --- | --- | --- |
| **1** | Grouping & Access | `(expr)`, `.Member`, `.Call(...)` | Left-to-right | Pipelines evaluate strictly left-to-right |
| **2** | Unary | `-x`, `not x`, `-> Target` | Right-to-left | `not` requires `Boolean`; `-` requires `Number` |
| **3** | Multiplicative | `*`, `/`, `%` | Left-to-right | `/` or `%` by `0` stalls (`Division_By_Zero`) |
| **4** | Additive | `+`, `-` | Left-to-right | `+` adds `Number`s or concatenates `Text` (`Text + Text` only) |
| **5** | Relational | `<`, `<=`, `>`, `>=` | Non-associative | Requires matching comparable types (`Number` or `Text`) |
| **6** | Equality | `==`, `!=` | Non-associative | Deep value equality for Values; handle identity for Instances |
| **7** | Logical AND | `and` | Left-to-right | Short-circuits; requires `Boolean` operands |
| **8** | Logical OR | `or` | Left-to-right | Short-circuits; requires `Boolean` operands |
| **9** | Binding / Mutation | `:=`, `=` | Right-to-left | Statement-level only; cannot appear inside expressions |

**Numeric Safety Rules:**

* Integer arithmetic **MUST** be exact within the host's documented integer range and **MUST** return `Stall(Reason = "Numeric_Overflow")` on overflow rather than silently wrapping.
* Dividing by zero or computing `NaN` / `Infinity` **MUST** return an ordinary `Stall` (`Division_By_Zero` or `Invalid_Number`).
* Non-associative comparisons prevent ambiguous chains like `a < b < c`; write `a < b and b < c`.

---

#### 2.4 Effect Contracts & Validation

Every operation belongs to one or more of four **Effect Classes**:

| Effect | Permits | Implies |
| --- | --- | --- |
| **`Pure`** *(default)* | Inputs, local bindings, immutable Registry reads, and pure value creation | *(None)* |
| **`Read`** | Reading mutable fields of Workspace instances or global workspace state | `Pure` |
| **`Write`** | Mutating instance fields, allocating/deleting instances, restoring snapshots | `Read`, `Pure` |
| **`External`** | Invoking Host capabilities (I/O, clock, randomness, files, network, external tools) | `Pure` *(does **NOT** imply `Write`)* |

**Declaring Capabilities on External Operations:**
An `External` relation **SHOULD** name the specific Host capability tokens it exercises:

```uypocode
Relation Plant.Log_State() -> Null : Read, External("Emit", "Clock") {
    Host.Emit(Self.Organ_Type + " @ " + Host.Now())
}

```

**Enforcement Rules:**

1. **Least Privilege:** A declaration lists the union of its non-`Pure` effects (e.g., `: Write, External("Emit")`). `Pure` is omitted whenever any stronger effect is declared.
2. **Closed Effect Boundary:** A `Relation` or `Function` **MUST NOT** call any operation whose effect class exceeds its own declaration. Violations are rejected at registration time when statically known, and return `Stall(Reason = "Effect_Violation")` at runtime for dynamic `Callable` or `Logic` invocations.
3. **Host Capability Check:** Executing an `External("<Cap>")` operation when the Host does not grant `"<Cap>"` returns `Stall(Reason = "Missing_Capability", Capability = "<Cap>")`—never silent faking.
4. **Uncertain External Outcomes:** If an `External` operation fails with indeterminate completion (e.g., network timeout), it yields `Stall(Reason = "Effect_Outcome_Unknown")` and **MUST NOT** be retried automatically.

---

#### 2.5 Composition, Pipelines & Symmetry

* **Pipeline Composition:** Chaining operations (`X.Step1().Step2(A)`) passes the output of each step as `Self` into the next. The composite pipeline inherits the union of all effects, capability requirements, and stall conditions of its stages.
* **No Invented Inverses or Symmetries:** The runtime and LLM backend **MUST NOT** fabricate inverse or symmetric behavior from an English verb's meaning (for example, declaring `A.Connect(B)` never automatically implies `B.Connect(A)` or defines `A.Disconnect(B)`).
* **Explicit Symmetry:** A binary relation with identical subject and argument types **MAY** declare `: Symmetric` only if its body is intentionally order-independent (`A.Rel(B)` and `B.Rel(A)` are documented as equivalent).
* **Explicit Inverse:** Inverse behavior **MUST** be declared as its own `Relation` (e.g., `Disconnect`) and optionally linked via `Inverse = -> Structure.Disconnect` metadata for tooling and English translation.


* **Productive Stalls in Relations:** A relation whose domain semantics intentionally terminate in an irreducible tension returns a `Productive_Stall(...)` directly. Callers that store or inspect it continue normally; callers that try to apply incompatible operations (e.g., arithmetic on a `Productive_Stall`) stall cleanly with `Type_Mismatch`.

---

#### 2.6 Core Built-In Operations

All core operations below are `Pure` unless marked otherwise, and return new values without mutating inputs.

**`Number` Operations:**

| Operation | Signature | Behavior |
| --- | --- | --- |
| `N.Abs()` | `-> Number` | Absolute value |
| `N.Floor()` / `N.Ceil()` / `N.Round(Places = 0)` | `-> Number` | Deterministic rounding |
| `N.Min(Other)` / `N.Max(Other)` | `(Number) -> Number` | Smaller / larger of two numbers |
| `N.Pow(Exp)` | `(Number) -> Number` | Exponentiation (stalls on undefined/overflow) |
| `N.To_Text()` | `-> Text` | Canonical decimal string representation |

**`Text` Operations:**

| Operation | Signature | Behavior |
| --- | --- | --- |
| `T.Length()` | `-> Number` | Count of Unicode scalar characters |
| `T.Contains(Sub)` / `T.Starts_With(Pre)` / `T.Ends_With(Suf)` | `(Text) -> Boolean` | Substring / prefix / suffix test |
| `T.Split(Sep)` | `(Text) -> List<Text>` | Splits text on delimiter |
| `T.Trim()` / `T.Lower()` / `T.Upper()` | `-> Text` | Whitespace trim and case folding |
| `T.Replace(Old, New)` | `(Text, Text) -> Text` | Replaces all occurrences of `Old` with `New` |
| `T.To_Number()` | `-> Number` | Parses numeric text; stalls (`Invalid_Number`) if malformed |

**`List` Operations (Value-Semantic, 0-Indexed):**

| Operation | Signature | Behavior |
| --- | --- | --- |
| `L.Length()` / `L.Is_Empty()` | `-> Number` / `-> Boolean` | Element count / emptiness test |
| `L.At(Index)` | `(Number) -> Any` | Element at `Index`; stalls (`Index_Out_Of_Bounds`) if invalid |
| `L.Append(Item)` / `L.Concat(Other)` | `-> List` | Returns new list with item or list appended |
| `L.Slice(Start, End)` | `(Number, Number) -> List` | Sublist from `Start` (inclusive) to `End` (exclusive) |
| `L.Contains(Item)` | `(Any) -> Boolean` | Value-equality (`==`) membership test |
| `L.Map(Fn)` / `L.Filter(Pred)` | `(Callable) -> List` | Transforms or filters elements (inherits callable's effects) |
| `L.Reduce(Init, Fn)` | `(Any, Callable) -> Any` | Left-fold accumulator (inherits callable's effects) |
| `L.Join(Sep)` | `(Text) -> Text` | Joins a `List<Text>` with `Sep` (stalls if non-Text elements exist) |

**`Record` Operations (Value-Semantic):**

| Operation | Signature | Behavior |
| --- | --- | --- |
| `R.Get(Key)` | `(Text) -> Any` | Value for `Key`; stalls (`Unknown_Key`) if absent |
| `R.Has(Key)` | `(Text) -> Boolean` | Key existence check |
| `R.Set(Key, Val)` | `(Text, Any) -> Record` | Returns new Record with `Key` bound to `Val` |
| `R.Remove(Key)` | `(Text) -> Record` | Returns new Record without `Key` |
| `R.Keys()` / `R.Values()` | `-> List<Text>` / `-> List` | Keys or values of the record |
| `R.Merge(Other)` | `(Record) -> Record` | Returns new Record with `Other`'s keys taking precedence |

**`Reference` & `Callable` Operations:**

| Operation | Signature | Behavior |
| --- | --- | --- |
| `Ref.Resolve()` | `-> Any : Read` | Dereferences `-> Target` (stalls if target was deleted) |
| `Fn.Call(Args...)` | `-> Any` | Invokes a `Callable` dynamically (checks effects at runtime) |

---

#### 2.7 Precise English Surface (Section 2.0 Forms)

The following controlled English patterns compile deterministically into Section 2.0 canonical constructs without requiring a `Semantic_Proposal`:

| Precise English Form | Canonical v6 Compilation |
| --- | --- |
| *"Define a [Pure / Read / Write / External(`<Cap>`)] relation `<Name>` on `<Struct>` [taking `<Arg>`: `<Type>`, ...] [returning `<Ret>`] that `<Body>`."* | `Relation <Struct>.<Name>(<Arg>: <Type>, ...) [-> <Ret>] [: Effects] { <Body> }` |
| *"Define a [Pure / ...] function `<Name>` [taking `<Arg>`: `<Type>`, ...] [returning `<Ret>`] that `<Body>`."* | `Function <Name>(<Arg>: <Type>, ...) [-> <Ret>] [: Effects] { <Body> }` |
| *"Contract: `<Rule 1>`; `<Rule 2>`."* | `Contract = ["<Rule 1>", "<Rule 2>"]` |
| *"Run `<Target>.<Rel>` [with `<Args>`]."* | `<Target>.<Rel>(<Args>)` |
| *"Pipe `<Val>` through `<Op1>`, then `<Op2>`."* | `<Val>.<Op1>().<Op2>()` |
| *"Increase `<Target>` by `<N>`." / "Decrease `<Target>` by `<N>`."* | `<Target> = <Target> + <N>` / `<Target> = <Target> - <N>` |
| *"`<A>` equals `<B>`" / "`<A>` is greater than `<B>`" / "`<A>` and `<B>`" / "not `<A>`"* | `<A> == <B>` / `<A> > <B>` / `<A> and <B>` / `not <A>` |

**Round-Trip Example:**

> **Precise English:** Define a Write relation Attenuate on Signal taking Factor: Number returning Signal that multiplies Strength by Factor and returns Self. Contract: "Factor must stay between 0 and 1". Pipe Pulse through Propagate with Channel, then Attenuate with 0.5.

Compiles deterministically to:

```uypocode
Relation Signal.Attenuate(Factor: Number) -> Signal : Write {
    Contract = ["Factor must stay between 0 and 1"]
    Self.Strength = Self.Strength * Factor
    Self
}

Pulse
    .Propagate(Channel)
    .Attenuate(0.5)

```

---

### Section 2.0: Relations, Effects & Operations

---

#### 2.1 Relation & Function Declarations

Behavior in Uypocode is expressed through **Relations** (operations attached to a subject type) and **Functions** (standalone callables not bound to a subject). Both are immutable Registry declarations.

```uypocode
Relation Mediator_Organism.Relay(Sig: Signal) -> Signal : Write {
    "Transfer an incoming signal while recording mediator provenance"
    Contract = [
        "Mediator state may alter the incoming influence",
        "Output must preserve a provenance link to the incoming signal"
    ]

    Sig.Provenance = Sig.Provenance.Append(Self)
    Sig
}

Function Clamp(Val: Number, Min: Number, Max: Number) -> Number {
    "Restrict a number to the inclusive range [Min, Max]"
    If Val < Min { Min }
    Else If Val > Max { Max }
    Else { Val }
}

```

**Signature & Header Rules:**

* **Subject Binding:** Inside a `Relation`, `Self` binds to the receiver instance or value.
* **Parameters:** Parameters take the form `Name: Type [= Default]`. Omitting `: Type` defaults to `Any`. Required parameters **MUST** precede parameters with default values. Arguments may be passed positionally or by name (`Clamp(Val = 12, Min = 0, Max = 10)`).
* **Return Value:** The last evaluated expression in the body is the return value. Omitting `-> Type` defaults to `Any`. Returning a value that violates `-> Type` triggers an ordinary `Stall(Reason = "Return_Type_Mismatch")`.
* **Header Modifiers (`:`):** Effects (`Pure`, `Read`, `Write`, `External`), Mode overrides (`Strict`, `Guided`, `Open`), and algebraic markers (`Symmetric`) appear after `:` on the signature line.
* **Defaults:** Every `Relation` and `Function` defaults to `Pure` and inherits its enclosing module's `Mode` (default `Strict`).
* **Contracts (`Contract = [...]`):** Optional list of semantic invariants checked by reviewers, test harnesses, and LLM agents. Contracts document behavioral guarantees beyond static types; an LLM in `Simulated` mode **MUST** honor them and stall if an execution path would violate a declared contract.
* **No Field/Relation Shadowing:** A `Structure` **MUST NOT** have a `Relation` attached with the same name as one of its own declared fields; registration rejects the collision atomically.

---

#### 2.2 The Dot Operator (`.`) & Resolution Order

The dot operator navigates fields, invokes attached relations, and chains pipelines. To eliminate parsing ambiguity between humans and LLMs, `Target.Member` resolves in strict priority order:

1. **Stall Short-Circuit:** If `Target` is an ordinary `Stall` and `Member` is not a stall-aware operation (`.Inspect()`, `.Resume()`), immediately propagate the `Stall` without evaluating arguments.
2. **Reserved Core Operations:** Kernel operations (`.Inspect`, `.Is`, `.Is_Lineage`, `.Identical`, `.Snapshot`, `.Diff`, `.Restore`, `.Copy`, `.DeepCopy`, `.Delete`) always take precedence and **MUST NOT** be shadowed by user fields or relations.
3. **Direct Member Access:**
* On an `Instance`: reads or writes a declared (or extensible) field.
* On a `Record`: reads the value stored under key `Member`. (To access keys that collide with reserved operations or contain spaces, use `Rec.Get("Key")`.)


4. **Attached Relation Lookup:** Searches Relations attached to `Target`'s exact `Structure` (or primitive type), then walks upward through single-inheritance `extends` ancestors, then `Core` built-ins.
5. **Grammar & Control Operations:** Matches built-in structural operations (e.g., `.Times`, `.Each`, `.With`; see Section 3.0).
6. **Mode-Governed Fallback:** If no match is found:
* **`Strict`:** Returns `Stall(Reason = "Unknown_Member", Target = Target, Member = "<Member>")`.
* **`Guided` / `Open`:** Emits a `Semantic_Proposal` bounded by module scope and `Boundary.Does_Not_Grant` rather than guessing silently.



**Syntax Clarity Rules:**

* **Parentheses for Invocation:** Calling a `Relation` or `Function` **MUST** include parentheses—e.g., `C.Increment()` or `Signal.Attenuate(0.5)`—even with zero arguments. Bare `C.Increment` without `()` evaluates to a `Callable` reference (`-> Counter.Increment`) rather than executing it. *(Exception: single trailing `Logic` block arguments may omit empty parentheses, e.g., `3.Times { ... }`.)*
* **No Numeric Dot-Indexing:** `List.0` is invalid syntax because it collides with decimal literals. Use `List.At(0)`.
* **Line Continuation:** A dot at the start of a new line (or trailing at the end of a line) continues a pipeline cleanly across lines:
```uypocode
Signal
    .Propagate(Channel)
    .Attenuate(0.25)
    .Inspect()

```



---

#### 2.3 Hybrid Expressions & Operator Precedence

v6 pairs dot-chaining for relational pipelines with standard infix operators for math, comparison, and boolean logic. All infix operators have exact built-in behavior and **MUST NOT** perform implicit cross-type coercion (e.g., `"5" + 1` and `1 and True` both stall with `Type_Mismatch`).

**Precedence Table (Highest to Lowest):**

| Precedence | Category | Operators | Associativity | Notes |
| --- | --- | --- | --- | --- |
| **1** | Grouping & Access | `(expr)`, `.Member`, `.Call(...)` | Left-to-right | Pipelines evaluate strictly left-to-right |
| **2** | Unary | `-x`, `not x`, `-> Target` | Right-to-left | `not` requires `Boolean`; `-` requires `Number` |
| **3** | Multiplicative | `*`, `/`, `%` | Left-to-right | `/` or `%` by `0` stalls (`Division_By_Zero`) |
| **4** | Additive | `+`, `-` | Left-to-right | `+` adds `Number`s or concatenates `Text` (`Text + Text` only) |
| **5** | Relational | `<`, `<=`, `>`, `>=` | Non-associative | Requires matching comparable types (`Number` or `Text`) |
| **6** | Equality | `==`, `!=` | Non-associative | Deep value equality for Values; handle identity for Instances |
| **7** | Logical AND | `and` | Left-to-right | Short-circuits; requires `Boolean` operands |
| **8** | Logical OR | `or` | Left-to-right | Short-circuits; requires `Boolean` operands |
| **9** | Binding / Mutation | `:=`, `=` | Right-to-left | Statement-level only; cannot appear inside expressions |

**Numeric Safety Rules:**

* Integer arithmetic **MUST** be exact within the host's documented integer range and **MUST** return `Stall(Reason = "Numeric_Overflow")` on overflow rather than silently wrapping.
* Dividing by zero or computing `NaN` / `Infinity` **MUST** return an ordinary `Stall` (`Division_By_Zero` or `Invalid_Number`).
* Non-associative comparisons prevent ambiguous chains like `a < b < c`; write `a < b and b < c`.

---

#### 2.4 Effect Contracts & Validation

Every operation belongs to one or more of four **Effect Classes**:

| Effect | Permits | Implies |
| --- | --- | --- |
| **`Pure`** *(default)* | Inputs, local bindings, immutable Registry reads, and pure value creation | *(None)* |
| **`Read`** | Reading mutable fields of Workspace instances or global workspace state | `Pure` |
| **`Write`** | Mutating instance fields, allocating/deleting instances, restoring snapshots | `Read`, `Pure` |
| **`External`** | Invoking Host capabilities (I/O, clock, randomness, files, network, external tools) | `Pure` *(does **NOT** imply `Write`)* |

**Declaring Capabilities on External Operations:**
An `External` relation **SHOULD** name the specific Host capability tokens it exercises:

```uypocode
Relation Plant.Log_State() -> Null : Read, External("Emit", "Clock") {
    Host.Emit(Self.Organ_Type + " @ " + Host.Now())
}

```

**Enforcement Rules:**

1. **Least Privilege:** A declaration lists the union of its non-`Pure` effects (e.g., `: Write, External("Emit")`). `Pure` is omitted whenever any stronger effect is declared.
2. **Closed Effect Boundary:** A `Relation` or `Function` **MUST NOT** call any operation whose effect class exceeds its own declaration. Violations are rejected at registration time when statically known, and return `Stall(Reason = "Effect_Violation")` at runtime for dynamic `Callable` or `Logic` invocations.
3. **Host Capability Check:** Executing an `External("<Cap>")` operation when the Host does not grant `"<Cap>"` returns `Stall(Reason = "Missing_Capability", Capability = "<Cap>")`—never silent faking.
4. **Uncertain External Outcomes:** If an `External` operation fails with indeterminate completion (e.g., network timeout), it yields `Stall(Reason = "Effect_Outcome_Unknown")` and **MUST NOT** be retried automatically.

---

#### 2.5 Composition, Pipelines & Symmetry

* **Pipeline Composition:** Chaining operations (`X.Step1().Step2(A)`) passes the output of each step as `Self` into the next. The composite pipeline inherits the union of all effects, capability requirements, and stall conditions of its stages.
* **No Invented Inverses or Symmetries:** The runtime and LLM backend **MUST NOT** fabricate inverse or symmetric behavior from an English verb's meaning (for example, declaring `A.Connect(B)` never automatically implies `B.Connect(A)` or defines `A.Disconnect(B)`).
* **Explicit Symmetry:** A binary relation with identical subject and argument types **MAY** declare `: Symmetric` only if its body is intentionally order-independent (`A.Rel(B)` and `B.Rel(A)` are documented as equivalent).
* **Explicit Inverse:** Inverse behavior **MUST** be declared as its own `Relation` (e.g., `Disconnect`) and optionally linked via `Inverse = -> Structure.Disconnect` metadata for tooling and English translation.


* **Productive Stalls in Relations:** A relation whose domain semantics intentionally terminate in an irreducible tension returns a `Productive_Stall(...)` directly. Callers that store or inspect it continue normally; callers that try to apply incompatible operations (e.g., arithmetic on a `Productive_Stall`) stall cleanly with `Type_Mismatch`.

---

#### 2.6 Core Built-In Operations

All core operations below are `Pure` unless marked otherwise, and return new values without mutating inputs.

**`Number` Operations:**

| Operation | Signature | Behavior |
| --- | --- | --- |
| `N.Abs()` | `-> Number` | Absolute value |
| `N.Floor()` / `N.Ceil()` / `N.Round(Places = 0)` | `-> Number` | Deterministic rounding |
| `N.Min(Other)` / `N.Max(Other)` | `(Number) -> Number` | Smaller / larger of two numbers |
| `N.Pow(Exp)` | `(Number) -> Number` | Exponentiation (stalls on undefined/overflow) |
| `N.To_Text()` | `-> Text` | Canonical decimal string representation |

**`Text` Operations:**

| Operation | Signature | Behavior |
| --- | --- | --- |
| `T.Length()` | `-> Number` | Count of Unicode scalar characters |
| `T.Contains(Sub)` / `T.Starts_With(Pre)` / `T.Ends_With(Suf)` | `(Text) -> Boolean` | Substring / prefix / suffix test |
| `T.Split(Sep)` | `(Text) -> List<Text>` | Splits text on delimiter |
| `T.Trim()` / `T.Lower()` / `T.Upper()` | `-> Text` | Whitespace trim and case folding |
| `T.Replace(Old, New)` | `(Text, Text) -> Text` | Replaces all occurrences of `Old` with `New` |
| `T.To_Number()` | `-> Number` | Parses numeric text; stalls (`Invalid_Number`) if malformed |

**`List` Operations (Value-Semantic, 0-Indexed):**

| Operation | Signature | Behavior |
| --- | --- | --- |
| `L.Length()` / `L.Is_Empty()` | `-> Number` / `-> Boolean` | Element count / emptiness test |
| `L.At(Index)` | `(Number) -> Any` | Element at `Index`; stalls (`Index_Out_Of_Bounds`) if invalid |
| `L.Append(Item)` / `L.Concat(Other)` | `-> List` | Returns new list with item or list appended |
| `L.Slice(Start, End)` | `(Number, Number) -> List` | Sublist from `Start` (inclusive) to `End` (exclusive) |
| `L.Contains(Item)` | `(Any) -> Boolean` | Value-equality (`==`) membership test |
| `L.Map(Fn)` / `L.Filter(Pred)` | `(Callable) -> List` | Transforms or filters elements (inherits callable's effects) |
| `L.Reduce(Init, Fn)` | `(Any, Callable) -> Any` | Left-fold accumulator (inherits callable's effects) |
| `L.Join(Sep)` | `(Text) -> Text` | Joins a `List<Text>` with `Sep` (stalls if non-Text elements exist) |

**`Record` Operations (Value-Semantic):**

| Operation | Signature | Behavior |
| --- | --- | --- |
| `R.Get(Key)` | `(Text) -> Any` | Value for `Key`; stalls (`Unknown_Key`) if absent |
| `R.Has(Key)` | `(Text) -> Boolean` | Key existence check |
| `R.Set(Key, Val)` | `(Text, Any) -> Record` | Returns new Record with `Key` bound to `Val` |
| `R.Remove(Key)` | `(Text) -> Record` | Returns new Record without `Key` |
| `R.Keys()` / `R.Values()` | `-> List<Text>` / `-> List` | Keys or values of the record |
| `R.Merge(Other)` | `(Record) -> Record` | Returns new Record with `Other`'s keys taking precedence |

**`Reference` & `Callable` Operations:**

| Operation | Signature | Behavior |
| --- | --- | --- |
| `Ref.Resolve()` | `-> Any : Read` | Dereferences `-> Target` (stalls if target was deleted) |
| `Fn.Call(Args...)` | `-> Any` | Invokes a `Callable` dynamically (checks effects at runtime) |

---

#### 2.7 Precise English Surface (Section 2.0 Forms)

The following controlled English patterns compile deterministically into Section 2.0 canonical constructs without requiring a `Semantic_Proposal`:

| Precise English Form | Canonical v6 Compilation |
| --- | --- |
| *"Define a [Pure / Read / Write / External(`<Cap>`)] relation `<Name>` on `<Struct>` [taking `<Arg>`: `<Type>`, ...] [returning `<Ret>`] that `<Body>`."* | `Relation <Struct>.<Name>(<Arg>: <Type>, ...) [-> <Ret>] [: Effects] { <Body> }` |
| *"Define a [Pure / ...] function `<Name>` [taking `<Arg>`: `<Type>`, ...] [returning `<Ret>`] that `<Body>`."* | `Function <Name>(<Arg>: <Type>, ...) [-> <Ret>] [: Effects] { <Body> }` |
| *"Contract: `<Rule 1>`; `<Rule 2>`."* | `Contract = ["<Rule 1>", "<Rule 2>"]` |
| *"Run `<Target>.<Rel>` [with `<Args>`]."* | `<Target>.<Rel>(<Args>)` |
| *"Pipe `<Val>` through `<Op1>`, then `<Op2>`."* | `<Val>.<Op1>().<Op2>()` |
| *"Increase `<Target>` by `<N>`." / "Decrease `<Target>` by `<N>`."* | `<Target> = <Target> + <N>` / `<Target> = <Target> - <N>` |
| *"`<A>` equals `<B>`" / "`<A>` is greater than `<B>`" / "`<A>` and `<B>`" / "not `<A>`"* | `<A> == <B>` / `<A> > <B>` / `<A> and <B>` / `not <A>` |

**Round-Trip Example:**

> **Precise English:** Define a Write relation Attenuate on Signal taking Factor: Number returning Signal that multiplies Strength by Factor and returns Self. Contract: "Factor must stay between 0 and 1". Pipe Pulse through Propagate with Channel, then Attenuate with 0.5.

Compiles deterministically to:

```uypocode
Relation Signal.Attenuate(Factor: Number) -> Signal : Write {
    Contract = ["Factor must stay between 0 and 1"]
    Self.Strength = Self.Strength * Factor
    Self
}

Pulse
    .Propagate(Channel)
    .Attenuate(0.5)

```

---

### Section 3.0: Grammar & Control Flow

---

#### 3.1 Lexical Scope, Bindings & Pronouns

Every `{ ... }` block establishes an isolated lexical scope. Statements execute top-to-bottom; the value of the final evaluated expression is the block's result (an empty block `{}` evaluates to `Null`).

**Binding & Mutation Rules:**

| Form | Effect | Semantics |
| --- | --- | --- |
| `Name := Expr` | `Pure` *(plus `Expr`)* | Declares a new binding in the current block. May shadow an outer scope; redeclaring the same name in the *same* block stalls (`Duplicate_Binding`). |
| `Name = Expr` | `Pure` *(plus `Expr`)* | Rebinds an existing local variable in scope. Targeting an undeclared name stalls (`Unknown_Binding`). |
| `Target.Field = Expr` | `Write` | Mutates a field on a writable Workspace Instance. Stalls on `Read_Only` instances or undeclared fields (unless `: Extensible`). |

* **No Scope Leakage:** Bindings created inside a block, conditional branch, or loop never escape into the enclosing scope.
* **Reserved Scoped Pronouns:** Canonical Uypocode permits exactly four context-bound pronouns, each strictly scoped to its innermost construct:

| Pronoun | Active Inside | Bound To |
| --- | --- | --- |
| `Self` | `Relation` body | The receiver instance or value |
| `It` | `.With { ... }`, `On_Stall { ... }`, and `Logic.Run(It = ...)` | The active target value or caught ordinary `Stall` |
| `Item` | `.Each { ... }` | The current collection element |
| `Index` | `.Each { ... }` and `.Times { ... }` | The current 0-based iteration count (`Number`) |

Pronouns **MUST NOT** resolve outside their defining construct and **MUST NOT** be guessed from prior statements. (Natural-language pronoun resolution belongs strictly to the Precise English frontend in Section 4.0.)

---

#### 3.2 Conditionals (`If` / `Else`) & Pattern Matching (`When`)

Control flow in v6 is **expression-oriented**: branches return values directly and may be bound with `:=` or returned from functions.

**Conditional Branching (`If` / `Else If` / `Else`):**

```uypocode
Status := If Stock.Level > Stock.Capacity {
    "Overflow"
} Else If Stock.Level == 0 {
    "Empty"
} Else {
    "Nominal"
}

```

* **Strict Boolean Requirement:** Conditions **MUST** evaluate to `Boolean` (`True` or `False`). Passing `Null`, `0`, `""`, `[]`, or any non-`Boolean` value yields `Stall(Reason = "Type_Mismatch")`.
* **Lazy Evaluation:** Only the selected branch executes; unselected branches produce zero effects.
* **`Null` Return Safety:** If the selected `If` or `Else If` branch evaluates to `Null`, execution does **not** fall through to `Else`.
* **Omitted `Else`:** If no branch condition is `True` and `Else` is omitted, the expression evaluates to `Null`.
* **Stall Propagation:** If a condition evaluates to an ordinary `Stall`, the entire `If` expression immediately propagates that `Stall` without evaluating any branch.

**Pattern Matching (`When`):**

```uypocode
Response := When Stall_Kind {
    "Infinite_Regress"     => Truncate(Loop)
    "Oscillating", "Drift" => Loop.Attenuate(0.5)
    "Paradox"              => Productive_Stall(Reason = "Undecidable", Yield = "Boundary")
    Else                   => "Unhandled"
}

```

* Evaluates the subject once, then checks each arm in source order using value equality (`==`). Comma-separated patterns match if any listed pattern equals the subject.
* Only the first matching arm's expression or block executes.
* `Else` may appear at most once and **MUST** be the final arm. If no arm matches and `Else` is omitted, `When` evaluates to `Null`.
* If the subject is an ordinary `Stall`, `When` propagates it immediately without testing arms (wrap with `.Inspect()` to branch on stall metadata).

---

#### 3.3 Iteration & Loop Control

All iteration constructs enforce active Workspace step budgets (Section 5.0); exceeding the budget yields `Stall(Reason = "Budget_Exceeded")` rather than hanging.

| Form | Input Constraint | Bound Pronouns | Return Value |
| --- | --- | --- | --- |
| `List.Each { Body }` | `List` (snapshotted at entry) | `Item`, `Index` | `List` of completed iteration results |
| `Count.Times { Body }` | Non-negative integer `Number` | `Index` (`0` to `Count - 1`) | `List` of completed iteration results |
| `While Cond { Body }` | Strict `Boolean` reevaluated each pass | *(None)* | Last completed iteration result, or `Null` if never entered |

```uypocode
Doubled := [1, 2, 3].Each { Item * 2 }        // [2, 4, 6]

Steps := 5.Times {
    If Index == 2 { Skip }
    Index * 10
}                                              // [0, 10, 30, 40]

While Tank.Level < 100 {
    Tank.Fill(10)
    If Tank.Pressure > 80 { Break }
}

```

**Iteration Semantics:**

* **Snapshot at Entry:** `.Each` snapshots collection membership before the first iteration so mutations to external variables during the loop do not corrupt traversal order.
* **Custom Binder Names:** To avoid pronoun shadowing in nested loops, `.Each` and `.Times` accept explicit parameter names: `Rows.Each(Row, R) { Row.Each(Cell, C) { ... } }` and `3.Times(Step) { ... }`.
* **`Break [Expr]`:** Immediately exits the innermost enclosing loop. For `.Each` and `.Times`, returns all iteration results completed prior to `Break`. For `While`, returns `Expr` if supplied, otherwise the previous iteration's result (or `Null`).
* **`Skip`:** Aborts the remainder of the current iteration and continues to the next. No element is appended to the result list of `.Each` or `.Times` for a skipped pass.
* **Stall Behavior in Loops:** An unhandled ordinary `Stall` inside a loop body aborts the loop immediately and propagates outward (use `Try` inside the body to handle per-iteration stalls). A `Productive_Stall` is a normal non-failing value and is collected normally.
* **Placement Rule:** Using `Break` or `Skip` outside a loop is rejected at parse time.

---

#### 3.4 Early Exit (`Return`) & Stored `Logic` Blocks

* **`Return [Expr]`:** Immediately exits the innermost enclosing `Function` or `Relation` with `Expr` (or `Null` if omitted), validating the value against the declaration's `-> Type` contract. Using `Return` outside a `Function` or `Relation` is rejected at parse time.
* **Deferred `Logic` Values:** A `{ ... }` block assigned to a binding or field is stored as an unevaluated `Logic` value capturing its enclosing lexical environment:
```uypocode
Guard := { It.Level <= It.Capacity }
Is_Safe := Guard.Run(It = Tank)

```


* Reading `Guard` returns the `Logic` value itself—it **MUST NOT** execute implicitly on read.
* Executing a stored block requires explicit `.Run(...)`, which enforces the caller's effect contract at runtime (`Effect_Violation` if the block performs unauthorized `Read`, `Write`, or `External` effects).



---

#### 3.5 Epistemic Control (`Try`, `Must`, `Inspect`, `Accept`)

Uypocode treats ordinary stalls, productive stalls, and semantic proposals as distinct control-flow categories rather than lumping them into generic exceptions.

**Handling Ordinary Stalls (`Try` / `On_Stall`):**

```uypocode
Reading := Try {
    Sensor.Measure()
} On_Stall {
    // `It` binds to the ordinary Stall value
    Host.Emit(Format("Fallback due to: {0}", It.Reason))
    0
}

// Inline shorthand (Fallback evaluates lazily only on ordinary Stall):
Safe_Val := Risky_Divide(A, B).Try(0)

```

* **Productive Stall Immunity:** `Try` intercepts **only** ordinary `Stall` values. A `Productive_Stall` is an intentional boundary, not a failure—it **MUST NOT** trigger `On_Stall` or a `.Try(...)` fallback and passes straight through as the result of the `Try` block.
* **Proposal Immunity:** A `Semantic_Proposal` passes through `Try` untouched.
* **No Silent Swallowing:** Block `Try { ... }` **MUST** include an `On_Stall { ... }` clause.

**Precondition Gates (`Must`):**

```uypocode
Must Factor >= 0 and Factor <= 1 Else "Factor must lie in [0, 1]"
Owner := Plant.Parent_Plant.Must("Parent_Plant is required")

```

* Statement form `Must Cond [Else "Detail"]`: Requires a strict `Boolean`. If `True`, evaluates to `True`; if `False`, immediately yields `Stall(Reason = "Assertion_Failed", Detail = "...")`.
* Pipeline form `Expr.Must("Detail")`: If `Expr` is `Null` or an ordinary `Stall`, yields `Stall(Reason = "Requirement_Unmet", Detail = "...")`; otherwise returns `Expr`.

**Non-Destructive Peeking (`Inspect`):**

```uypocode
Info := Value.Inspect()
// Example Record: (Kind = "Productive_Stall", Reason = "Subject_Equals_Object", Yield = "Iterative self-modeling")

```

* `Inspect()` is a reserved `Pure` operation that **never** propagates an ordinary `Stall`, **never** resolves a `Productive_Stall`, and **never** executes a `Semantic_Proposal`.
* Returns an immutable `Record` containing `Kind` (`"Value"`, `"Instance"`, `"Stall"`, `"Productive_Stall"`, or `"Semantic_Proposal"`), `Type`, and the value's epistemic metadata fields.

**Resolving Proposals (`Accept` / `Reject`):**

* `Proposal.Accept()` promotes a `Semantic_Proposal`'s candidate expression into evaluation under the caller's active effect and capability contracts. Calling `.Accept()` on any non-proposal value yields `Stall(Reason = "Type_Mismatch")`.
* `Proposal.Reject(Note = "...")` declines the proposal without executing it and returns `Null`.

---

#### 3.6 Scoped Context (`With`) & Atomic `Transaction`

**Scoped Target Context (`With`):**

```uypocode
Leaf_A.With {
    It.Damage_Level = 3
    It.Organ_Type = "Leaf"
    It
}

```

* Evaluates the receiver once, binds `It` inside the block, and returns the block's final expression. Propagates immediately if the receiver is an ordinary `Stall`.

**Atomic Workspace Mutations (`Transaction`):**

```uypocode
Transfer := Transaction {
    Must Source.Level >= Amount Else "Insufficient stock"
    Source.Level = Source.Level - Amount
    Target.Level = Target.Level + Amount
    "Committed"
}

```

* **Requires `: Write` effect.**
* **All-or-Nothing Commit:** If the block finishes normally (including returning a `Productive_Stall`), all Workspace writes commit atomically and the block's value is returned.
* **Automatic Rollback:** If any operation inside the block yields an unhandled ordinary `Stall`, every Workspace write made inside the transaction rolls back completely and the `Stall` is returned.
* **External Effect Prohibition:** Calling any `External` operation inside a `Transaction` is strictly forbidden; the runtime **MUST** abort the transaction, roll back prior writes, and return `Stall(Reason = "External_In_Transaction")` **before** the external action executes.
* **Nested Transactions:** A nested `Transaction` rolls back only its own writes on an inner caught stall; an uncaught stall propagates and rolls back enclosing transactions as well.

---

#### 3.7 Formatting & Host I/O Shorthands

Standard text formatting is `Pure` and keeps ordinary `Text` literals free of hidden interpolation syntax; Host I/O always requires explicit `External` capabilities.

| Operation | Effect | Behavior |
| --- | --- | --- |
| `Format(Template, Args...)` | `Pure` | Replaces `{0}`, `{1}` (positional) or `{Name}` (named) placeholders using `.To_Text()` on values. Use `{{` and `}}` for literal braces. Stalls on missing placeholders. |
| `Host.Emit(Value)` | `External("Emit")` | Emits `Value` (formatted as `Text`) to the Host output stream; returns `Null`. |
| `Host.Capture(Prompt = "")` | `External("Capture")` | Displays optional `Prompt` and reads a `Text` response from the Host; stalls with `Missing_Capability` if `"Capture"` is absent. |

```uypocode
Msg := Format("Stock {Name}: {Level} {Unit}", Name = "Water", Level = Water.Level, Unit = Water.Unit)
Host.Emit(Msg)

```

---

#### 3.8 Precise English Surface (Section 3.0 Forms)

The following controlled English patterns compile deterministically into Section 3.0 canonical grammar without generating a `Semantic_Proposal`:

| Precise English Form | Canonical v6 Compilation |
| --- | --- |
| *"If `<Cond>`, `<Body>` [; otherwise if `<Cond2>`, `<Body2>`] [; otherwise `<ElseBody>`]."* | `If <Cond> { <Body> } [Else If <Cond2> { <Body2> }] [Else { <ElseBody> }]` |
| *"When `<Subj>` is `<P1>` => `<B1>`; `<P2>` => `<B2>`; otherwise => `<B3>`."* | `When <Subj> { <P1> => <B1> <P2> => <B2> Else => <B3> }` |
| *"For each [`<Item>` in] `<List>`, `<Body>`."* | `<List>.Each[(<Item>)] { <Body> }` |
| *"Repeat `<N>` times: `<Body>`."* | `<N>.Times { <Body> }` |
| *"While `<Cond>`, `<Body>`."* | `While <Cond> { <Body> }` |
| *"Try `<Body>`; if it stalls, `<Fallback>`."* | `Try { <Body> } On_Stall { <Fallback> }` |
| *"Require that `<Cond>` (or stall with `<Reason>`)."* | `Must <Cond> Else "<Reason>"` |
| *"Inspect `<Val>`."* | `<Val>.Inspect()` |
| *"With `<Target>`, `<Body>`."* | `<Target>.With { <Body> }` |
| *"In a transaction, `<Body>`."* | `Transaction { <Body> }` |

**Round-Trip Example:**

> **Precise English:** Try in a transaction: require that Source.Level is at least Amount (or stall with "Insufficient stock"), decrease Source.Level by Amount, increase Target.Level by Amount, and return "Transferred"; if it stalls, inspect it.

Compiles deterministically to:

```uypocode
Try {
    Transaction {
        Must Source.Level >= Amount Else "Insufficient stock"
        Source.Level = Source.Level - Amount
        Target.Level = Target.Level + Amount
        "Transferred"
    }
} On_Stall {
    It.Inspect()
}

```

---

### Section 4.0: The Precise English Bridge (Controlled Natural Language)

---

#### 4.1 Purpose & The Translation Contract

**Precise English** is Uypocode v6's official human-facing surface syntax. It is **not** a separate runtime and **not** a permissive natural-language chatbot mode; it is a Controlled Natural Language (CNL) that compiles through `Core.English` into canonical v6 code before evaluation.

```text
Precise English Input
    -> Core.English.Compile()
        ├── Exact CNL Match         -> Canonical v6 AST -> Evaluator
        └── Ambiguous / Free Prose  -> Strict: Stall("English_Parse_Failed")
                                       Guided/Open: Semantic_Proposal (awaits .Accept())

```

**Core Guarantees:**

1. **Semantic Equivalence:** Valid Precise English compiles to the exact same AST, type checks, effect contracts, and stall semantics as canonical v6 syntax.
2. **Auditability (Show the Contract):** Whenever an LLM Translator compiles Precise English into Workspace mutations or declarations, it **SHOULD** surface the canonical v6 translation alongside (or prior to) execution so the human can verify what was compiled.
3. **Zero Silent Guessing:** Ambiguity, undefined verbs, or unresolved pronouns **MUST NOT** be silently resolved into state mutations.
4. **Epistemic Firewall:** Natural-language phrasing **MUST NOT** override `Boundary.Does_Not_Grant`, bypass `: Read_Only`, relax `: Strict` mode, or fabricate missing Host capabilities (e.g., phrasing like *"Assume the clock says noon"* or *"Pretend the plant intends to warn its neighbor"* is rejected or marked non-factual).

---

#### 4.2 Lexical & Structural Rules

Precise English uses lightweight typographic cues so humans can write cleanly while parsers and LLM Translators separate symbols from English glue words without guessing:

| Element | Precise English Convention | Compilation Rule |
| --- | --- | --- |
| **Identifiers** | `PascalCase` / `Snake_Case` or backticks (``my_var``) | Binds directly to Uypocode symbols (`Stock`, `Leaf_A`, `Damage_Level`). |
| **Field / Path Access** | `Target.Field` or `Field of Target` | Compiles to `Target.Field` (e.g., *"Level of Water"* → `Water.Level`). |
| **Literals** | `"quoted text"`, `42`, `3.14`, `True`, `False`, `Null`, `[a, b]` | Compiles directly to canonical literals. |
| **Statements** | Terminated by `.` or newline; chained in clauses with `;` or `, then` | Executes sequentially in source order. |
| **Blocks** | Introduced by `:` with indented lines, or inline clauses separated by `;` | Compiles to `{ ... }` lexical blocks. |
| **Inline Math & Symbols** | Standard canonical operators (`+`, `-`, `*`, `/`, `==`, `>=`, `->`) | **MAY** be mixed freely inside Precise English sentences for brevity. |
| **Non-Executable Notes** | `Note: ...` or parenthetical `(Note: ...)` | Preserved as `//` comments; never compiled into executable statements. |

**Keyword Case Insensitivity:** English structural keywords (*Define*, *Create*, *Set*, *If*, *Otherwise*, *For each*, *Show*, *Inspect*) are **case-insensitive** so normal sentence capitalization works naturally. Uypocode identifiers remain **case-sensitive** (`Stock` ≠ `stock`).

---

#### 4.3 Authoritative CNL Phrase Grammar

The following patterns form the deterministic core of Precise English. Any conforming parser or LLM Translator **MUST** compile these forms directly across all modes (`Strict`, `Guided`, `Open`) without emitting a `Semantic_Proposal`.

**Modules & Declarations:**

| Precise English Form | Canonical v6 Compilation |
| --- | --- |
| *"Define dictionary `<Name>` [version `<V>`] for `<Desc>`."* | `Dictionary <Name> { "<Desc>" Version = "<V>" }` |
| *"Import `<Mod>` [version `<V>`] [as `<Alias>`]."* | `Import <Mod>[@"<V>"] [as <Alias>]` |
| *"Import `<A>` and `<B>` from `<Mod>`."* | `Import <Mod>.{<A>, <B>}` |
| *"Boundary: models `<X>`; does not grant `<Y>`."* | `Boundary { Models = "<X>" Does_Not_Grant = ["<Y>"] }` |
| *"Define [an extensible / a read-only / an abstract] [guided / open] `<Name>` structure [extending `<Parent>`] [representing `<Desc>`] with `<Fields>`."* | `Structure <Name> [extends <Parent>] [: Mods] { "<Desc>" <Fields> }` |
| *"Define a [`<Effects>`] relation `<Rel>` on `<Struct>` [taking `<Params>`] [returning `<Ret>`]: `<Body>`"* | `Relation <Struct>.<Rel>(<Params>) [-> <Ret>] [: <Effects>] { <Body> }` |
| *"Define a [`<Effects>`] function `<Fn>` [taking `<Params>`] [returning `<Ret>`]: `<Body>`"* | `Function <Fn>(<Params>) [-> <Ret>] [: <Effects>] { <Body> }` |
| *"Contract: `<Rule 1>`; `<Rule 2>`."* | `Contract = ["<Rule 1>", "<Rule 2>"]` |

**Bindings, State & Invocation:**

| Precise English Form | Canonical v6 Compilation |
| --- | --- |
| *"Let `<Var>` be `<Expr>`."* | `<Var> := <Expr>` |
| *"Create `<Var>` as a new `<Struct>` [with `<F>` `<Val>`, ...]."* | `<Var> := <Struct>.New(<F> = <Val>, ...)` |
| *"Set `<Target>` to `<Expr>`."* | `<Target> = <Expr>` |
| *"Increase `<Target>` by `<N>`." / "Decrease `<Target>` by `<N>`."* | `<Target> = <Target> + <N>` / `<Target> = <Target> - <N>` |
| *"Run `<Target>.<Rel>` [with `<Args>`]."* / *"Call `<Fn>` [with `<Args>`]."* | `<Target>.<Rel>(<Args>)` / `<Fn>(<Args>)` |
| *"Pipe `<Val>` through `<Op1>` [with `<A>`], then `<Op2>` [with `<B>`]."* | `<Val>.<Op1>(<A>).<Op2>(<B>)` |
| *"Snapshot `<Inst>` [as `<Var>`] [labeled `<Label>`]."* | `<Var> := <Inst>.Snapshot(Label = "<Label>")` |
| *"Restore `<Inst>` from `<Snap>`."* | `<Inst>.Restore(<Snap>)` |

**Control Flow & Epistemic Operations:**

| Precise English Form | Canonical v6 Compilation |
| --- | --- |
| *"If `<Cond>`, `<Body>` [; otherwise if `<Cond2>`, `<Body2>`] [; otherwise `<Else>`]."* | `If <Cond> { <Body> } [Else If <Cond2> { <Body2> }] [Else { <Else> }]` |
| *"When `<Subj>` is `<P1>` => `<B1>`; `<P2>` => `<B2>`; otherwise => `<B3>`."* | `When <Subj> { <P1> => <B1> <P2> => <B2> Else => <B3> }` |
| *"For each [`<Item>` in] `<List>`, `<Body>`."* | `<List>.Each[(<Item>)] { <Body> }` |
| *"Repeat `<N>` times: `<Body>`."* | `<N>.Times { <Body> }` |
| *"While `<Cond>`, `<Body>`."* | `While <Cond> { <Body> }` |
| *"Require that `<Cond>` [(or stall with `<Reason>`)]."* | `Must <Cond> [Else "<Reason>"]` |
| *"Try `<Body>`; if it stalls, `<Fallback>`."* | `Try { <Body> } On_Stall { <Fallback> }` |
| *"In a transaction: `<Body>`."* | `Transaction { <Body> }` |
| *"Mark `<Target>` as a productive stall because `<Reason>` [yielding `<Yield>`]."* | `<Target> := Productive_Stall(Reason = "<Reason>", Yield = "<Yield>")` |
| *"Return `<Expr>`."* / *"Stop the loop [with `<Expr>`]."* / *"Skip this step."* | `Return <Expr>` / `Break [<Expr>]` / `Skip` |

**Interactive Queries & Proposal Commands (Read-Only / Session Helpers):**

| Precise English Form | Canonical v6 Compilation |
| --- | --- |
| *"Show `<Expr>`."* / *"What is `<Expr>`?"* | Evaluates `<Expr>` and displays value in session output (read-only) |
| *"Inspect `<Expr>`."* | `<Expr>.Inspect()` |
| *"Compare `<Inst>` against `<Snap>`."* / *"Diff `<A>` and `<B>`."* | `<Inst>.Diff(<Snap>)` / `<A>.Diff(<B>)` |
| *"Accept `<Proposal>`."* / *"Accept the proposal."* | `<Proposal>.Accept()` *(targets most recent pending proposal if singular)* |
| *"Reject `<Proposal>` [because `<Note>`]."* | `<Proposal>.Reject(Note = "<Note>")` |

---

#### 4.4 Expression Phrasing & Precedence Safety

English operator phrases map one-to-one to Section 2.3 operators:

| Category | Precise English Phrase | Canonical Operator |
| --- | --- | --- |
| **Arithmetic** | `plus` / `minus` / `times` / `divided by` / `modulo` | `+` / `-` / `*` / `/` / `%` |
| **Comparison** | `equals` (`is`) / `does not equal` (`is not`) | `==` / `!=` |
| **Ordering** | `is greater than` / `is at least` / `is less than` / `is at most` | `>` / `>=` / `<` / `<=` |
| **Boolean** | `and` / `or` / `not` | `and` / `or` / `not` |
| **Membership** | `contains` | `.Contains(...)` |

**Mandatory Disambiguation Rules:**

1. **No Unparenthesized Mixed `and` / `or`:** Because English readers frequently disagree on whether *"A and B or C"* means `(A and B) or C` or `A and (B or C)`, mixing `and` and `or` at the same level in a Precise English clause without parentheses **MUST** stall with `Stall(Reason = "Ambiguous_Precedence")`. Write `"(A and B) or C"` or `"A and (B or C)"`.
2. **Explicit Grouping:** Parentheses `(...)` are always honored identically in Precise English and canonical code.
3. **`is` vs. `==`:** Bare `is` compiles to `==` only between value expressions (e.g., *"Status is 'Empty'"*). Type checks use *"is a `<Structure>`"* (`.Is(<Structure>)`) or *"is in the `<Structure>` lineage"* (`.Is_Lineage(<Structure>)`).

---

#### 4.5 Controlled Pronoun & Anaphora Resolution

Canonical v6 allows only four strictly scoped pronouns (`Self`, `It`, `Item`, `Index`). Precise English adds narrow, deterministic anaphora rules so humans can write naturally without introducing silent misbinding:

1. **Inside a `Relation` Body:**
* *"its `<Field>`"*, *"itself"*, or *"the `<Subject_Structure>`"* compiles deterministically to `Self.<Field>` or `Self`.
* Example: inside `Relation Counter.Increment`, *"increase its Value by 1 and return itself"* compiles to `Self.Value = Self.Value + 1; Self`.


2. **Inside `On_Stall`, `.With`, or `.Each`:**
* *"it"* / *"its `<Field>`"* inside `if it stalls, ...` or `With X, ...` compiles to `It` / `It.<Field>`.
* *"the item"* / *"each item"* inside `For each ...` compiles to `Item`.


3. **Adjacent Single-Subject Carryover:**
* Across consecutive top-level statements, *"it"* or *"its `<Field>`"* resolves deterministically **if and only if** the immediately preceding statement declared or operated on exactly one unambiguous subject instance or binding:
> Create `Tank` as a new `Stock` with `Level` 50 and `Unit` "liters".
> Increase its `Level` by 10. *(Resolves unambiguously to `Tank.Level`)*




4. **Multi-Subject Prohibition:**
* If the preceding statement referenced two or more candidate instances (e.g., *"Transfer 10 from `Source` to `Target`. Set its `Level` to 0."*), the Translator **MUST NOT** guess.
* In `Strict` mode, return `Stall(Reason = "Ambiguous_Pronoun", Pronoun = "its", Candidates = ["Source", "Target"])`.
* In `Guided` or `Open` mode, emit a `Semantic_Proposal` listing the candidate resolutions for human confirmation.



---

#### 4.6 Handling Free Prose, Ambiguity & Mode Behavior

When a user writes English that falls outside the deterministic grammar in §4.3 (e.g., *"dampen the loop a little bit"* or *"connect the two roots with a fungal path"*), compilation obeys the active scope's `Mode`:

| Active Mode | Result of Non-Canonical English | Required Diagnostic / Payload |
| --- | --- | --- |
| **`Strict`** | Ordinary `Stall(Reason = "English_Parse_Failed")` | Includes `Source_Text`, the exact phrase that failed to parse, and a `Resume_Hint` showing a valid CNL rewrite. Zero state changes occur. |
| **`Guided`** | `Semantic_Proposal` | Proposes canonical v6 code using **only** symbols and relations already registered in the active module and imports, respecting `Boundary.Does_Not_Grant`. |
| **`Open`** | `Semantic_Proposal` | May propose new exploratory `Structure` or `Relation` drafts alongside canonical code, clearly marked as proposed drafts and still respecting `Boundary.Does_Not_Grant`. |

**Proposal Review Contract:**

* A `Semantic_Proposal` generated from English **MUST** show its full `Candidate` canonical v6 code before it can be accepted.
* Calling `.Accept()` (or saying *"Accept the proposal"*) validates the compiled canonical code through the standard Section 2.0–3.0 type, effect, and capability checks before executing.
* Rejecting a proposal leaves Workspace state completely untouched.

---

#### 4.7 `Core.English` Service & Bidirectional Round-Trip

The `Core.English` handle exposes the translation bridge programmatically as `Pure` operations (except where `Guided`/`Open` invokes the `"Semantic_Provider"` host capability):

| Operation | Signature | Effect | Behavior |
| --- | --- | --- | --- |
| `English.Compile(Text, Mode = Strict)` | `(Text, Mode?) -> Logic | Semantic_Proposal | Stall` | `Pure` *(or `External("Semantic_Provider")` in Guided/Open)* | Compiles Precise English into an unevaluated `Logic` block (or `Semantic_Proposal` / `Stall`). Does not execute it. |
| `English.Render(Target)` | `(Logic | Reference) -> Text` | `Pure` | Deterministically renders a canonical v6 AST or Registry declaration back into Precise English. |
| `English.Explain(Val)` | `(Stall | Productive_Stall | Semantic_Proposal) -> Text` | `Pure` | Formats an epistemic value into a concise, factual human explanation without inventing causes or resolving productive stalls. |

**End-to-End Bidirectional Example:**

*Human Input (Precise English):*

> Define a `Leaf` structure representing "Sensing leaf organ" with `Damage`: Number = 0 and `Emitting`: Boolean = False.
> Define a Write relation `Wound` on `Leaf` taking `Severity`: Number returning `Leaf`:
> Require that `Severity` is greater than 0 (or stall with "Severity must be positive").
> Increase its `Damage` by `Severity`.
> If its `Damage` is at least 3, set its `Emitting` to True.
> Return itself.
> Create `L1` as a new `Leaf`.
> Snapshot `L1` as `Before` labeled "Healthy".
> Run `L1.Wound` with 4.
> Compare `L1` against `Before`.

*Deterministic Canonical v6 Compilation:*

```uypocode
Structure Leaf {
    "Sensing leaf organ"
    Damage: Number = 0
    Emitting: Boolean = False
}

Relation Leaf.Wound(Severity: Number) -> Leaf : Write {
    Must Severity > 0 Else "Severity must be positive"
    Self.Damage = Self.Damage + Severity
    If Self.Damage >= 3 {
        Self.Emitting = True
    }
    Self
}

L1 := Leaf.New()
Before := L1.Snapshot(Label = "Healthy")
L1.Wound(4)
L1.Diff(Before)

```

*Rendered Output (`L1.Diff(Before)`):*

```uypocode
(Damage = (From = 0, To = 4), Emitting = (From = False, To = True))

```

---

### Section 4.0: The Precise English Bridge (Controlled Natural Language)

---

#### 4.1 Purpose & The Translation Contract

**Precise English** is Uypocode v6's official human-facing surface syntax. It is **not** a separate runtime and **not** a permissive natural-language chatbot mode; it is a Controlled Natural Language (CNL) that compiles through `Core.English` into canonical v6 code before evaluation.

```text
Precise English Input
    -> Core.English.Compile()
        ├── Exact CNL Match         -> Canonical v6 AST -> Evaluator
        └── Ambiguous / Free Prose  -> Strict: Stall("English_Parse_Failed")
                                       Guided/Open: Semantic_Proposal (awaits .Accept())

```

**Core Guarantees:**

1. **Semantic Equivalence:** Valid Precise English compiles to the exact same AST, type checks, effect contracts, and stall semantics as canonical v6 syntax.
2. **Auditability (Show the Contract):** Whenever an LLM Translator compiles Precise English into Workspace mutations or declarations, it **SHOULD** surface the canonical v6 translation alongside (or prior to) execution so the human can verify what was compiled.
3. **Zero Silent Guessing:** Ambiguity, undefined verbs, or unresolved pronouns **MUST NOT** be silently resolved into state mutations.
4. **Epistemic Firewall:** Natural-language phrasing **MUST NOT** override `Boundary.Does_Not_Grant`, bypass `: Read_Only`, relax `: Strict` mode, or fabricate missing Host capabilities (e.g., phrasing like *"Assume the clock says noon"* or *"Pretend the plant intends to warn its neighbor"* is rejected or marked non-factual).

---

#### 4.2 Lexical & Structural Rules

Precise English uses lightweight typographic cues so humans can write cleanly while parsers and LLM Translators separate symbols from English glue words without guessing:

| Element | Precise English Convention | Compilation Rule |
| --- | --- | --- |
| **Identifiers** | `PascalCase` / `Snake_Case` or backticks (``my_var``) | Binds directly to Uypocode symbols (`Stock`, `Leaf_A`, `Damage_Level`). |
| **Field / Path Access** | `Target.Field` or `Field of Target` | Compiles to `Target.Field` (e.g., *"Level of Water"* → `Water.Level`). |
| **Literals** | `"quoted text"`, `42`, `3.14`, `True`, `False`, `Null`, `[a, b]` | Compiles directly to canonical literals. |
| **Statements** | Terminated by `.` or newline; chained in clauses with `;` or `, then` | Executes sequentially in source order. |
| **Blocks** | Introduced by `:` with indented lines, or inline clauses separated by `;` | Compiles to `{ ... }` lexical blocks. |
| **Inline Math & Symbols** | Standard canonical operators (`+`, `-`, `*`, `/`, `==`, `>=`, `->`) | **MAY** be mixed freely inside Precise English sentences for brevity. |
| **Non-Executable Notes** | `Note: ...` or parenthetical `(Note: ...)` | Preserved as `//` comments; never compiled into executable statements. |

**Keyword Case Insensitivity:** English structural keywords (*Define*, *Create*, *Set*, *If*, *Otherwise*, *For each*, *Show*, *Inspect*) are **case-insensitive** so normal sentence capitalization works naturally. Uypocode identifiers remain **case-sensitive** (`Stock` ≠ `stock`).

---

#### 4.3 Authoritative CNL Phrase Grammar

The following patterns form the deterministic core of Precise English. Any conforming parser or LLM Translator **MUST** compile these forms directly across all modes (`Strict`, `Guided`, `Open`) without emitting a `Semantic_Proposal`.

**Modules & Declarations:**

| Precise English Form | Canonical v6 Compilation |
| --- | --- |
| *"Define dictionary `<Name>` [version `<V>`] for `<Desc>`."* | `Dictionary <Name> { "<Desc>" Version = "<V>" }` |
| *"Import `<Mod>` [version `<V>`] [as `<Alias>`]."* | `Import <Mod>[@"<V>"] [as <Alias>]` |
| *"Import `<A>` and `<B>` from `<Mod>`."* | `Import <Mod>.{<A>, <B>}` |
| *"Boundary: models `<X>`; does not grant `<Y>`."* | `Boundary { Models = "<X>" Does_Not_Grant = ["<Y>"] }` |
| *"Define [an extensible / a read-only / an abstract] [guided / open] `<Name>` structure [extending `<Parent>`] [representing `<Desc>`] with `<Fields>`."* | `Structure <Name> [extends <Parent>] [: Mods] { "<Desc>" <Fields> }` |
| *"Define a [`<Effects>`] relation `<Rel>` on `<Struct>` [taking `<Params>`] [returning `<Ret>`]: `<Body>`"* | `Relation <Struct>.<Rel>(<Params>) [-> <Ret>] [: <Effects>] { <Body> }` |
| *"Define a [`<Effects>`] function `<Fn>` [taking `<Params>`] [returning `<Ret>`]: `<Body>`"* | `Function <Fn>(<Params>) [-> <Ret>] [: <Effects>] { <Body> }` |
| *"Contract: `<Rule 1>`; `<Rule 2>`."* | `Contract = ["<Rule 1>", "<Rule 2>"]` |

**Bindings, State & Invocation:**

| Precise English Form | Canonical v6 Compilation |
| --- | --- |
| *"Let `<Var>` be `<Expr>`."* | `<Var> := <Expr>` |
| *"Create `<Var>` as a new `<Struct>` [with `<F>` `<Val>`, ...]."* | `<Var> := <Struct>.New(<F> = <Val>, ...)` |
| *"Set `<Target>` to `<Expr>`."* | `<Target> = <Expr>` |
| *"Increase `<Target>` by `<N>`." / "Decrease `<Target>` by `<N>`."* | `<Target> = <Target> + <N>` / `<Target> = <Target> - <N>` |
| *"Run `<Target>.<Rel>` [with `<Args>`]."* / *"Call `<Fn>` [with `<Args>`]."* | `<Target>.<Rel>(<Args>)` / `<Fn>(<Args>)` |
| *"Pipe `<Val>` through `<Op1>` [with `<A>`], then `<Op2>` [with `<B>`]."* | `<Val>.<Op1>(<A>).<Op2>(<B>)` |
| *"Snapshot `<Inst>` [as `<Var>`] [labeled `<Label>`]."* | `<Var> := <Inst>.Snapshot(Label = "<Label>")` |
| *"Restore `<Inst>` from `<Snap>`."* | `<Inst>.Restore(<Snap>)` |

**Control Flow & Epistemic Operations:**

| Precise English Form | Canonical v6 Compilation |
| --- | --- |
| *"If `<Cond>`, `<Body>` [; otherwise if `<Cond2>`, `<Body2>`] [; otherwise `<Else>`]."* | `If <Cond> { <Body> } [Else If <Cond2> { <Body2> }] [Else { <Else> }]` |
| *"When `<Subj>` is `<P1>` => `<B1>`; `<P2>` => `<B2>`; otherwise => `<B3>`."* | `When <Subj> { <P1> => <B1> <P2> => <B2> Else => <B3> }` |
| *"For each [`<Item>` in] `<List>`, `<Body>`."* | `<List>.Each[(<Item>)] { <Body> }` |
| *"Repeat `<N>` times: `<Body>`."* | `<N>.Times { <Body> }` |
| *"While `<Cond>`, `<Body>`."* | `While <Cond> { <Body> }` |
| *"Require that `<Cond>` [(or stall with `<Reason>`)]."* | `Must <Cond> [Else "<Reason>"]` |
| *"Try `<Body>`; if it stalls, `<Fallback>`."* | `Try { <Body> } On_Stall { <Fallback> }` |
| *"In a transaction: `<Body>`."* | `Transaction { <Body> }` |
| *"Mark `<Target>` as a productive stall because `<Reason>` [yielding `<Yield>`]."* | `<Target> := Productive_Stall(Reason = "<Reason>", Yield = "<Yield>")` |
| *"Return `<Expr>`."* / *"Stop the loop [with `<Expr>`]."* / *"Skip this step."* | `Return <Expr>` / `Break [<Expr>]` / `Skip` |

**Interactive Queries & Proposal Commands (Read-Only / Session Helpers):**

| Precise English Form | Canonical v6 Compilation |
| --- | --- |
| *"Show `<Expr>`."* / *"What is `<Expr>`?"* | Evaluates `<Expr>` and displays value in session output (read-only) |
| *"Inspect `<Expr>`."* | `<Expr>.Inspect()` |
| *"Compare `<Inst>` against `<Snap>`."* / *"Diff `<A>` and `<B>`."* | `<Inst>.Diff(<Snap>)` / `<A>.Diff(<B>)` |
| *"Accept `<Proposal>`."* / *"Accept the proposal."* | `<Proposal>.Accept()` *(targets most recent pending proposal if singular)* |
| *"Reject `<Proposal>` [because `<Note>`]."* | `<Proposal>.Reject(Note = "<Note>")` |

---

#### 4.4 Expression Phrasing & Precedence Safety

English operator phrases map one-to-one to Section 2.3 operators:

| Category | Precise English Phrase | Canonical Operator |
| --- | --- | --- |
| **Arithmetic** | `plus` / `minus` / `times` / `divided by` / `modulo` | `+` / `-` / `*` / `/` / `%` |
| **Comparison** | `equals` (`is`) / `does not equal` (`is not`) | `==` / `!=` |
| **Ordering** | `is greater than` / `is at least` / `is less than` / `is at most` | `>` / `>=` / `<` / `<=` |
| **Boolean** | `and` / `or` / `not` | `and` / `or` / `not` |
| **Membership** | `contains` | `.Contains(...)` |

**Mandatory Disambiguation Rules:**

1. **No Unparenthesized Mixed `and` / `or`:** Because English readers frequently disagree on whether *"A and B or C"* means `(A and B) or C` or `A and (B or C)`, mixing `and` and `or` at the same level in a Precise English clause without parentheses **MUST** stall with `Stall(Reason = "Ambiguous_Precedence")`. Write `"(A and B) or C"` or `"A and (B or C)"`.
2. **Explicit Grouping:** Parentheses `(...)` are always honored identically in Precise English and canonical code.
3. **`is` vs. `==`:** Bare `is` compiles to `==` only between value expressions (e.g., *"Status is 'Empty'"*). Type checks use *"is a `<Structure>`"* (`.Is(<Structure>)`) or *"is in the `<Structure>` lineage"* (`.Is_Lineage(<Structure>)`).

---

#### 4.5 Controlled Pronoun & Anaphora Resolution

Canonical v6 allows only four strictly scoped pronouns (`Self`, `It`, `Item`, `Index`). Precise English adds narrow, deterministic anaphora rules so humans can write naturally without introducing silent misbinding:

1. **Inside a `Relation` Body:**
* *"its `<Field>`"*, *"itself"*, or *"the `<Subject_Structure>`"* compiles deterministically to `Self.<Field>` or `Self`.
* Example: inside `Relation Counter.Increment`, *"increase its Value by 1 and return itself"* compiles to `Self.Value = Self.Value + 1; Self`.


2. **Inside `On_Stall`, `.With`, or `.Each`:**
* *"it"* / *"its `<Field>`"* inside `if it stalls, ...` or `With X, ...` compiles to `It` / `It.<Field>`.
* *"the item"* / *"each item"* inside `For each ...` compiles to `Item`.


3. **Adjacent Single-Subject Carryover:**
* Across consecutive top-level statements, *"it"* or *"its `<Field>`"* resolves deterministically **if and only if** the immediately preceding statement declared or operated on exactly one unambiguous subject instance or binding:
> Create `Tank` as a new `Stock` with `Level` 50 and `Unit` "liters".
> Increase its `Level` by 10. *(Resolves unambiguously to `Tank.Level`)*




4. **Multi-Subject Prohibition:**
* If the preceding statement referenced two or more candidate instances (e.g., *"Transfer 10 from `Source` to `Target`. Set its `Level` to 0."*), the Translator **MUST NOT** guess.
* In `Strict` mode, return `Stall(Reason = "Ambiguous_Pronoun", Pronoun = "its", Candidates = ["Source", "Target"])`.
* In `Guided` or `Open` mode, emit a `Semantic_Proposal` listing the candidate resolutions for human confirmation.



---

#### 4.6 Handling Free Prose, Ambiguity & Mode Behavior

When a user writes English that falls outside the deterministic grammar in §4.3 (e.g., *"dampen the loop a little bit"* or *"connect the two roots with a fungal path"*), compilation obeys the active scope's `Mode`:

| Active Mode | Result of Non-Canonical English | Required Diagnostic / Payload |
| --- | --- | --- |
| **`Strict`** | Ordinary `Stall(Reason = "English_Parse_Failed")` | Includes `Source_Text`, the exact phrase that failed to parse, and a `Resume_Hint` showing a valid CNL rewrite. Zero state changes occur. |
| **`Guided`** | `Semantic_Proposal` | Proposes canonical v6 code using **only** symbols and relations already registered in the active module and imports, respecting `Boundary.Does_Not_Grant`. |
| **`Open`** | `Semantic_Proposal` | May propose new exploratory `Structure` or `Relation` drafts alongside canonical code, clearly marked as proposed drafts and still respecting `Boundary.Does_Not_Grant`. |

**Proposal Review Contract:**

* A `Semantic_Proposal` generated from English **MUST** show its full `Candidate` canonical v6 code before it can be accepted.
* Calling `.Accept()` (or saying *"Accept the proposal"*) validates the compiled canonical code through the standard Section 2.0–3.0 type, effect, and capability checks before executing.
* Rejecting a proposal leaves Workspace state completely untouched.

---

#### 4.7 `Core.English` Service & Bidirectional Round-Trip

The `Core.English` handle exposes the translation bridge programmatically as `Pure` operations (except where `Guided`/`Open` invokes the `"Semantic_Provider"` host capability):

| Operation | Signature | Effect | Behavior |
| --- | --- | --- | --- |
| `English.Compile(Text, Mode = Strict)` | `(Text, Mode?) -> Logic | Semantic_Proposal | Stall` | `Pure` *(or `External("Semantic_Provider")` in Guided/Open)* | Compiles Precise English into an unevaluated `Logic` block (or `Semantic_Proposal` / `Stall`). Does not execute it. |
| `English.Render(Target)` | `(Logic | Reference) -> Text` | `Pure` | Deterministically renders a canonical v6 AST or Registry declaration back into Precise English. |
| `English.Explain(Val)` | `(Stall | Productive_Stall | Semantic_Proposal) -> Text` | `Pure` | Formats an epistemic value into a concise, factual human explanation without inventing causes or resolving productive stalls. |

**End-to-End Bidirectional Example:**

*Human Input (Precise English):*

> Define a `Leaf` structure representing "Sensing leaf organ" with `Damage`: Number = 0 and `Emitting`: Boolean = False.
> Define a Write relation `Wound` on `Leaf` taking `Severity`: Number returning `Leaf`:
> Require that `Severity` is greater than 0 (or stall with "Severity must be positive").
> Increase its `Damage` by `Severity`.
> If its `Damage` is at least 3, set its `Emitting` to True.
> Return itself.
> Create `L1` as a new `Leaf`.
> Snapshot `L1` as `Before` labeled "Healthy".
> Run `L1.Wound` with 4.
> Compare `L1` against `Before`.

*Deterministic Canonical v6 Compilation:*

```uypocode
Structure Leaf {
    "Sensing leaf organ"
    Damage: Number = 0
    Emitting: Boolean = False
}

Relation Leaf.Wound(Severity: Number) -> Leaf : Write {
    Must Severity > 0 Else "Severity must be positive"
    Self.Damage = Self.Damage + Severity
    If Self.Damage >= 3 {
        Self.Emitting = True
    }
    Self
}

L1 := Leaf.New()
Before := L1.Snapshot(Label = "Healthy")
L1.Wound(4)
L1.Diff(Before)

```

*Rendered Output (`L1.Diff(Before)`):*

```uypocode
(Damage = (From = 0, To = 4), Emitting = (From = False, To = True))

```

---


