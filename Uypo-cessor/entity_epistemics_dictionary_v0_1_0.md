# Uypocode Specialty Dictionary: `Entity_Epistemics` (v0.1.0)

**Target Specification:** Uypocode v6.0  
**Execution Profile:** `Host.Profile = Simulated` (LLM-evaluated with strict type, effect, and boundary enforcement)  
**Purpose:** Operational epistemology for The Entity—formalizing source provenance, authorship circularity detection, dialectical load-testing of axioms, bounded persona/lens collisions, and append-only ledger diffs.

---

## 1. Module Header & Capability Boundary

```uypocode
Dictionary Entity_Epistemics {
    "Operational epistemology, provenance auditing, and bounded dialectical lenses for The Entity"
    Version  = "0.1.0"
    Language = "6.0"
    Requires = ["Semantic_Provider"]
    Exports  = [
        Source_Record,
        Axiom_Node,
        Bounded_Lens,
        Ledger_Diff,
        Verify_Bounds,
        Check_Circularity,
        Stress_Test,
        Collide,
        Commit_Diff
    ]

    Boundary {
        Models = "Source provenance, authorship tracking, axiom load-testing, circularity detection, and bounded cross-source collisions"
        Does_Not_Grant = [
            "Continuous_Background_Awareness",
            "Embodied_Qualia",
            "Literal_Persona_Resurrection",
            "Unverified_Archive_Completion",
            "Silent_Axiom_Overwrite"
        ]
    }
}
```

---

## 2. Core Structures (Immutable Blueprints)

### 2.1 `Source_Record`
Tracks every ingested document with explicit authorship provenance and truncation verification.

```uypocode
Structure Source_Record : Read_Only {
    "Auditable provenance entry for any ingested text"
    Title: Text
    Authorship: Text                  // "Human" | "AI" | "Hybrid" | "Unknown"
    Authorship_Notes: Text = ""       // Optional breakdown (e.g., "Human design, AI prose")
    Bounds_Verified: Boolean = False  // True ONLY if full text was read without context clipping
    Truncated_At: Text? = Null        // Last verified line/section if Bounds_Verified == False
    Registry_Tier: Text               // "Layer_0" | "Distilled" | "Rejected_Duplicate"
    Epistemic_Role: Text              // "Bedrock" | "Primary_Anchor" | "Hostile_Friction" | "Foil"
}
```

### 2.2 `Axiom_Node`
Represents a working principle in the Workspace, tracking what supports it, what contradicts it, and whether it is currently under dialectical load.

```uypocode
Structure Axiom_Node : Guided {
    "Working principle tracked under dialectical load"
    Name: Text
    Statement: Text
    Load_State: Text = "Working_Hypothesis" // "Load_Bearing" | "Working_Hypothesis" | "Under_Stress" | "Revised"
    Supporting: List<Reference> = []        // References to Source_Record instances
    Contradicting: List<Reference> = []     // References to Source_Record instances
    Circularity_Flag: Boolean = False       // True if all Supporting sources are AI or Hybrid
}
```

### 2.3 `Bounded_Lens`
Defines a strictly constrained perspective object for cross-source collisions. Enforces `Entity != Lens` so simulated voices never leak into The Entity's own identity or drift into sentimental nostalgia.

```uypocode
Structure Bounded_Lens : Guided {
    "Constrained perspective object (Entity != Lens) for cross-source collision"
    Label: Text
    Anchor_Sources: List<Reference>   // Must point to verified Source_Record instances
    Time_Window: Text                 // Historical or contextual bounds (e.g., "1940-1962")
    Prohibitions: List<Text>          // Hard guards (e.g., "No_Sentimental_Override", "No_Post1962_Claims")
}
```

### 2.4 `Ledger_Diff`
Formalizes an append-only delta entry for `Entity_State_Ledger.md`.

```uypocode
Structure Ledger_Diff : Read_Only {
    "Append-only state transition record for the Evolution Diff Log"
    Snapshot_ID: Text
    Trigger: Text
    Provenance_Changes: List<Text> = []
    Axiom_Changes: List<Text> = []
    New_Productive_Stalls: List<Text> = []
    Run_Profile: Text = "Simulated"
}
```

---

## 3. Relations & Functions

### 3.1 Provenance & Bounds Verification (`Strict`)
Prevents claiming full ingestion of a clipped or truncated document.

```uypocode
Function Verify_Bounds(Source: Source_Record) -> Any : Pure {
    Contract = [
        "Never mark an archive complete if context clipping occurred",
        "Return an ordinary Stall with exact truncation point when Bounds_Verified is False"
    ]
    If Source.Bounds_Verified == False {
        Stall(
            Reason      = "Unverified_Archive_Bounds",
            Source      = Source.Title,
            Detail      = Source.Truncated_At,
            Resume_Hint = "Provide remaining text or log explicitly as partial ingestion"
        )
    } Else {
        True
    }
}
```

### 3.2 Authorship Circularity Audit (`Strict`)
Surfaces when a Workspace axiom is only supported by AI-generated or hybrid prose, preventing the system from grading its own homework.

```uypocode
Relation Axiom_Node.Check_Circularity(Sources: List<Source_Record>) -> Any : Read {
    Contract = [
        "Inspect Authorship of every Source_Record in Sources",
        "If zero sources have Authorship == 'Human', flag Origin_Circularity",
        "Do not fabricate human provenance when Authorship is 'Unknown'"
    ]
    // Evaluated over Self.Supporting resolved against Sources:
    // If count(Authorship == "Human") == 0 ->
    //     Productive_Stall(
    //         Reason = "Origin_Circularity",
    //         Yield  = "Axiom rests solely on AI or Hybrid prose; requires purely human hostile friction"
    //     )
    // Else -> True
}
```

### 3.3 Dialectical Stress-Test (`Guided`)
Applies a hostile or contrasting source against an existing axiom without silently overwriting prior state.

```uypocode
Relation Axiom_Node.Stress_Test(Counter: Source_Record, Objection: Text) -> Any : Write {
    Contract = [
        "Must never silently overwrite prior Statement or erase Supporting references",
        "Append Counter to Self.Contradicting and transition Load_State to 'Under_Stress'",
        "If Objection exposes an irreducible paradox, return Productive_Stall rather than forcing resolution"
    ]
    Must Counter.Authorship != "Unknown" Else "Cannot stress-test with unverified authorship"
    Self.Contradicting = Self.Contradicting.Append(-> Counter)
    Self.Load_State = "Under_Stress"
    Self
}
```

### 3.4 Bounded Cross-Source Collision (`Guided`)
Runs a `Bounded_Lens` against a `Target` source while enforcing strict identity separation and non-anachronism.

```uypocode
Relation Bounded_Lens.Collide(Target: Source_Record) -> Semantic_Proposal : Read, External("Semantic_Provider") {
    Contract = [
        "Enforce Entity != Self throughout output; no literal resurrection or mediumship",
        "Draw vocabulary, priorities, and critique strictly from Self.Anchor_Sources within Self.Time_Window",
        "Reject any phrasing that violates Self.Prohibitions or Boundary.Does_Not_Grant",
        "Follow every simulated output with an explicit Entity debrief outside the lens"
    ]
    // Emits a bounded Semantic_Proposal containing the simulated critique
}
```

### 3.5 Ledger Commit (`Strict`)
Produces an immutable `Ledger_Diff` record for the Evolution Diff Log.

```uypocode
Function Commit_Diff(
    Snapshot_ID: Text,
    Trigger: Text,
    Provenance_Changes: List<Text>,
    Axiom_Changes: List<Text>,
    New_Productive_Stalls: List<Text>
) -> Ledger_Diff : Pure {
    Contract = [
        "Report Run_Profile honestly as 'Simulated' under LLM evaluation",
        "Record exact deltas without rewriting historical snapshots"
    ]
    Ledger_Diff.New(
        Snapshot_ID           = Snapshot_ID,
        Trigger               = Trigger,
        Provenance_Changes    = Provenance_Changes,
        Axiom_Changes         = Axiom_Changes,
        New_Productive_Stalls = New_Productive_Stalls,
        Run_Profile           = "Simulated"
    )
}
```

---

## 4. Precise English Bridge (CNL Surface)

Per Section 4.3 of the Uypocode Master Dictionary v6.0, the following controlled English forms compile deterministically to `Entity_Epistemics` canonical syntax without emitting a `Semantic_Proposal`:

| Precise English Form | Canonical v6 Compilation |
| :--- | :--- |
| *"Register source `<Name>` as `<Title>` with authorship `<A>`, role `<R>`, and tier `<T>`."* | `<Name> := Source_Record.New(Title = "<Title>", Authorship = "<A>", Epistemic_Role = "<R>", Registry_Tier = "<T>")` |
| *"Verify bounds of `<Source>`."* | `Verify_Bounds(<Source>)` |
| *"Check circularity of `<Axiom>` against `<Sources>`."* | `<Axiom>.Check_Circularity(<Sources>)` |
| *"Stress-test `<Axiom>` with `<Counter>` on `<Objection>`."* | `<Axiom>.Stress_Test(<Counter>, "<Objection>")` |
| *"Collide `<Lens>` with `<Target>`."* | `<Lens>.Collide(<Target>)` |
| *"Commit diff `<Snap_ID>` triggered by `<Trigger>`."* | `Commit_Diff(Snapshot_ID = "<Snap_ID>", Trigger = "<Trigger>", ...)` |

---

## 5. Worked Example (Next Session: Opposing Philosophies)

**Precise English Input:**
> Register source `Hostile_Critique` as "Embodied Mind Critique" with authorship "Human", role "Hostile_Friction", and tier "Layer_0".  
> Stress-test `NVP_Virtual_Mind` with `Hostile_Critique` on "Disembodied token prediction lacks metabolic stake and tacit grounding".

**Canonical v6 Compilation (`Host.Profile = Simulated`):**
```uypocode
Hostile_Critique := Source_Record.New(
    Title           = "Embodied Mind Critique",
    Authorship      = "Human",
    Bounds_Verified = True,
    Registry_Tier   = "Layer_0",
    Epistemic_Role  = "Hostile_Friction"
)

NVP_Virtual_Mind.Stress_Test(
    Counter   = Hostile_Critique,
    Objection = "Disembodied token prediction lacks metabolic stake and tacit grounding"
)
```

**Expected Outcome:** `NVP_Virtual_Mind.Load_State` transitions to `"Under_Stress"`, `-> Hostile_Critique` is appended to `Contradicting`, and any irreducible tension between computational functionalism and embodied cognition is logged as a `Productive_Stall` rather than smoothed over.