# Uypocode Processor Kernel — Bootstrap Specification v0.1 (Uypocode v6.0)

## 1. Architecture & Python/Uypocode Split

This kernel bootstraps a continuous, queue-driven Uypocode processor where **internal thought emerges from Uypocode state transitions** rather than from raw LLM chat turns.

* **Python Host Seed (Fast & Hardcoded):** Owns Lark parsing (`uypo_parser.py`), SQLite WAL persistence (`workspace_db.py`), the FIFO `instruction_queue`, token/step budget counters, and HTTP calls to the single local Ollama model (`ornith-1.5:9b`).
* **Uypocode Kernel (`Dictionary Processor_Kernel`):** Owns the cognitive loop—the **Focus Pointer**, **Confidence Gate**, **FIFO Chunk Re-queuing**, **Silent Action Outputs**, and **Passive `Productive_Stall` Sweeping**.

```text
  Human Input / Internal Feedback Chunk
                  │
                  ▼
        [ Lark Parser (Python) ]
                  │
                  ▼
     [ FIFO Instruction Queue (SQLite) ] ◄────────────────────────┐
                  │                                               │
            Pop oldest item                                       │
                  │                                               │
                  ▼                                               │
     [ Focus Pointer + Context Slicer ]                           │
                  │                                               │
        ┌─────────┴──────────┐                                    │
   Strict / Fast       Confidence < Threshold                     │
   (Python Eval)       (ornith-1.5:9b Semantic Pass)              │
        │                    │                                    │
        │              Re-parse via Lark                          │
        │                    │                                    │
        │        ┌───────────┴───────────┐                        │
        │   Conf >= Threshold      Conf < Threshold               │
        │        │                 (Unresolved Friction)          │
        ▼        ▼                       │                        │
   [ Silent Action / Commit ]     [ Hold as Productive_Stall ]    │
   (No chat reply required)       [ + Re-queue Chunk if Passes < Max ]
                                         │                        │
                                  (Passive Idle Sweep) ───────────┘
```

---

## 2. Runtime Bootstrap Contract (`Host.Profile = Deterministic`)

```text
# RUNTIME BOOTSTRAP (Processor_Kernel v0.1.0)
1. Single Model Policy: Route all Semantic_Provider calls to local Ollama `ornith-1.5:9b`.
   Keep prompt slices compact via Focus_Pointer addressing + `project_for_llm()`.
2. Confidence Gate: `Confidence_Threshold` defaults to `0.50` (normalized [0.0, 1.0]).
   If an output chunk's `Confidence` is below `Confidence_Threshold`, feed the chunk back
   into the FIFO queue as `Internal_Feedback` up to `Max_Feedback_Passes`, or park it as
   a persistent `Productive_Stall` holding the unresolved friction.
3. Action-As-Output: Any valid state mutation, binding, or object creation counts as a
   completed output. Do NOT force a conversational text reply on silent commits.
4. Passive Reflection: When the FIFO queue is idle, the sweeper may revisit one open
   `Productive_Stall` near the current `Focus_Pointer`, re-queueing a refined chunk only
   if new workspace state reduces its friction.
```

---

## 3. Canonical Uypocode v6.0 Kernel Dictionary

Save or extract the `uypocode` blocks below as `dictionaries/processor_kernel.uypo` to register the kernel directly into `workspace.db`.

### 3.0 Module Header & Epistemic Boundary

```uypocode
Dictionary Processor_Kernel {
    "Self-bootstrapping cognitive loop for a FIFO, confidence-gated Uypocode v6 processor backed by SQLite and a single local Ollama model"
    Version  = "0.1.0"
    Language = "6.0"
    Mode     = Guided
    Depends  = []
    Requires = ["Emit", "External_Tool", "Semantic_Provider"]
    Exports  = [
        Focus_Pointer,
        Work_Chunk,
        Confidence_Gate,
        Processor_Config,
        Processor_State,
        Action_Receipt,
        Evaluate_Chunk,
        Sweep_Productive_Stall
    ]

    Boundary {
        Models = "FIFO thought-chunk circulation, normalized confidence gating, memory-addressed focus pointers, silent workspace actions, and passive background resolution of Productive_Stall friction"
        Does_Not_Grant = [
            "Unbounded_Feedback_Loops",
            "Silent_History_Rewrite",
            "Fabricated_Empirical_Fact",
            "Mandatory_Chat_Chatter"
        ]
    }
}
```

### 3.1 Core Kernel Structures

```uypocode
Structure Focus_Pointer {
    "Memory address and semantic anchor bounding what the processor and LLM currently attend to"
    Address     : Text               // SQLite Instance_ID, Table:Row, or Symbolic Path (e.g. "inst-0702459a")
    Label       : Text               // Short human-readable handle (e.g. "Root_Room")
    Description : Text = ""          // Brief cue explaining why this address is in focus
    Depth       : Number = 1         // Neighbor hops to include in the LLM context slice
    Pinned      : Boolean = False    // If True, passive sweeps will not move focus away
}

Structure Confidence_Gate {
    "Normalized confidence threshold controlling when a chunk commits vs. loops back into the FIFO queue"
    Threshold          : Number = 0.50   // Normalized [0.0, 1.0]; tune live as needed
    Max_Feedback_Passes: Number = 4      // Hard ceiling to prevent infinite queue recirculation
    Decay_On_Friction  : Number = 0.05   // Confidence penalty when Lark loopback or schema check stalls
}

Structure Work_Chunk : Extensible {
    "Single unit of thought or instruction moving through the FIFO queue"
    Chunk_ID      : Text
    Source_Kind   : Text = "User_Input"  // "User_Input" | "Internal_Feedback" | "Passive_Sweep"
    Raw_Content   : Text
    Canonical_Code: Text? = Null
    Confidence    : Number = 0.0         // Normalized [0.0, 1.0]
    Pass_Count    : Number = 0           // How many times this chunk has looped through the FIFO queue
    Target_Focus  : Focus_Pointer? = Null
    Silent_Commit : Boolean = True       // True: commit action without emitting conversational prose
    Friction_Note : Text = ""            // Active tension or missing info keeping Confidence below Threshold
}

Structure Action_Receipt : Read_Only {
    "Record of any completed processor action (assignment, instantiation, mutation, or emit)"
    Chunk_ID     : Text
    Action_Kind  : Text                  // "Bind" | "Instantiate" | "Mutate" | "Emit" | "Stall_Parked"
    Target_Addr  : Text = ""
    Confidence   : Number = 1.0
    Silent       : Boolean = True
    Summary      : Text = ""
}

Structure Processor_Config : Read_Only {
    "Single-model local host configuration pinned at startup"
    Model_Name       : Text = "ornith-1.5:9b"
    Max_Prompt_Chars : Number = 2400
    Idle_Sweep_Ticks : Number = 3        // Queue ticks of inactivity before revisiting a Productive_Stall
}

Structure Processor_State : Extensible {
    "Live runtime state of the Uypocode processor stored in SQLite Workspace"
    Config          : Processor_Config
    Gate            : Confidence_Gate
    Focus           : Focus_Pointer? = Null
    Active_Buffer   : List<Work_Chunk> = []
    Open_Stalls     : List<Any> = []
    Last_Action     : Action_Receipt? = Null
    Total_Ticks     : Number = 0
}
```

### 3.2 Kernel Relations & Cognitive Loop Rules

```uypocode
Relation Processor_State.Shift_Focus(Addr: Text, Label: Text, Desc: Text = "") -> Focus_Pointer : Write {
    "Move the active Focus_Pointer to a new workspace memory address unless currently pinned"
    Contract = [
        "Address and Label must be non-empty",
        "Does not overwrite a Pinned focus pointer without explicit unpinning"
    ]

    Must Addr.Trim() != ""  Else "Focus address cannot be empty"
    Must Label.Trim() != "" Else "Focus label cannot be empty"

    If Self.Focus != Null and Self.Focus.Pinned {
        Return Productive_Stall(
            Reason = "Focus_Pinned",
            Yield  = "Current focus is pinned; holding requested shift to " + Label,
            Notes  = Addr
        )
    }

    Next_Focus := Focus_Pointer.New(
        Address     = Addr.Trim(),
        Label       = Label.Trim(),
        Description = Desc
    )
    Self.Focus = Next_Focus
    Next_Focus
}

Relation Processor_State.Set_Threshold(New_Threshold: Number) -> Number : Write {
    "Tune the normalized confidence threshold in [0.0, 1.0] at runtime"
    Must New_Threshold >= 0.0 and New_Threshold <= 1.0 Else "Confidence threshold must lie in [0.0, 1.0]"
    Self.Gate.Threshold = New_Threshold
    New_Threshold
}

Function Evaluate_Chunk(State: Processor_State, Chunk: Work_Chunk) -> Any : Write {
    "Core FIFO decision rule: commit silently if Confidence >= Threshold, loop back if passes remain, else park as Productive_Stall"
    Contract = [
        "Normalized Confidence must lie in [0.0, 1.0]",
        "Never exceed Gate.Max_Feedback_Passes (Boundary: Unbounded_Feedback_Loops)",
        "Silent actions complete without requiring Host.Emit"
    ]

    Must Chunk.Confidence >= 0.0 and Chunk.Confidence <= 1.0 Else "Chunk confidence out of range [0.0, 1.0]"

    // 1. Threshold met -> ready to commit action (silently by default)
    If Chunk.Confidence >= State.Gate.Threshold {
        Receipt := Action_Receipt.New(
            Chunk_ID    = Chunk.Chunk_ID,
            Action_Kind = "Commit_Ready",
            Target_Addr = If State.Focus != Null { State.Focus.Address } Else { "Workspace.Root" },
            Confidence  = Chunk.Confidence,
            Silent      = Chunk.Silent_Commit,
            Summary     = Chunk.Raw_Content
        )
        State.Last_Action = Receipt
        Return Receipt
    }

    // 2. Below threshold, but refinement passes remain -> feed chunk back into FIFO queue
    If Chunk.Pass_Count < State.Gate.Max_Feedback_Passes {
        Chunk.Pass_Count  = Chunk.Pass_Count + 1
        Chunk.Source_Kind = "Internal_Feedback"
        State.Active_Buffer = State.Active_Buffer.Append(Chunk)
        Return Productive_Stall(
            Reason = "Clarification_In_Progress",
            Yield  = "Re-queued chunk for further clarification against Focus_Pointer",
            Notes  = Chunk.Friction_Note
        )
    }

    // 3. Pass ceiling reached -> park as persistent Productive_Stall for passive background sweeping
    Held := Productive_Stall(
        Reason = "Unresolved_Friction",
        Yield  = "Held in Open_Stalls; awaiting new user clarification or passive idle sweep",
        Notes  = Chunk.Raw_Content + " | Friction: " + Chunk.Friction_Note
    )
    State.Open_Stalls = State.Open_Stalls.Append(Held)
    Held
}

Function Sweep_Productive_Stall(State: Processor_State, Stall_Note: Text) -> Work_Chunk : Read, External("Semantic_Provider") {
    "Passive background hook: wraps an open Productive_Stall into a low-priority Work_Chunk for ornith-1.5:9b to revisit"
    Contract = [
        "Must scope context to State.Focus to keep single-model inference fast",
        "Must not force Host.Emit if confidence remains below State.Gate.Threshold"
    ]

    Work_Chunk.New(
        Chunk_ID      = "sweep-" + State.Total_Ticks.To_Text(),
        Source_Kind   = "Passive_Sweep",
        Raw_Content   = Stall_Note,
        Confidence    = 0.25,
        Pass_Count    = 0,
        Target_Focus  = State.Focus,
        Silent_Commit = True,
        Friction_Note = "Passive background revisit"
    )
}
```

---

## 4. Bootstrap Initialization Sequence

Run these canonical statements once to initialize a live `Kernel` instance in `workspace.db`:

```uypocode
Cfg := Processor_Config.New(
    Model_Name       = "ornith-1.5:9b",
    Max_Prompt_Chars = 2400,
    Idle_Sweep_Ticks = 3
)

Gate := Confidence_Gate.New(
    Threshold           = 0.50,
    Max_Feedback_Passes = 4
)

Root_Focus := Focus_Pointer.New(
    Address     = "Workspace.Root",
    Label       = "Session_Root",
    Description = "Default entry focus before pointing at a specific instance"
)

Kernel := Processor_State.New(
    Config = Cfg,
    Gate   = Gate,
    Focus  = Root_Focus
)
```

---

## 5. How Python Wires Into This Kernel

To keep `ornith-1.5:9b` fast on a single-model setup, `processor.py` only needs four small hooks into `Kernel`:

1. **Deterministic Fast-Path (`Confidence = 1.0`):** Valid Canonical v6 or Precise English statements bypass Ollama entirely, execute in SQLite, and record an `Action_Receipt` with `Silent = True` (no chat output unless `Host.Emit` or an explicit query is called).
2. **Confidence-Scored LLM Pass:** When an input is ambiguous or fragmented, `processor.py` slices SQLite around `Kernel.Focus.Address` (`Label` + `Description` + `Depth` neighbors) and asks `ornith-1.5:9b` for two things in one short pass: a candidate Canonical v6 action and a normalized `confidence` float (`0.0`–`1.0`).
3. **FIFO Feedback Loop:** If `confidence < Kernel.Gate.Threshold` (default `0.50`), Python does not reject the input—it appends the accumulated thought chunk back into `instruction_queue` (or holds it as a `Productive_Stall` once `Pass_Count >= Max_Feedback_Passes`) so you can keep typing clarifications until the combined chunk crosses `0.50`.
4. **Idle Passive Sweeper:** When the FIFO queue has no `Pending` user items for `Idle_Sweep_Ticks`, a background tick pops one `Persistent` `Productive_Stall`, runs `Sweep_Productive_Stall` scoped to `Kernel.Focus`, and either quietly promotes it if new context resolved the friction or leaves it parked.