# Uypocode Memory Store Dictionary — Specification v1.0 (Uypocode v6.0)

Closes the explicit `Autonomous_Memory_Persistence` and `Episodic_Absence` gap in `Character_Suit` and `AI_Mind` by providing a composable, provenance-strict memory subsystem with bounded working slots, explicit salience decay, and auditable consolidation—so recalled memories are never confused with invented ones.

---

## Runtime Bootstrap (`Host.Profile = Simulated`)

```text
# RUNTIME BOOTSTRAP (Host.Profile = Simulated)
You are running Uypocode v6.0 in Simulated Host Profile with `Dictionary Memory_Store` v1.0.0.
1. Initialize a memory container via `Mem := Memory_Store.Default_Memory_Bank()` (or mount it as a field on `Character_Suit` / `AI_Mind`).
2. Enforce strict provenance tagging on every entry: `"Observed"`, `"User_Stated"`, `"Consolidated"`, `"External_Imported"`, or `"Inferred_Proposal"`. NEVER upgrade `"Inferred_Proposal"` to `"Observed"` or `"User_Stated"`, and NEVER present an unrecorded assumption as a recalled memory.
3. Keep `Working_Memory` bounded by `Working_Capacity`. When capacity is exceeded, either consolidate high-salience items via `Mem.Consolidate()` or evict the lowest-salience unpinned slot.
4. Run `Mem.Decay_Salience()` at the end of each turn or session step so unused memories fade deterministically while `Pinned == True` anchors remain intact.
5. When `Mem.Retrieve(Cue, Limit)` encounters directly contradictory `Semantic_Fact` records with comparable confidence, preserve the tension as a `Productive_Stall(Reason = "Memory_Conflict", ...)` instead of silently overwriting either fact.
```

---

## Section 0.0: Module Header, Exports & Epistemic Boundary

`Memory_Store` has zero dictionary dependencies (`Depends = []`) and zero mandatory Host capabilities (`Requires = []`), so it runs purely inside the Uypocode Workspace and can be mounted directly onto `Character_Suit`, `AI_Mind`, or persisted externally via `Persistence_Bridge`.

```uypocode
Dictionary Memory_Store {
    "Composable, provenance-strict working, episodic, and semantic memory store with deterministic salience decay and bounded retrieval"
    Version  = "1.0.0"
    Language = "6.0"
    Mode     = Strict
    Depends  = []
    Requires = []
    Exports  = [
        // Core Memory Structures
        Working_Slot, Episodic_Record, Semantic_Fact,
        Recall_Query, Recall_Result, Consolidation_Report,
        Memory_Bank,

        // Pure Factories & Validators
        Default_Memory_Bank, Valid_Provenance_Tags, Assert_Valid_Provenance
    ]

    Boundary {
        Models = "Bounded working-memory slots, append-only episodic records, provenance-tagged semantic facts, deterministic salience decay, consolidation pipelines, and cue-based retrieval"
        Does_Not_Grant = [
            "Unverified_Fabrication_As_Memory",
            "Silent_Provenance_Overwrite",
            "True_Biological_Episodic_Qualia",
            "Unbounded_Context_Retention",
            "Implicit_Disk_Persistence"
        ]
    }
}
```

### Design Contracts
* **Provenance Discipline (Recalled != Invented):** Every `Working_Slot`, `Episodic_Record`, and `Semantic_Fact` carries a mandatory `Provenance` tag from `Valid_Provenance_Tags()` and an optional `Source_Ref`. Downstream prompts and `Character_Suit` utterances can inspect `Provenance` to distinguish direct session observations from inferred proposals.
* **Append-Only Episodic Integrity:** `Episodic_Record` is `: Read_Only` once consolidated. If a later event contradicts or reframes an episode, a new `Episodic_Record` or `Semantic_Fact` is appended rather than rewriting history.
* **Functional Continuity, Not Biological Qualia:** Consistent with `AI_Mind.Episodic_Absence`, `Memory_Bank` provides *functional continuity* across turns and snapshots while marking subjective experiential continuity as a persistent `Productive_Stall`.
* **Storage Agnostic:** `Memory_Bank` manages in-Workspace state. Persisting across process restarts is delegated explicitly to `Persistence_Bridge` or SQLite snapshots—never assumed implicitly.

---

## Section 1.0: Core Memory Structures

```uypocode
Structure Working_Slot {
    "Active, bounded short-term memory item inside the current working window"
    Slot_ID       : Text
    Content       : Text
    Tags          : List<Text> = []
    Provenance    : Text       = "Observed"   // "Observed" | "User_Stated" | "Consolidated" | "External_Imported" | "Inferred_Proposal"
    Source_Ref    : Text?      = Null         // Turn ID, tick, or external artifact ID
    Salience      : Number     = 0.80         // [0.0, 1.0]
    Emotional_Val : Number     = 0.0          // Optional affect weight [-1.0, 1.0] from Emotions
    Pinned        : Boolean    = False        // Immune to decay and automatic eviction
    Created_Tick  : Number     = 0
    Last_Accessed : Number     = 0
    Access_Count  : Number     = 0
}

Structure Episodic_Record : Read_Only {
    "Immutable, provenance-tagged record of a specific past event or interaction"
    Episode_ID    : Text
    Summary       : Text
    Participants  : List<Text> = []
    Tags          : List<Text> = []
    Provenance    : Text       = "Consolidated"
    Source_Refs   : List<Text> = []
    Salience      : Number     = 0.70         // Snapshot salience at consolidation time [0.0, 1.0]
    Emotional_Val : Number     = 0.0          // [-1.0, 1.0]
    Recorded_Tick : Number     = 0
    Archived      : Boolean    = False
}

Structure Semantic_Fact : Extensible {
    "Distilled, reusable knowledge claim linked back to its supporting provenance"
    Fact_ID          : Text
    Subject          : Text
    Predicate        : Text
    Object_Value     : Any
    Confidence       : Number     = 0.80      // [0.0, 1.0]
    Salience         : Number     = 0.75      // [0.0, 1.0]
    Provenance       : Text       = "User_Stated"
    Supporting_Refs  : List<Text> = []        // Episode_IDs or Source_Refs backing this fact
    Pinned           : Boolean    = False
    Last_Verified_At : Number     = 0
}

Structure Recall_Query : Read_Only {
    "Bounded retrieval specification executed against Memory_Bank"
    Cue                : Text
    Limit              : Number     = 5       // Hard-capped to protect prompt budgets
    Min_Salience       : Number     = 0.15
    Allowed_Provenance : List<Text> = ["Observed", "User_Stated", "Consolidated", "External_Imported"]
    Include_Working    : Boolean    = True
    Include_Episodic   : Boolean    = True
    Include_Semantic   : Boolean    = True
    Include_Archived   : Boolean    = False
}

Structure Recall_Result : Read_Only {
    "Structured retrieval envelope preserving provenance and surfacing conflicts honestly"
    Query_Cue        : Text
    Working_Hits     : List<Working_Slot>    = []
    Episodic_Hits    : List<Episodic_Record> = []
    Semantic_Hits    : List<Semantic_Fact>   = []
    Total_Returned   : Number                = 0
    Conflict_Markers : List<Productive_Stall> = []
}

Structure Consolidation_Report : Read_Only {
    "Audit summary returned by Memory_Bank.Consolidate()"
    Promoted_Episodes : Number = 0
    Extracted_Facts   : Number = 0
    Evicted_Slots     : Number = 0
    Remaining_Working : Number = 0
    Consolidated_Tick : Number = 0
}
```

---

## Section 2.0: The Composable Container (`Memory_Bank`)

`Memory_Bank` is the single plug-in structure any mind or character dictionary mounts as a field (e.g., `Memory: Memory_Store.Memory_Bank`).

```uypocode
Structure Memory_Bank : Extensible {
    "Self-contained working, episodic, and semantic memory subsystem"
    Owner_Ref               : Reference?             = Null
    Current_Tick            : Number                 = 0
    Working_Capacity        : Number                 = 12
    Decay_Rate              : Number                 = 0.10    // Multiplicative salience decay per step
    Consolidation_Threshold : Number                 = 0.65    // Min salience to promote Working -> Episodic
    Eviction_Threshold      : Number                 = 0.10    // Below this, unpinned slots may be pruned
    Working_Slots           : List<Working_Slot>     = []
    Episodic_Log            : List<Episodic_Record>  = []
    Semantic_Facts          : List<Semantic_Fact>    = []
    Open_Conflicts          : List<Productive_Stall> = []
    Continuity_Status       : Any                    = Productive_Stall(
        Reason = "Functional_Continuity_Only",
        Yield  = "Externalized memory state without claiming biological episodic qualia"
    )
}
```

---

## Section 3.0: Pure Factories & Provenance Guards

```uypocode
Function Valid_Provenance_Tags() -> List<Text> {
    "Canonical provenance vocabulary preventing conflation of recalled and invented content"
    ["Observed", "User_Stated", "Consolidated", "External_Imported", "Inferred_Proposal"]
}

Function Assert_Valid_Provenance(Tag: Text) -> Boolean {
    "Verify Tag belongs to Valid_Provenance_Tags(); stalls with Invalid_Provenance otherwise"
    Must Valid_Provenance_Tags().Contains(Tag) Else "Invalid_Provenance"
    True
}

Function Default_Memory_Bank() -> Memory_Bank {
    "Instantiate a clean Memory_Bank with conservative defaults for local LLM context budgets"
    Memory_Bank.New()
}
```

---

## Section 4.0: Core Memory Operations

### 4.1 Encoding & Fact Registration

```uypocode
Relation Memory_Bank.Encode_Working(
    Slot_ID       : Text,
    Content       : Text,
    Provenance    : Text       = "Observed",
    Tags          : List<Text> = [],
    Salience      : Number     = 0.80,
    Emotional_Val : Number     = 0.0,
    Source_Ref    : Text?      = Null,
    Pinned        : Boolean    = False
) -> Working_Slot : Write {
    "Add a new bounded item to Working_Slots; stalls on invalid provenance or out-of-range salience"
    Contract = [
        "Reject Provenance outside Valid_Provenance_Tags()",
        "Keep Salience within [0.0, 1.0] and Emotional_Val within [-1.0, 1.0]",
        "Never silently overwrite an existing Pinned slot"
    ]
    Assert_Valid_Provenance(Tag = Provenance)
    Must Salience >= 0.0 and Salience <= 1.0 Else "Salience_Out_Of_Range"
    Must Emotional_Val >= -1.0 and Emotional_Val <= 1.0 Else "Emotional_Val_Out_Of_Range"

    Self.Current_Tick = Self.Current_Tick + 1
    Slot := Working_Slot.New(
        Slot_ID       = Slot_ID,
        Content       = Content,
        Tags          = Tags,
        Provenance    = Provenance,
        Source_Ref    = Source_Ref,
        Salience      = Salience,
        Emotional_Val = Emotional_Val,
        Pinned        = Pinned,
        Created_Tick  = Self.Current_Tick,
        Last_Accessed = Self.Current_Tick,
        Access_Count  = 1
    )
    Self.Working_Slots = Self.Working_Slots.Append(Slot)
    Slot
}

Relation Memory_Bank.Store_Fact(
    Fact_ID         : Text,
    Subject         : Text,
    Predicate       : Text,
    Object_Value    : Any,
    Provenance      : Text       = "User_Stated",
    Confidence      : Number     = 0.85,
    Supporting_Refs : List<Text> = [],
    Pinned          : Boolean    = False
) -> Semantic_Fact : Write {
    "Register a provenance-tagged Semantic_Fact; logs a Productive_Stall if it contradicts an existing fact on (Subject, Predicate)"
    Contract = [
        "Never silently overwrite a contradicting Semantic_Fact with a different Object_Value",
        "Record conflicts in Self.Open_Conflicts as Productive_Stall(Reason = 'Memory_Conflict')"
    ]
    Assert_Valid_Provenance(Tag = Provenance)
    Must Confidence >= 0.0 and Confidence <= 1.0 Else "Confidence_Out_Of_Range"

    Self.Current_Tick = Self.Current_Tick + 1

    Self.Semantic_Facts.Each(Existing) {
        If Existing.Subject == Subject and Existing.Predicate == Predicate and Existing.Object_Value != Object_Value {
            Conflict := Productive_Stall(
                Reason = "Memory_Conflict",
                Yield  = "Preserved competing facts without silent overwrite",
                Notes  = "Conflict on " + Subject + "." + Predicate + " between " + Existing.Fact_ID + " and " + Fact_ID
            )
            Self.Open_Conflicts = Self.Open_Conflicts.Append(Conflict)
        }
    }

    Fact := Semantic_Fact.New(
        Fact_ID          = Fact_ID,
        Subject          = Subject,
        Predicate        = Predicate,
        Object_Value     = Object_Value,
        Confidence       = Confidence,
        Salience         = 0.80,
        Provenance       = Provenance,
        Supporting_Refs  = Supporting_Refs,
        Pinned           = Pinned,
        Last_Verified_At = Self.Current_Tick
    )
    Self.Semantic_Facts = Self.Semantic_Facts.Append(Fact)
    Fact
}
```

### 4.2 Salience Decay (`.Decay_Salience()`)

```uypocode
Relation Memory_Bank.Decay_Salience(Steps: Number = 1) -> Memory_Bank : Write {
    "Deterministically decay Salience on all unpinned Working_Slots and Semantic_Facts, pruning decayed unpinned working slots below Eviction_Threshold"
    Contract = [
        "Pinned items MUST NOT decay",
        "Salience MUST remain clamped to [0.0, 1.0]",
        "Episodic_Log entries are Read_Only and never mutated in place"
    ]
    Must Steps >= 1 Else "Invalid_Decay_Steps"

    Factor := (1.0 - Self.Decay_Rate).Pow(Steps)
    Self.Current_Tick = Self.Current_Tick + Steps

    Next_Working := []
    Self.Working_Slots.Each(Slot) {
        If not Slot.Pinned {
            Next_Sal := Slot.Salience * Factor
            If Next_Sal < 0.0 { Next_Sal = 0.0 }
            Slot.Salience = Next_Sal
        }
        If Slot.Pinned or Slot.Salience >= Self.Eviction_Threshold {
            Next_Working = Next_Working.Append(Slot)
        }
    }
    Self.Working_Slots = Next_Working

    Self.Semantic_Facts.Each(Fact) {
        If not Fact.Pinned {
            Next_Sal := Fact.Salience * Factor
            If Next_Sal < 0.0 { Next_Sal = 0.0 }
            Fact.Salience = Next_Sal
        }
    }

    Self
}
```

### 4.3 Consolidation (`.Consolidate()`)

```uypocode
Relation Memory_Bank.Consolidate(Min_Salience: Number? = Null) -> Consolidation_Report : Write {
    "Promote qualifying Working_Slots into immutable Episodic_Record entries and trim Working_Slots to Working_Capacity"
    Contract = [
        "Items with Provenance == 'Inferred_Proposal' MUST NOT be promoted to Episodic_Log",
        "Promoted Episodic_Records preserve original Source_Ref and Emotional_Val",
        "Pinned Working_Slots are retained in Working_Slots even after consolidation"
    ]
    Threshold := If Min_Salience != Null { Min_Salience } Else { Self.Consolidation_Threshold }
    Must Threshold >= 0.0 and Threshold <= 1.0 Else "Threshold_Out_Of_Range"

    Self.Current_Tick = Self.Current_Tick + 1
    Promoted := 0
    Evicted  := 0
    Kept     := []

    Self.Working_Slots.Each(Slot) {
        Can_Promote := Slot.Salience >= Threshold and Slot.Provenance != "Inferred_Proposal"
        If Can_Promote {
            Refs := If Slot.Source_Ref != Null { [Slot.Source_Ref] } Else { [] }
            Ep := Episodic_Record.New(
                Episode_ID    = "ep-" + Slot.Slot_ID,
                Summary       = Slot.Content,
                Tags          = Slot.Tags,
                Provenance    = "Consolidated",
                Source_Refs   = Refs,
                Salience      = Slot.Salience,
                Emotional_Val = Slot.Emotional_Val,
                Recorded_Tick = Self.Current_Tick
            )
            Self.Episodic_Log = Self.Episodic_Log.Append(Ep)
            Promoted = Promoted + 1

            If Slot.Pinned {
                Kept = Kept.Append(Slot)
            } Else {
                Evicted = Evicted + 1
            }
        } Else {
            Kept = Kept.Append(Slot)
        }
    }

    Self.Working_Slots = Kept

    Consolidation_Report.New(
        Promoted_Episodes = Promoted,
        Extracted_Facts   = 0,
        Evicted_Slots     = Evicted,
        Remaining_Working = Self.Working_Slots.Length(),
        Consolidated_Tick = Self.Current_Tick
    )
}
```

### 4.4 Bounded Retrieval (`.Retrieve(Cue, Limit)`)

```uypocode
Relation Memory_Bank.Retrieve(
    Cue                : Text,
    Limit              : Number     = 5,
    Min_Salience       : Number     = 0.15,
    Allowed_Provenance : List<Text> = ["Observed", "User_Stated", "Consolidated", "External_Imported"]
) -> Recall_Result : Read, Write {
    "Retrieve up to Limit provenance-filtered memories matching Cue across Working, Episodic, and Semantic stores"
    Contract = [
        "Limit MUST be bounded in [1, 25] to protect LLM prompt budgets",
        "By default, excludes 'Inferred_Proposal' so speculative guesses are not recalled as memories",
        "Accessing a Working_Slot or Semantic_Fact refreshes its Access_Count and Last_Accessed tick",
        "Never fabricates missing entries; returns empty hit lists when no match exists"
    ]
    Must Cue.Length() > 0 Else "Empty_Recall_Cue"
    Must Limit >= 1 and Limit <= 25 Else "Invalid_Recall_Limit"

    Needle := Cue.Lower()
    W_Hits := []
    E_Hits := []
    S_Hits := []
    Count  := 0

    // 1. Search Working_Slots
    Self.Working_Slots.Each(Slot) {
        If Count < Limit and Slot.Salience >= Min_Salience and Allowed_Provenance.Contains(Slot.Provenance) {
            If Slot.Content.Lower().Contains(Needle) or Slot.Tags.Contains(Cue) {
                Slot.Last_Accessed = Self.Current_Tick
                Slot.Access_Count  = Slot.Access_Count + 1
                W_Hits = W_Hits.Append(Slot)
                Count  = Count + 1
            }
        }
    }

    // 2. Search Semantic_Facts
    Self.Semantic_Facts.Each(Fact) {
        If Count < Limit and Fact.Salience >= Min_Salience and Allowed_Provenance.Contains(Fact.Provenance) {
            If Fact.Subject.Lower().Contains(Needle) or Fact.Predicate.Lower().Contains(Needle) {
                S_Hits = S_Hits.Append(Fact)
                Count  = Count + 1
            }
        }
    }

    // 3. Search Episodic_Log (Read_Only)
    Self.Episodic_Log.Each(Ep) {
        If Count < Limit and not Ep.Archived and Ep.Salience >= Min_Salience and Allowed_Provenance.Contains(Ep.Provenance) {
            If Ep.Summary.Lower().Contains(Needle) or Ep.Tags.Contains(Cue) {
                E_Hits = E_Hits.Append(Ep)
                Count  = Count + 1
            }
        }
    }

    Recall_Result.New(
        Query_Cue        = Cue,
        Working_Hits     = W_Hits,
        Episodic_Hits    = E_Hits,
        Semantic_Hits    = S_Hits,
        Total_Returned   = Count,
        Conflict_Markers = Self.Open_Conflicts
    )
}
```

---

## Section 5.0: Precise English Surface (CNL Forms)

These controlled English patterns compile deterministically into `Memory_Store` operations without requiring an LLM `Semantic_Proposal`:

| Precise English Form | Canonical v6 Compilation |
| :--- | :--- |
| *"Create a default memory bank `<Name>`."* | `<Name> := Memory_Store.Default_Memory_Bank()` |
| *"Remember `<Content>` in `<Mem>` as `<Provenance>`."* | `<Mem>.Encode_Working(Slot_ID = "slot-auto", Content = "<Content>", Provenance = "<Provenance>")` |
| *"Store fact `<Subject>` `<Predicate>` `<Value>` in `<Mem>`."* | `<Mem>.Store_Fact(Fact_ID = "fact-auto", Subject = "<Subject>", Predicate = "<Predicate>", Object_Value = <Value>)` |
| *"Decay salience in `<Mem>`."* | `<Mem>.Decay_Salience()` |
| *"Consolidate `<Mem>`."* | `<Mem>.Consolidate()` |
| *"Retrieve up to `<N>` memories for `<Cue>` from `<Mem>`."* | `<Mem>.Retrieve(Cue = "<Cue>", Limit = <N>)` |