# Uypocode Attention Router Dictionary — Specification v1.0 (Uypocode v6.0)

Serves double duty: models selective attention, focus shifting, and interrupt handling in cognitive agents (`Character_Suit`, `AI_Mind`) while providing a clean, deterministic policy schema for `Uypo-cessor`'s context slicer (`focus_symbols`) to decide which symbols fit inside Ollama's prompt budget.

## Runtime Bootstrap (`Host.Profile = Simulated`)

```text
# RUNTIME BOOTSTRAP (Host.Profile = Simulated)
You are running Uypocode v6.0 in Simulated Host Profile with `Dictionary Attention_Router` v1.0.0.
1. Initialize an attention controller via `Attn := Attention_Router.Default_Attention_Window(Token_Budget = 2000)` (or mount it alongside `Memory_Store.Memory_Bank`).
2. Every symbol entering the active window MUST carry a `Salience_Weight` and an estimated `Token_Cost`. NEVER silently drop a `Pinned == True` symbol during `.Prune()`.
3. Use `.Attend(...)` to register or boost a symbol, `.Shift_Focus(...)` to move the primary `Focus_Pointer` cleanly (preserving `Previous_Target` for backtracking), and `.Prune()` before every LLM call so `Used_Tokens <= Token_Budget`.
4. When an `Interrupt_Signal` arrives with `Urgency` exceeding `Interrupt_Threshold`, either shift focus immediately (if `Preempt_Policy == "Immediate"`) or preserve the competing pull as a `Productive_Stall(Reason = "Attention_Conflict", ...)` when `Focus_Pointer.Locked == True`.
5. Use `.Export_Focus_Symbols()` to hand `Uypo-cessor`'s context slicer an ordered, budget-verified `List<Text>` of `focus_symbols` for Ollama.
```

## Section 0.0: Module Header, Exports & Epistemic Boundary

`Attention_Router` has zero dictionary dependencies (`Depends = []`) and zero mandatory Host capabilities (`Requires = []`), so it runs purely inside the Uypocode Workspace and integrates cleanly with `Uypo-cessor`'s Python context slicer, `Memory_Store`, and `Host_Broker`.

```uypocode
Dictionary Attention_Router {
    "Selective attention and prompt-budget context-slicing policy: focus pointers, salience weights, bounded attention windows, and interrupt signals"
    Version  = "1.0.0"
    Language = "6.0"
    Mode     = Strict
    Depends  = []
    Requires = []
    Exports  = [
        // Core Attention Structures
        Focus_Pointer, Salience_Weight, Interrupt_Signal,
        Prune_Report, Attention_Window,

        // Pure Factories & Validators
        Default_Attention_Window, Valid_Target_Kinds, Assert_Valid_Target_Kind
    ]

    Boundary {
        Models = "Bounded selective attention, primary focus tracking, salience-weighted symbol prioritization, interrupt preemption policies, and deterministic prompt-budget pruning for LLM context slicing"
        Does_Not_Grant = [
            "Phenomenal_Awareness",
            "Unbounded_Context_Injection",
            "Silent_Pin_Eviction",
            "Implicit_Tokenizer_Access",
            "Autonomous_Interrupt_Fabrication"
        ]
    }
}
```

### Design Contracts

* **Dual-Duty Schema:** In a cognitive agent, `Focus_Pointer` represents what the agent is currently attending to; in `Uypo-cessor`, `Attention_Window.Export_Focus_Symbols()` directly drives the `focus_symbols` list passed to the SQLite context slicer.
* **Hard Budget Discipline:** `.Prune()` deterministically evicts lowest-salience unpinned entries until `Used_Tokens <= Token_Budget`. If pinned items alone exceed `Token_Budget`, `.Prune()` stalls cleanly with `Pinned_Budget_Overflow` rather than silently dropping a pinned anchor.
* **Traceable Focus Shifts:** `.Shift_Focus()` records `Previous_Target` and increments `Shift_Count` so neither the user nor the LLM loses track of why context moved.
* **Locked Focus vs. High-Urgency Interrupts:** If `Focus_Pointer.Locked == True` and a high-urgency `Interrupt_Signal` arrives, the router does not silently override the lock—it records a `Productive_Stall(Reason = "Attention_Conflict", ...)` so the tension stays visible.

## Section 1.0: Core Attention Structures

```uypocode
Structure Focus_Pointer {
    "Primary active target of attention (also rendered in the Uypo-cessor prompt as uypo[Target]>)"
    Target_Symbol   : Text?   = Null
    Target_Kind     : Text    = "Instance" // "Instance" | "Binding" | "Productive_Stall" | "Structure" | "Workspace"
    Previous_Target : Text?   = Null
    Locked          : Boolean = False      // Prevents automatic preemption by interrupts
    Focus_Strength  : Number  = 1.0        // [0.0, 1.0]
    Shift_Count     : Number  = 0
    Last_Shifted_At : Number  = 0
}

Structure Salience_Weight {
    "Weighted symbol entry competing for space inside the bounded Attention_Window"
    Symbol_Name     : Text
    Target_Kind     : Text    = "Instance"
    Score           : Number  = 0.50       // Combined salience priority [0.0, 1.0]
    Token_Cost      : Number  = 120        // Estimated prompt tokens required to serialize this symbol
    Pinned          : Boolean = False      // Immune to decay and automatic pruning
    Source_Reason   : Text    = "Direct"   // "Direct" | "Focus_Primary" | "Dependency" | "Interrupt" | "Passive_Sweep"
    Last_Attended   : Number  = 0
}

Structure Interrupt_Signal : Read_Only {
    "Incoming salience spike requesting attention preemption (e.g., user command, Stall, or passive sweep finding)"
    Signal_ID     : Text
    Target_Symbol : Text
    Target_Kind   : Text   = "Instance"
    Urgency       : Number = 0.70          // [0.0, 1.0]
    Token_Cost    : Number = 120
    Reason        : Text   = ""
    Raised_Tick   : Number = 0
}

Structure Prune_Report : Read_Only {
    "Audit summary returned by Attention_Window.Prune()"
    Evicted_Symbols : List<Text> = []
    Kept_Count      : Number     = 0
    Used_Tokens     : Number     = 0
    Token_Budget    : Number     = 0
    Pruned_At_Tick  : Number     = 0
}
```

## Section 2.0: The Composable Container (`Attention_Window`)

```uypocode
Structure Attention_Window : Extensible {
    "Bounded selective-attention window and context-slicing policy controller"
    Pointer             : Focus_Pointer          = Focus_Pointer.New()
    Entries             : List<Salience_Weight>  = []
    Pending_Interrupts  : List<Interrupt_Signal> = []
    Open_Conflicts      : List<Productive_Stall> = []
    Token_Budget        : Number                 = 2000  // Aligns with Uypo-cessor prompt budget
    Used_Tokens         : Number                 = 0
    Decay_Rate          : Number                 = 0.15  // Multiplicative salience decay per tick
    Interrupt_Threshold : Number                 = 0.75  // Min Urgency to trigger preemption
    Preempt_Policy      : Text                   = "Immediate" // "Immediate" | "Queue_Only"
    Current_Tick        : Number                 = 0
}
```

## Section 3.0: Pure Factories & Validators

```uypocode
Function Valid_Target_Kinds() -> List<Text> {
    "Canonical target classifications for Focus_Pointer and Salience_Weight"
    ["Instance", "Binding", "Productive_Stall", "Structure", "Workspace"]
}

Function Assert_Valid_Target_Kind(Kind: Text) -> Boolean {
    "Verify Kind is recognized; stalls with Invalid_Target_Kind otherwise"
    Must Valid_Target_Kinds().Contains(Kind) Else "Invalid_Target_Kind"
    True
}

Function Default_Attention_Window(Token_Budget: Number = 2000) -> Attention_Window {
    "Instantiate a clean Attention_Window sized for local Ollama prompt budgets"
    Must Token_Budget > 0 Else "Invalid_Token_Budget"
    Attention_Window.New(Token_Budget = Token_Budget)
}
```

## Section 4.0: Core Attention Operations

### 4.1 Attending to a Symbol (`.Attend()`)

```uypocode
Relation Attention_Window.Attend(
    Symbol_Name   : Text,
    Score         : Number  = 0.75,
    Token_Cost    : Number  = 120,
    Target_Kind   : Text    = "Instance",
    Pinned        : Boolean = False,
    Source_Reason : Text    = "Direct"
) -> Salience_Weight : Write {
    "Add a symbol to the Attention_Window or boost its existing Salience_Weight"
    Contract = [
        "Score MUST be within [0.0, 1.0] and Token_Cost >= 0",
        "If Symbol_Name is already present, update Score, Token_Cost, Pinned, and Last_Attended without duplicating"
    ]
    Assert_Valid_Target_Kind(Kind = Target_Kind)
    Must Symbol_Name.Length() > 0 Else "Empty_Symbol_Name"
    Must Score >= 0.0 and Score <= 1.0 Else "Salience_Out_Of_Range"
    Must Token_Cost >= 0 Else "Negative_Token_Cost"

    Self.Current_Tick = Self.Current_Tick + 1
    Found   := False
    Updated := Null
    Total   := 0

    Self.Entries.Each(Entry) {
        If Entry.Symbol_Name == Symbol_Name {
            Entry.Score         = Score
            Entry.Token_Cost    = Token_Cost
            Entry.Pinned        = Entry.Pinned or Pinned
            Entry.Source_Reason = Source_Reason
            Entry.Last_Attended = Self.Current_Tick
            Found   = True
            Updated = Entry
        }
        Total = Total + Entry.Token_Cost
    }

    If not Found {
        Updated = Salience_Weight.New(
            Symbol_Name   = Symbol_Name,
            Target_Kind   = Target_Kind,
            Score         = Score,
            Token_Cost    = Token_Cost,
            Pinned        = Pinned,
            Source_Reason = Source_Reason,
            Last_Attended = Self.Current_Tick
        )
        Self.Entries = Self.Entries.Append(Updated)
        Total = Total + Token_Cost
    }

    Self.Used_Tokens = Total
    Updated
}
```

### 4.2 Shifting Primary Focus (`.Shift_Focus()`)

```uypocode
Relation Attention_Window.Shift_Focus(
    Target_Symbol : Text,
    Target_Kind   : Text    = "Instance",
    Token_Cost    : Number  = 120,
    Force         : Boolean = False
) -> Focus_Pointer : Write {
    "Move Focus_Pointer to Target_Symbol, record Previous_Target, and boost its salience in the window"
    Contract = [
        "If Focus_Pointer.Locked == True and Force == False, stalls with Focus_Locked",
        "Primary focused symbol is automatically attended with Score = 1.0"
    ]
    Assert_Valid_Target_Kind(Kind = Target_Kind)
    Must Target_Symbol.Length() > 0 Else "Empty_Symbol_Name"
    If Self.Pointer.Locked and not Force {
        Must False Else "Focus_Locked"
    }

    Self.Current_Tick = Self.Current_Tick + 1
    Self.Pointer.Previous_Target = Self.Pointer.Target_Symbol
    Self.Pointer.Target_Symbol   = Target_Symbol
    Self.Pointer.Target_Kind     = Target_Kind
    Self.Pointer.Focus_Strength  = 1.0
    Self.Pointer.Shift_Count     = Self.Pointer.Shift_Count + 1
    Self.Pointer.Last_Shifted_At = Self.Current_Tick

    Self.Attend(
        Symbol_Name   = Target_Symbol,
        Score         = 1.0,
        Token_Cost    = Token_Cost,
        Target_Kind   = Target_Kind,
        Pinned        = False,
        Source_Reason = "Focus_Primary"
    )
    Self.Pointer
}
```

### 4.3 Handling Interrupts (`.Raise_Interrupt()`)

```uypocode
Relation Attention_Window.Raise_Interrupt(Signal: Interrupt_Signal) -> Attention_Window : Write {
    "Evaluate an incoming Interrupt_Signal against Interrupt_Threshold, Preempt_Policy, and Focus_Pointer.Locked"
    Contract = [
        "Signals below Interrupt_Threshold are attended at their Urgency score without preempting focus",
        "High-urgency signals against a Locked focus record a Productive_Stall(Reason = 'Attention_Conflict')"
    ]
    Must Signal.Urgency >= 0.0 and Signal.Urgency <= 1.0 Else "Urgency_Out_Of_Range"
    Self.Pending_Interrupts = Self.Pending_Interrupts.Append(Signal)

    If Signal.Urgency >= Self.Interrupt_Threshold and Self.Preempt_Policy == "Immediate" {
        If Self.Pointer.Locked {
            Conflict := Productive_Stall(
                Reason = "Attention_Conflict",
                Yield  = "Preserved locked focus while flagging urgent interrupt for explicit resolution",
                Notes  = "Interrupt " + Signal.Signal_ID + " (" + Signal.Target_Symbol + ") contested locked focus " + Self.Pointer.Target_Symbol
            )
            Self.Open_Conflicts = Self.Open_Conflicts.Append(Conflict)
            Self.Attend(
                Symbol_Name   = Signal.Target_Symbol,
                Score         = Signal.Urgency,
                Token_Cost    = Signal.Token_Cost,
                Target_Kind   = Signal.Target_Kind,
                Source_Reason = "Interrupt"
            )
        } Else {
            Self.Shift_Focus(
                Target_Symbol = Signal.Target_Symbol,
                Target_Kind   = Signal.Target_Kind,
                Token_Cost    = Signal.Token_Cost,
                Force         = False
            )
        }
    } Else {
        Self.Attend(
            Symbol_Name   = Signal.Target_Symbol,
            Score         = Signal.Urgency,
            Token_Cost    = Signal.Token_Cost,
            Target_Kind   = Signal.Target_Kind,
            Source_Reason = "Interrupt"
        )
    }
    Self
}
```

### 4.4 Budget-Bounded Pruning & Slicer Export (`.Prune()`, `.Export_Focus_Symbols()`)

```uypocode
Relation Attention_Window.Prune(Apply_Decay: Boolean = True) -> Prune_Report : Write {
    "Decay unpinned salience scores and evict lowest-salience unpinned entries until Used_Tokens <= Token_Budget"
    Contract = [
        "Pinned entries MUST NOT be evicted",
        "Stalls with Pinned_Budget_Overflow if pinned entries alone exceed Token_Budget",
        "Active Focus_Pointer.Target_Symbol is protected unless it is the sole unpinned cause of overflow"
    ]
    Self.Current_Tick = Self.Current_Tick + 1

    If Apply_Decay {
        Factor := 1.0 - Self.Decay_Rate
        Self.Entries.Each(Entry) {
            If not Entry.Pinned and Entry.Symbol_Name != Self.Pointer.Target_Symbol {
                Entry.Score = Entry.Score * Factor
            }
        }
    }

    // Verify pinned floor fits inside Token_Budget
    Pinned_Tokens := 0
    Self.Entries.Each(Entry) {
        If Entry.Pinned { Pinned_Tokens = Pinned_Tokens + Entry.Token_Cost }
    }
    Must Pinned_Tokens <= Self.Token_Budget Else "Pinned_Budget_Overflow"

    Evicted := []
    While Self.Used_Tokens > Self.Token_Budget {
        // Find lowest-salience unpinned entry
        Lowest_Name  := Null
        Lowest_Score := 2.0
        Self.Entries.Each(Entry) {
            If not Entry.Pinned and Entry.Score < Lowest_Score {
                Lowest_Score = Entry.Score
                Lowest_Name  = Entry.Symbol_Name
            }
        }
        Must Lowest_Name != Null Else "Pinned_Budget_Overflow"

        Next_Entries := []
        New_Total    := 0
        Self.Entries.Each(Entry) {
            If Entry.Symbol_Name == Lowest_Name {
                Evicted = Evicted.Append(Entry.Symbol_Name)
            } Else {
                Next_Entries = Next_Entries.Append(Entry)
                New_Total    = New_Total + Entry.Token_Cost
            }
        }
        Self.Entries     = Next_Entries
        Self.Used_Tokens = New_Total
    }

    Prune_Report.New(
        Evicted_Symbols = Evicted,
        Kept_Count      = Self.Entries.Length(),
        Used_Tokens     = Self.Used_Tokens,
        Token_Budget    = Self.Token_Budget,
        Pruned_At_Tick  = Self.Current_Tick
    )
}

Relation Attention_Window.Export_Focus_Symbols() -> List<Text> : Read {
    "Return the ordered list of active symbol names (focus pointer first) for Uypo-cessor's context slicer"
    Out := []
    If Self.Pointer.Target_Symbol != Null {
        Out = Out.Append(Self.Pointer.Target_Symbol)
    }
    Self.Entries.Each(Entry) {
        If not Out.Contains(Entry.Symbol_Name) {
            Out = Out.Append(Entry.Symbol_Name)
        }
    }
    Out
}
```

## Section 5.0: Precise English Surface (CNL Forms)

These controlled English patterns compile deterministically into `Attention_Router` operations without generating a `Semantic_Proposal`:

| Precise English Form | Canonical v6 Compilation |
| :--- | :--- |
| *"Create an attention window `<Name>` with budget `<N>`."* | `<Name> := Attention_Router.Default_Attention_Window(Token_Budget = <N>)` |
| *"Attend to `<Symbol>` in `<Attn>` with salience `<Score>`."* | `<Attn>.Attend(Symbol_Name = "<Symbol>", Score = <Score>)` |
| *"Shift focus of `<Attn>` to `<Symbol>`."* | `<Attn>.Shift_Focus(Target_Symbol = "<Symbol>")` |
| *"Prune `<Attn>`."* | `<Attn>.Prune()` |
| *"Export focus symbols from `<Attn>`."* | `<Attn>.Export_Focus_Symbols()` |