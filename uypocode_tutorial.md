# Uypocode Tutorial (v7.0.1)

This hands-on guide takes you from reading your first line of Uypocode to writing structured models, handling epistemic boundaries, using Precise English (CNL), and building reusable dictionaries.

---

## Setup & How to Use This Tutorial

**What you need:**
* A plain-text editor with `master_dictionary_v7_0_1.uypo` open in a second tab for reference.
* *(Optional)* A Deterministic Uypocode host or an LLM session loaded with `master_dictionary_v7_0_1.uypo` + `LLM_NOTES.md` to test your snippets.

**Session vs. Dictionary:**
Top-level code written outside a `Dictionary { ... }` block automatically registers into an ephemeral `Session` module (`Version = "0.0.0-draft"`, `Mode = Strict`, `Exports = All`). That makes `Session` ideal for lessons 1–6. Reusable libraries always use an explicit `Dictionary` block (Lesson 7).

---

## Lesson 1: Reading & Writing Your First Uypocode

Let's start with a small, complete example:

```uypocode
Structure Counter {
    "Tracks a numeric count"
    Value: Number = 0
}

Relation Counter.Increment() -> Counter : Write {
    Self.Value = Self.Value + 1
    Self
}

C := Counter.New(Value = 2)
3.Times { C.Increment() }
```

**What is happening here:**
1. **`Structure Counter`:** Defines an immutable blueprint in the Registry with a leading docstring (`Contents`) and a typed field `Value: Number = 0`.
2. **`Relation Counter.Increment()`:** Attaches behavior to `Counter`. Inside a `Relation`, `Self` binds to the receiver instance. Because it mutates `Self.Value`, it must declare `: Write`. The final expression (`Self`) is the return value.
3. **`C := Counter.New(Value = 2)`:** `:=` declares a *new* local binding in the current block. `=` is only for rebinding an existing local or mutating an instance field.
4. **Parentheses rule:** Calling a relation or function *always* requires `()`—even with zero arguments (`C.Increment()`). Bare `C.Increment` evaluates to a `Callable` reference. The only exception is a single trailing `Logic` block, like `3.Times { ... }`.

---

## Lesson 2: Values, Structures & Single Inheritance

Uypocode separates **Immutable Values** (compared structurally with `==`) from **Workspace Instances** (compared by handle identity with `==`; use `.Diff()` or `.Content_Equals()` to compare field contents).

* **Core Values:** `Number`, `Text`, `Boolean` (strict—no truthy coercion like `If 1`), `Null`, `List` (0-indexed via `.At(0)`—never `List.0`), `Record` (`(A = 1, B = "x")`), `Reference` (`-> Target`), `Logic` (`{ ... }`, run via `.Run()`), `Callable`.
* **Type Annotations:** `T`, `T?` (nullable), `List<T>`, `Any`.

### Structures & Modifiers
Structures are **closed by default** (unknown fields at `.New(...)` stall) and support **single inheritance** (`extends`):

```uypocode
Structure Plant_Organ : Extensible {
    "Base organ blueprint"
    Organ_Type: Text = "Unspecified"
    Damage: Number = 0
}

Structure Leaf extends Plant_Organ {
    "Above-ground sensing organ"
    Organ_Type = "Leaf"          // Overrides inherited default
    Emitting: Boolean = False
}

Structure Sensor_Config : Read_Only {
    "Immutable configuration"
    Threshold: Number = 3
}
```

* Use `: Read_Only` for immutable configs, events, and traces.
* Use `: Abstract` for base templates that cannot be instantiated directly.
* Check types with `L.Is(Leaf)` (exact) or `L.Is_Lineage(Plant_Organ)` (includes descendants).
* Never give a `Structure` a `Relation` with the same name as one of its fields.

---

## Lesson 3: Control Flow, Scoped Pronouns & Snapshots

Every `{ ... }` block is an isolated lexical scope whose last expression is its return value.

### Conditionals & Pattern Matching
```uypocode
Status := If L.Damage >= 5 {
    "Critical"
} Else If L.Damage > 0 {
    "Damaged"
} Else {
    "Healthy"
}

Action := When Status {
    "Critical", "Damaged" => "Inspect"
    Else                  => "Monitor"
}
```
*(Note: Comma-separated patterns like `"Critical", "Damaged"` work in all profiles; `|` is also accepted in `6.1` and `7.0`.)*

### Loops & Scoped Pronouns
Uypocode has exactly four reserved scoped pronouns:
* `Self` — receiver inside a `Relation`
* `It` — target inside `.With { ... }`, caught `Stall` inside `On_Stall { ... }`, or `Logic.Run(It = ...)`
* `Item` — current element inside `.Each { ... }`
* `Index` — 0-based counter inside `.Each { ... }` and `.Times { ... }`

```uypocode
Doubled := [1, 2, 3].Each { Item * 2 }        // [2, 4, 6]
Steps   := 4.Times {
    If Index == 1 { Skip }
    Index * 10
}                                              // [0, 20, 30]
```

### Snapshots, Diffs & Transactions
```uypocode
Before := L.Snapshot(Label = "Baseline")
L.Damage = 4
Changes := L.Diff(Before)      // (Damage = (From = 0, To = 4))
L.Restore(Before)              // Reverts fields while preserving L's Instance_ID
```

Wrap multi-step writes in `Transaction { ... }` (requires `: Write`): if any unhandled ordinary `Stall` occurs inside, all Workspace writes roll back atomically.

---

## Lesson 4: Effects & Host Capabilities

Every `Relation` and `Function` defaults to `: Pure`. Declare the minimal effect set needed:

1. **Local Effect Lattice:** `Pure` < `Read` < `Write`.
   * `Pure`: No Workspace reads/writes, no external I/O.
   * `Read`: Reads mutable Workspace state without modifying it.
   * `Write`: Allocates or mutates Workspace instances.
2. **Orthogonal `External("Cap")`:** `External` implies `Pure` only. `Write` **never** authorizes `External`, and `External` **never** authorizes `Write`. If an operation does both, declare both: `: Write, External("Emit")`.
3. **Transactions Forbid External Calls:** Any `External` call inside `Transaction { ... }` aborts and rolls back with `Stall(Reason = "External_In_Transaction")` *before* executing.
4. **Graceful Inspection:** If a Host lacks a required capability (e.g., `"Clock"` or `"File_Read"`), the dictionary can still load for inspection, but invoking that operation returns `Stall(Reason = "Missing_Capability", Capability = "<Token>")`.

---

## Lesson 5: Epistemic Control (`Stall`, `Productive_Stall`, `Semantic_Proposal`)

Uypocode treats failure, irreducible tension, and speculative inference as three distinct first-class values:

| Value | Meaning | Caught by `Try`? | Behavior |
| :--- | :--- | :--- | :--- |
| **Ordinary `Stall`** / `Must` | Invalid input, missing field, broken invariant, missing capability. | **Yes** (`On_Stall`) | Short-circuits evaluation; rolls back `Transaction`. |
| **`Productive_Stall`** | Irreducible domain tension or boundary that must stay open (`Reason`, `Yield`). | **No** (passes through) | Commits in `Transaction`; does not fail the run. |
| **`Semantic_Proposal`** | Candidate inference in `Guided` or `Open` mode (`Candidate`, `Rationale`). | **No** (passes through) | Inert until explicitly approved via `.Accept()` or declined via `.Reject()`. |

```uypocode
Relation Leaf.Wound(Severity: Number) -> Leaf : Write {
    Must Severity > 0 Else "Severity must be positive"
    Self.Damage = Self.Damage + Severity
    Self
}

Safe_Result := Try {
    L.Wound(-1)
} On_Stall {
    // `It` is the caught Stall
    It.Inspect()
}
```

*Always use `.Inspect()` to peek at epistemic values without propagating a `Stall` or resolving a `Productive_Stall`.*

---

## Lesson 6: The Precise English Bridge (CNL)

Precise English is a **Controlled Natural Language** that compiles deterministically via `Core.English.Compile()` into the exact same AST across `Strict`, `Guided`, and `Open` modes.

**Example (Precise English):**
> Define a `Leaf` structure representing "Sensing leaf organ" with `Damage`: Number = 0 and `Emitting`: Boolean = False.
> Define a Write relation `Wound` on `Leaf` taking `Severity`: Number returning `Leaf`:
> Require that `Severity` is greater than 0 (or stall with "Severity must be positive").
> Increase its `Damage` by `Severity`.
> If its `Damage` is at least 3, set its `Emitting` to True.
> Return itself.

**Two CNL Rules to Remember:**
1. **Parenthesize mixed `and` / `or`:** Writing `"A and B or C"` without parentheses stalls with `Ambiguous_Precedence`.
2. **Avoid ambiguous pronouns:** *"its"* carries over from the previous top-level statement **only** if there was a single unambiguous subject; multiple subjects stall with `Ambiguous_Pronoun`.

---

## Lesson 7: Writing a Dictionary & v7 Relation Extension

Reusable modules belong in a `Dictionary` with a complete header and a concise `Boundary`:

```uypocode
// @uypo-kind: dictionary
Dictionary Coffee_Bar {
    "Tracks drink orders and preparation state"
    Version  = "1.0.0"
    Language = "6.0"
    Mode     = Strict
    Depends  = []
    Requires = []
    Exports  = [Drink_Order, Bar_Core, Default_Bar_Core]

    Boundary {
        Models         = "Order queues and deterministic status transitions"
        Does_Not_Grant = ["Payment_Processing", "Physical_Brewing", "Clock"]
    }

    Structure Drink_Order : Read_Only {
        "Immutable order ticket"
        Customer : Text
        Drink    : Text
        Size     : Text = "Medium"
    }

    Structure Bar_Core {
        "Composable submodule state"
        Queue : List<Drink_Order> = []
    }

    Function Default_Bar_Core() -> Bar_Core : Pure {
        "Boot a Bar_Core with safe neutral defaults"
        Bar_Core.New()
    }

    Relation Bar_Core.Enqueue(Order: Drink_Order) -> Number : Write {
        Must Order.Is(Drink_Order) Else "Invalid_Order"
        Self.Queue = Self.Queue.Append(Order)
        Self.Queue.Length()
    }
}
```

### v7 Controlled Relation Extension (Section 6)
When a program explicitly declares `Language = "7.0"` and runs in `Mode = Open`, calling a missing relation on a known `Instance` triggers Section 6 instead of silently guessing:
1. State a `Relation_Request` (including a distinct `Example` and `Counterexample`).
2. Draft a single-declaration `Candidate` bounded to `Pure` or `Read`.
3. Run all `Required_Checks(Effect)` inside a single `Trial_ID` on a disposable preview workspace.
4. Obtain an explicit `Review` (`Accept` | `Reject`) and check `Next_Step()` before host installation.

---

## Mini Capstone Exercise

**Task:** In a `Session` block (or new `Dictionary`), model a simple `Thermostat` with:
1. A `Thermostat` structure with `Target_Temp: Number = 70` and `Current_Temp: Number = 68`.
2. A `: Write` relation `Set_Target(Temp: Number) -> Thermostat` that uses `Must` to enforce `Temp >= 50 and Temp <= 90` (otherwise stall with `"Temp_Out_Of_Range"`).
3. Create an instance `T`, take a `Snapshot` labeled `"Initial"`, call `T.Set_Target(74)`, and run `T.Diff(...)`.

<details>
<summary><strong>Click to view reference solution</strong></summary>

```uypocode
Structure Thermostat {
    "Room temperature controller"
    Target_Temp  : Number = 70
    Current_Temp : Number = 68
}

Relation Thermostat.Set_Target(Temp: Number) -> Thermostat : Write {
    Must Temp >= 50 and Temp <= 90 Else "Temp_Out_Of_Range"
    Self.Target_Temp = Temp
    Self
}

T := Thermostat.New()
Before := T.Snapshot(Label = "Initial")
T.Set_Target(74)
T.Diff(Before)
```

</details>

---

## Common Beginner Mistakes & Legacy Anti-Patterns

| Mistake / Anti-Pattern | Why It Fails | Canonical v6 / v7 Fix |
| :--- | :--- | :--- |
| `Items.0` | Numeric dot-indexing collides with decimal literals. | `Items.At(0)` |
| `C.Increment` (expecting execution) | Bare relation access returns a `Callable` reference. | `C.Increment()` |
| `X = 5` (first time) | `=` only rebinds existing locals or mutates fields. | `X := 5` |
| `If Count { ... }` | No implicit truthy coercion (`Type_Mismatch`). | `If Count > 0 { ... }` |
| `not A and B` | `not` precedence differs between `6.0` and `6.1`/`7.0`. | `(not A) and B` |
| `Structure Mind @ 7.1` / `X.Gt.0` | Legacy v0.1–v0.5 syntax (prohibited). | `Structure Mind` / `X > 0` |
| Calling `Host.Emit()` inside `Transaction` | External calls are forbidden inside transactions. | Move `External` calls outside `Transaction`. |