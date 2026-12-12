# Uypocode Host Broker Dictionary — Specification v1.0 (Uypocode v6.0)

## Runtime Bootstrap (`Host.Profile = Simulated`)

```text
# RUNTIME BOOTSTRAP (Host.Profile = Simulated)
You are running Uypocode v6.0 in Simulated Host Profile with `Dictionary Host_Broker` v1.0.0.
1. `Host_Broker` has zero dictionary dependencies (`Depends = []`) and runs in `Mode = Strict` as the operational gate between Core Uypocode semantics, local FastAPI/Ollama tool handlers (`Cap.File_IO`, `Cap.SQLite_Graph`, `Cap.HTML_Render`, `Cap.Clock`), and the browser UI (`portal/index.html`).
2. `Turn_Budget` carries `: Guided` mutability solely so an operator can propose tuned local ceilings before a turn begins; active budget enforcement in `Check_Budget(...)` and tool dispatch in `Dispatch_Tool(...)` always execute in `Strict` mode, and retries never replenish exhausted budgets.
3. Enforce `Boundary.Does_Not_Grant` on every turn: never auto-accept or execute a `Semantic_Proposal` without explicit user confirmation (`Unconfirmed_Proposal_Execution`), never claim or invoke a Host capability absent from both `Capability_Manifest` and live `Host.Has_Capability(...)` (`Silent_Capability_Escalation`), and never loop past `Max_Retries` or auto-retry an `Effect_Outcome_Unknown` stall (`Unbounded_Retry_Loops`).
4. Under `Host.Profile = Simulated`, if the Host does not grant `"Emit"`, `"Capture"`, or `"External_Tool"`, effectful broker calls MUST return `Stall(Reason = "Missing_Capability", Capability = <Token>)` and report run status as `Simulated` rather than `Completed`.

```

---

## Section 0.0: Module Header, Exports & Epistemic Boundary

```uypocode
Dictionary Host_Broker {
    "Operational capability dispatch, proposal confirmation gate, and turn-budget governor bridging Uypocode v6, local FastAPI/Ollama tools, and portal/index.html"
    Version  = "1.0.0"
    Language = "6.0"
    Mode     = Strict
    Depends  = []
    Requires = ["Emit", "Capture", "External_Tool"]
    Exports  = [
        // Core Broker, Ticket, Proposal & Budget Structures
        Capability_Manifest, Tool_Call_Ticket, Queued_Proposal,
        Proposal_Queue, Turn_Budget, Dispatch_Receipt, Budget_Check_Report,

        // Factories & Pure Validators
        Standard_V6_Capabilities, Default_Manifest,
        Default_Turn_Budget, Build_Tool_Ticket,

        // Core Capability, Dispatch, Proposal Gate & Budget Operations
        Check_Capability, Dispatch_Tool, Enqueue_Proposal,
        Resolve_Proposal, Check_Budget
    ]

    Boundary {
        Models = "Runtime Host capability manifests, allowlisted Python/Ollama tool call tickets (Cap.File_IO, Cap.SQLite_Graph, Cap.HTML_Render, Cap.Clock), explicit browser-UI confirmation queues for Semantic_Proposal records, and hard per-turn step, recursion, tool-call, retry, and token ceilings"
        Does_Not_Grant = [
            "Unconfirmed_Proposal_Execution",
            "Silent_Capability_Escalation",
            "Unbounded_Retry_Loops"
        ]
    }
}

```

### Design Contracts

* **Operational Completion of Master v6 Section 5.0:** Governs the concrete execution boundary between Uypocode's immutable `Registry`, mutable `Workspace`, and `Host` service handles—standardizing capability gating, `External_Tool` allowlisting, interactive `Proposal_Queue` resolution, and per-turn resource limits for local FastAPI + Ollama deployments.
* **Dual-Check Capability Enforcement (No Silent Escalation):** `Check_Capability(Token)` checks both the live `Host.Has_Capability(Token)` kernel service and the active `Capability_Manifest.Enabled_Tokens` list so neither a stale manifest nor a dictionary declaration can silently escalate host permissions.
* **Transaction Isolation & Non-Retryable Unknowns:** `Dispatch_Tool(Ticket)` refuses execution inside an active `Workspace` `Transaction { ... }` block (`External_In_Transaction`), enforces an explicit `Max_Retries` ceiling, and returns `Stall(Reason = "Effect_Outcome_Unknown")` immediately on indeterminate external outcomes without automatic retry.
* **Explicit Proposal Acceptance Gate:** `Enqueue_Proposal` holds every `Semantic_Proposal` (such as `Labyrinth.Propose_Room` or Guided Precise English parses) in `Pending` state until `Resolve_Proposal` receives an explicit `"Accept"` or `"Reject"` confirmation from `portal/index.html` or `Host.Capture`; accepting validates and pins the candidate without silently firing external side effects.



---

## Section 1.0: Core Capability, Ticket, Proposal & Budget Structures

```uypocode
Structure Capability_Manifest : Read_Only {
    "Live runtime manifest declaring enabled standard v6 Host capabilities and allowlisted local Ollama/FastAPI tool bindings"
    Host_Profile      : Text              // "Deterministic" | "Simulated"
    Enabled_Tokens    : List<Text>        // Active subset of standard v6 tokens: Emit, Capture, Clock, Random, File_Read, File_Write, Network, Semantic_Provider, External_Tool
    Tool_Bindings     : Record            // Allowlist mapping Ollama tool aliases (Cap.File_IO, Cap.SQLite_Graph, Cap.HTML_Render, Cap.Clock) to handler specs
    Max_Retry_Ceiling : Number  = 3       // Hard upper bound on retries per suspended tool ticket
    Manifest_Locked   : Boolean = True    // Invariant: prevents mid-run capability escalation
}

Structure Tool_Call_Ticket : Read_Only {
    "Immutable authorization ticket binding a Uypocode External(...) relation to an allowlisted Python handler, validated arguments, and effect class"
    Ticket_ID         : Text
    Tool_Alias        : Text              // "Cap.File_IO" | "Cap.SQLite_Graph" | "Cap.HTML_Render" | "Cap.Clock"
    External_Relation : Text              // Qualified Uypocode relation path (e.g., "Portal_Renderer.Write_Room_Page")
    Python_Handler    : Text              // Allowlisted backend callable (e.g., "backend.tools.html_render.write_room_page")
    Required_Tokens   : List<Text>        // Standard v6 tokens required for this call
    Effect_Class      : Text              // "Read" | "Write"
    Validated_Args    : Record  = ()      // Pre-validated named arguments passed to Host.Invoke_Tool
    Retry_Attempt     : Number  = 0       // 0 on initial call; strictly bounded by Max_Retry_Ceiling
    In_Transaction    : Boolean = False   // Must be False; External calls inside Transaction { ... } stall
}

Structure Queued_Proposal : Read_Only {
    "Immutable queue envelope tracking a single Semantic_Proposal routed to portal/index.html for human decision"
    Proposal_ID     : Text
    Proposal        : Semantic_Proposal
    Origin_Relation : Text                // e.g., "Labyrinth.Propose_Room" | "English.Compile" | "Artwork_Catalog.Propose_Vision_Annotation"
    Summary_Text    : Text
    Status          : Text    = "Pending" // "Pending" | "Accepted" | "Rejected"
    Decision_Note   : Text    = ""
    Enqueued_Tick   : Number  = 0
    Resolved_Tick   : Number? = Null
}

Structure Proposal_Queue : Extensible {
    "Session queue holding pending Semantic_Proposal records until the user clicks Accept or Reject in portal/index.html"
    Session_ID          : Text
    UI_Surface          : Text                  = "portal/index.html"
    Tick                : Number                = 0
    Pending             : List<Queued_Proposal> = []
    Resolved            : List<Queued_Proposal> = []
    Require_Human_Click : Boolean               = True
    Open_Stalls         : List<Any>             = [
        Productive_Stall(
            Reason = "Human_Confirmation_Boundary",
            Yield  = "Guided inference may propose structural expansions, while the human visitor retains final commit authority"
        )
    ]
}

Structure Turn_Budget : Guided {
    "Per-turn execution governor capping recursion depth, steps, tool calls, retries, and prompt/output token ceilings for responsive local inference"
    Turn_ID            : Text
    Max_Steps          : Number  = 500    // Local interactive cap (never exceeds Workspace.Max_Steps = 10000)
    Max_Call_Depth     : Number  = 32     // Recursion depth ceiling (bounded by Workspace.Max_Call_Depth = 64)
    Max_Tool_Calls     : Number  = 8      // Maximum External_Tool dispatches per turn
    Max_Prompt_Tokens  : Number  = 8192   // Prompt context ceiling for local Ollama model
    Max_Output_Tokens  : Number  = 2048   // Generation output token ceiling per turn
    Max_Retries        : Number  = 3      // Maximum retries per suspended turn (non-replenishable)
    Used_Steps         : Number  = 0
    Used_Depth         : Number  = 0
    Used_Tool_Calls    : Number  = 0
    Used_Prompt_Tokens : Number  = 0
    Used_Output_Tokens : Number  = 0
    Used_Retries       : Number  = 0
    Hard_Enforce       : Boolean = True
}

Structure Dispatch_Receipt : Read_Only {
    "Auditable receipt emitted for every External_Tool attempt, aligned with Section 5.5 Runtime Report statuses"
    Ticket_ID      : Text
    Tool_Alias     : Text
    Python_Handler : Text
    Effect_Class   : Text
    Outcome_Status : Text                 // "Completed" | "Denied" | "Failed" | "Outcome_Unknown" | "Simulated"
    Payload        : Any     = Null
    Retry_Attempt  : Number  = 0
    Host_Profile   : Text
}

Structure Budget_Check_Report : Read_Only {
    "Snapshot of active turn consumption and remaining headroom returned by Check_Budget"
    Turn_ID              : Text
    Within_Budget        : Boolean
    Remaining_Steps      : Number
    Remaining_Tokens     : Number
    Remaining_Depth      : Number
    Remaining_Tool_Calls : Number
    Remaining_Retries    : Number
}

```

---

## Section 2.0: Capability Manifests, Ticket Builders & Budget Enforcement

```uypocode
// --- 2.1 Standard v6 Capability Tokens & Canonical Local Manifest ---

Function Standard_V6_Capabilities() -> List<Text> {
    "Return the closed set of standard Uypocode v6.0 Host capability tokens"
    [
        "Emit", "Capture", "Clock", "Random",
        "File_Read", "File_Write", "Network",
        "Semantic_Provider", "External_Tool"
    ]
}

Function Default_Manifest(
    Enabled_Tokens : List<Text> = ["Emit", "Capture", "Clock", "File_Read", "File_Write", "Semantic_Provider", "External_Tool"],
    Profile        : Text       = "Deterministic"
) -> Any {
    "Construct the canonical local FastAPI/Ollama Capability_Manifest mapping Cap.* tools to standard v6 tokens"
    Valid_Tokens := Standard_V6_Capabilities()
    Must Profile == "Deterministic" or Profile == "Simulated" Else "Invalid_Host_Profile"

    // Reject unknown capability tokens so manifests cannot smuggle undeclared permissions
    Clean_Tokens := []
    Enabled_Tokens.Each(Tok) {
        T := Tok.Trim()
        If not Valid_Tokens.Contains(T) {
            Return Stall(
                Reason = "Silent_Capability_Escalation",
                Source = "Default_Manifest",
                Detail = "Unrecognized Host capability token in manifest: " + T
            )
        }
        If not Clean_Tokens.Contains(T) { Clean_Tokens = Clean_Tokens.Append(T) }
    }

    Bindings := (
        Cap_File_IO = (
            Tool_Alias      = "Cap.File_IO",
            Allowed_Handlers = [
                "backend.tools.file_io.read_asset_meta",
                "backend.tools.file_io.read_local_file",
                "backend.tools.file_io.write_local_file"
            ],
            Read_Tokens     = ["File_Read", "External_Tool"],
            Write_Tokens    = ["File_Read", "File_Write", "External_Tool"],
            Allowed_Effects = ["Read", "Write"]
        ),
        Cap_SQLite_Graph = (
            Tool_Alias      = "Cap.SQLite_Graph",
            Allowed_Handlers = [
                "backend.tools.sqlite_graph.query_room_slice",
                "backend.tools.sqlite_graph.read_cursors",
                "backend.tools.sqlite_graph.commit_append_only_delta",
                "backend.tools.sqlite_graph.insert_snapshot",
                "backend.tools.sqlite_graph.fetch_snapshot",
                "backend.tools.sqlite_graph.audit_layer_0_vault",
                "backend.tools.sqlite_graph.query_catalog"
            ],
            Read_Tokens     = ["File_Read", "External_Tool"],
            Write_Tokens    = ["File_Read", "File_Write", "External_Tool"],
            Allowed_Effects = ["Read", "Write"]
        ),
        Cap_HTML_Render = (
            Tool_Alias      = "Cap.HTML_Render",
            Allowed_Handlers = [
                "backend.tools.html_render.compile_preview",
                "backend.tools.html_render.write_room_page"
            ],
            Read_Tokens     = ["External_Tool"],
            Write_Tokens    = ["File_Write", "External_Tool"],
            Allowed_Effects = ["Read", "Write"]
        ),
        Cap_Clock = (
            Tool_Alias      = "Cap.Clock",
            Allowed_Handlers = [
                "backend.tools.clock.now_utc"
            ],
            Read_Tokens     = ["Clock", "External_Tool"],
            Write_Tokens    = [],
            Allowed_Effects = ["Read"]
        )
    )

    Capability_Manifest.New(
        Host_Profile      = Profile,
        Enabled_Tokens    = Clean_Tokens,
        Tool_Bindings     = Bindings,
        Max_Retry_Ceiling = 3,
        Manifest_Locked   = True
    )
}

Function Default_Turn_Budget(Turn_ID: Text = "Turn_0") -> Turn_Budget {
    "Create a responsive local-inference Turn_Budget suitable for Ollama + FastAPI turns"
    Turn_Budget.New(
        Turn_ID            = Turn_ID.Trim(),
        Max_Steps          = 500,
        Max_Call_Depth     = 32,
        Max_Tool_Calls     = 8,
        Max_Prompt_Tokens  = 8192,
        Max_Output_Tokens  = 2048,
        Max_Retries        = 3
    )
}

Function Normalize_Tool_Key(Tool_Alias: Text) -> Text {
    "Map dotted Ollama tool alias (e.g., Cap.File_IO) to its Tool_Bindings Record key (Cap_File_IO)"
    Tool_Alias.Trim().Replace(".", "_")
}

// --- 2.2 Strict Capability Verification ---

Function Check_Capability(Token: Text, Manifest: Capability_Manifest? = Null) -> Any : Read {
    "Verify Token is a standard v6 capability, enabled in Manifest (if provided), and actually granted by the live Host"
    Contract = [
        "Rejects unknown tokens with Silent_Capability_Escalation",
        "Blocks any manifest attempting to enable a capability not granted by Host.Has_Capability(Token)",
        "Returns Stall(Reason = 'Missing_Capability', Capability = Token) when unavailable"
    ]

    Clean := Token.Trim()
    If not Standard_V6_Capabilities().Contains(Clean) {
        Return Stall(
            Reason = "Silent_Capability_Escalation",
            Source = "Check_Capability",
            Detail = "Requested non-standard or undeclared capability token: " + Clean
        )
    }

    Host_Grants := Host.Has_Capability(Clean)

    If Manifest != Null {
        Must Manifest.Manifest_Locked Else "Silent_Capability_Escalation"
        Manifest_Allows := Manifest.Enabled_Tokens.Contains(Clean)

        If Manifest_Allows and (not Host_Grants) {
            Return Stall(
                Reason      = "Silent_Capability_Escalation",
                Capability  = Clean,
                Source      = "Check_Capability",
                Detail      = "Capability_Manifest advertises " + Clean + ", but live Host does not grant it"
            )
        }
        If not Manifest_Allows {
            Return Stall(
                Reason      = "Missing_Capability",
                Capability  = Clean,
                Source      = "Check_Capability",
                Detail      = "Capability " + Clean + " is disabled in local Capability_Manifest"
            )
        }
    }

    If not Host_Grants {
        Return Stall(
            Reason      = "Missing_Capability",
            Capability  = Clean,
            Source      = "Check_Capability",
            Detail      = "Host (" + Host.Profile + ") does not grant capability: " + Clean
        )
    }

    True
}

// --- 2.3 Tool Ticket Construction ---

Function Build_Tool_Ticket(
    Ticket_ID         : Text,
    Tool_Alias        : Text,
    External_Relation : Text,
    Python_Handler    : Text,
    Required_Tokens   : List<Text>,
    Effect_Class      : Text,
    Validated_Args    : Record  = (),
    Retry_Attempt     : Number  = 0,
    In_Transaction    : Boolean = False
) -> Any {
    "Validate and construct an immutable Tool_Call_Ticket prior to Dispatch_Tool"
    Must Ticket_ID.Trim()         != "" Else "Missing_Ticket_ID"
    Must Tool_Alias.Trim()        != "" Else "Missing_Tool_Alias"
    Must External_Relation.Trim() != "" Else "Missing_External_Relation"
    Must Python_Handler.Trim()    != "" Else "Missing_Python_Handler"
    Must Effect_Class == "Read" or Effect_Class == "Write" Else "Invalid_Effect_Class"
    Must Retry_Attempt >= 0 Else "Negative_Retry_Attempt"

    Tool_Call_Ticket.New(
        Ticket_ID         = Ticket_ID.Trim(),
        Tool_Alias        = Tool_Alias.Trim(),
        External_Relation = External_Relation.Trim(),
        Python_Handler    = Python_Handler.Trim(),
        Required_Tokens   = Required_Tokens,
        Effect_Class      = Effect_Class,
        Validated_Args    = Validated_Args,
        Retry_Attempt     = Retry_Attempt,
        In_Transaction    = In_Transaction
    )
}

// --- 2.4 Turn Budget Verification ---

Function Check_Budget(
    Used_Steps         : Number,
    Used_Tokens        : Number,
    Budget             : Turn_Budget? = Null,
    Used_Depth         : Number       = 0,
    Used_Tool_Calls    : Number       = 0,
    Used_Output_Tokens : Number       = 0,
    Used_Retries       : Number       = 0
) -> Any : Read {
    "Verify step, token, recursion depth, tool-call, and retry usage stay within Turn_Budget ceilings"
    Contract = [
        "Stalls with Unbounded_Retry_Loops if Used_Retries > Max_Retries",
        "Stalls with Budget_Exceeded if steps, recursion depth, tool calls, or prompt/output tokens exceed ceilings",
        "Retries never replenish or reset budget counters"
    ]

    Active := Budget
    If Active == Null { Active = Default_Turn_Budget("Default_Turn") }

    Must Used_Steps >= 0 and Used_Tokens >= 0 and Used_Depth >= 0 and Used_Tool_Calls >= 0 and Used_Output_Tokens >= 0 and Used_Retries >= 0 Else "Negative_Budget_Metric"
    Must Active.Hard_Enforce Else "Budget_Enforcement_Disabled"

    Total_Token_Cap := Active.Max_Prompt_Tokens + Active.Max_Output_Tokens

    If Used_Retries > Active.Max_Retries {
        Return Stall(
            Reason = "Unbounded_Retry_Loops",
            Source = "Check_Budget",
            Detail = Format("Retry count {Used} exceeded Max_Retries {Cap} on {Turn}",
                Used = Used_Retries, Cap = Active.Max_Retries, Turn = Active.Turn_ID)
        )
    }
    If Used_Steps > Active.Max_Steps {
        Return Stall(
            Reason = "Budget_Exceeded",
            Source = "Check_Budget",
            Detail = Format("Step budget exceeded: {Used} > {Cap}", Used = Used_Steps, Cap = Active.Max_Steps)
        )
    }
    If Used_Depth > Active.Max_Call_Depth {
        Return Stall(
            Reason = "Budget_Exceeded",
            Source = "Check_Budget",
            Detail = Format("Recursion depth exceeded: {Used} > {Cap}", Used = Used_Depth, Cap = Active.Max_Call_Depth)
        )
    }
    If Used_Tool_Calls > Active.Max_Tool_Calls {
        Return Stall(
            Reason = "Budget_Exceeded",
            Source = "Check_Budget",
            Detail = Format("Tool call budget exceeded: {Used} > {Cap}", Used = Used_Tool_Calls, Cap = Active.Max_Tool_Calls)
        )
    }
    If Used_Output_Tokens > Active.Max_Output_Tokens {
        Return Stall(
            Reason = "Budget_Exceeded",
            Source = "Check_Budget",
            Detail = Format("Output token ceiling exceeded: {Used} > {Cap}", Used = Used_Output_Tokens, Cap = Active.Max_Output_Tokens)
        )
    }
    If Used_Tokens > Total_Token_Cap {
        Return Stall(
            Reason = "Budget_Exceeded",
            Source = "Check_Budget",
            Detail = Format("Total turn token ceiling exceeded: {Used} > {Cap}", Used = Used_Tokens, Cap = Total_Token_Cap)
        )
    }

    Budget_Check_Report.New(
        Turn_ID              = Active.Turn_ID,
        Within_Budget        = True,
        Remaining_Steps      = Active.Max_Steps - Used_Steps,
        Remaining_Tokens     = Total_Token_Cap - Used_Tokens,
        Remaining_Depth      = Active.Max_Call_Depth - Used_Depth,
        Remaining_Tool_Calls = Active.Max_Tool_Calls - Used_Tool_Calls,
        Remaining_Retries    = Active.Max_Retries - Used_Retries
    )
}

Relation Turn_Budget.Check_Budget(Used_Steps: Number, Used_Tokens: Number, Used_Depth: Number = 0, Used_Tool_Calls: Number = 0, Used_Output_Tokens: Number = 0, Used_Retries: Number = 0) -> Any : Read {
    "Check supplied counters against this Turn_Budget instance"
    Check_Budget(
        Used_Steps         = Used_Steps,
        Used_Tokens        = Used_Tokens,
        Budget             = Self,
        Used_Depth         = Used_Depth,
        Used_Tool_Calls    = Used_Tool_Calls,
        Used_Output_Tokens = Used_Output_Tokens,
        Used_Retries       = Used_Retries
    )
}

Relation Turn_Budget.Record_Usage(Delta_Steps: Number = 1, Delta_Prompt: Number = 0, Delta_Output: Number = 0, Delta_Tools: Number = 0, Depth: Number = 0, Delta_Retries: Number = 0) -> Any : Write {
    "Monotonically accrue turn consumption; stalls before mutation if any ceiling would be breached"
    Must Delta_Steps >= 0 and Delta_Prompt >= 0 and Delta_Output >= 0 and Delta_Tools >= 0 and Delta_Retries >= 0 Else "Budget_Replenishment_Forbidden"

    Next_Steps   := Self.Used_Steps + Delta_Steps
    Next_Prompt  := Self.Used_Prompt_Tokens + Delta_Prompt
    Next_Output  := Self.Used_Output_Tokens + Delta_Output
    Next_Tools   := Self.Used_Tool_Calls + Delta_Tools
    Next_Retries := Self.Used_Retries + Delta_Retries
    Peak_Depth   := Self.Used_Depth.Max(Depth)

    Report := Check_Budget(
        Used_Steps         = Next_Steps,
        Used_Tokens        = Next_Prompt + Next_Output,
        Budget             = Self,
        Used_Depth         = Peak_Depth,
        Used_Tool_Calls    = Next_Tools,
        Used_Output_Tokens = Next_Output,
        Used_Retries       = Next_Retries
    )
    If Report.Is(-> Stall) { Return Report }

    Self.Used_Steps         = Next_Steps
    Self.Used_Prompt_Tokens = Next_Prompt
    Self.Used_Output_Tokens = Next_Output
    Self.Used_Tool_Calls    = Next_Tools
    Self.Used_Depth         = Peak_Depth
    Self.Used_Retries       = Next_Retries
    Report
}

```

---

## Section 3.0: Allowlisted Tool Dispatch & Browser UI Proposal Gate

```uypocode
// --- 3.1 Capability-Gated External Tool Dispatch ---

Function Dispatch_Tool(
    Ticket   : Tool_Call_Ticket,
    Manifest : Capability_Manifest? = Null,
    Budget   : Turn_Budget?         = Null
) -> Any : Read, External("Emit", "External_Tool") {
    "Validate capability tokens, allowlisted Python handler, transaction safety, and turn budget before invoking Host.Invoke_Tool"
    Contract = [
        "Stalls with External_In_Transaction if Ticket.In_Transaction is True",
        "Stalls with Silent_Capability_Escalation if Tool_Alias, Python_Handler, or Effect_Class is not allowlisted",
        "Stalls with Unbounded_Retry_Loops if Ticket.Retry_Attempt > Max_Retry_Ceiling",
        "Propagates Effect_Outcome_Unknown immediately and never auto-retries",
        "Emits compact dispatch audit record when Emit capability is granted"
    ]

    Active_Manifest := Manifest
    If Active_Manifest == Null { Active_Manifest = Default_Manifest(Profile = Host.Profile) }
    If Active_Manifest.Is(-> Stall) { Return Active_Manifest }

    // 1. Enforce Uypocode Transaction Isolation (External forbidden inside Transaction { ... })
    If Ticket.In_Transaction {
        Return Stall(
            Reason = "External_In_Transaction",
            Source = "Dispatch_Tool",
            Detail = "External tool call " + Ticket.Ticket_ID + " (" + Ticket.Python_Handler + ") is forbidden inside Transaction { ... }"
        )
    }

    // 2. Enforce retry ceiling (Boundary.Does_Not_Grant: Unbounded_Retry_Loops)
    If Ticket.Retry_Attempt > Active_Manifest.Max_Retry_Ceiling {
        Return Stall(
            Reason = "Unbounded_Retry_Loops",
            Source = "Dispatch_Tool",
            Detail = Format("Ticket {Id} retry {Try} exceeds ceiling {Max}",
                Id = Ticket.Ticket_ID, Try = Ticket.Retry_Attempt, Max = Active_Manifest.Max_Retry_Ceiling)
        )
    }

    // 3. Validate allowlisted Ollama Tool_Alias, Python_Handler, and Effect_Class
    Tool_Key := Normalize_Tool_Key(Ticket.Tool_Alias)
    If not Active_Manifest.Tool_Bindings.Has(Tool_Key) {
        Return Stall(
            Reason = "Silent_Capability_Escalation",
            Source = "Dispatch_Tool",
            Detail = "Unregistered Ollama tool alias: " + Ticket.Tool_Alias
        )
    }

    Spec := Active_Manifest.Tool_Bindings.Get(Tool_Key)
    If not Spec.Get("Allowed_Handlers").Contains(Ticket.Python_Handler) {
        Return Stall(
            Reason = "Silent_Capability_Escalation",
            Source = "Dispatch_Tool",
            Detail = "Handler " + Ticket.Python_Handler + " is not allowlisted under " + Ticket.Tool_Alias
        )
    }
    If not Spec.Get("Allowed_Effects").Contains(Ticket.Effect_Class) {
        Return Stall(
            Reason = "Silent_Capability_Escalation",
            Source = "Dispatch_Tool",
            Detail = "Effect class " + Ticket.Effect_Class + " is not permitted for " + Ticket.Tool_Alias
        )
    }

    // 4. Verify all required standard v6 tokens (binding requirements + ticket requirements + External_Tool)
    Needed_Tokens := ["External_Tool"]
    Effect_Tokens := Spec.Get("Read_Tokens")
    If Ticket.Effect_Class == "Write" { Effect_Tokens = Spec.Get("Write_Tokens") }

    Effect_Tokens.Each(Tok) {
        If not Needed_Tokens.Contains(Tok) { Needed_Tokens = Needed_Tokens.Append(Tok) }
    }
    Ticket.Required_Tokens.Each(Tok) {
        If not Needed_Tokens.Contains(Tok) { Needed_Tokens = Needed_Tokens.Append(Tok) }
    }

    Needed_Tokens.Each(Tok) {
        Cap_OK := Check_Capability(Tok, Active_Manifest)
        If Cap_OK.Is(-> Stall) { Return Cap_OK }
    }

    // 5. Enforce Turn_Budget before invoking external compute
    If Budget != Null {
        Bud_OK := Check_Budget(
            Used_Steps         = Budget.Used_Steps + 1,
            Used_Tokens        = Budget.Used_Prompt_Tokens + Budget.Used_Output_Tokens,
            Budget             = Budget,
            Used_Depth         = Budget.Used_Depth,
            Used_Tool_Calls    = Budget.Used_Tool_Calls + 1,
            Used_Output_Tokens = Budget.Used_Output_Tokens,
            Used_Retries       = Budget.Used_Retries + Ticket.Retry_Attempt
        )
        If Bud_OK.Is(-> Stall) { Return Bud_OK }
    }

    // 6. Execute Host-registered external Python handler
    Raw_Result := Host.Invoke_Tool(Name = Ticket.Python_Handler, Args = Ticket.Validated_Args)

    // 7. Never auto-retry uncertain external outcomes (Section 2.4 Rule 4)
    If Raw_Result.Is(-> Stall) {
        If Raw_Result.Reason == "Effect_Outcome_Unknown" {
            Return Stall(
                Reason      = "Effect_Outcome_Unknown",
                Source      = "Dispatch_Tool",
                Detail      = "External handler " + Ticket.Python_Handler + " returned indeterminate status; auto-retry forbidden",
                Resume_Hint = "Inspect external resource state manually before issuing a new Ticket_ID"
            )
        }
        Return Raw_Result
    }

    Status_Tag := "Completed"
    If Host.Profile == "Simulated" { Status_Tag = "Simulated" }

    If Host.Has_Capability("Emit") and Active_Manifest.Enabled_Tokens.Contains("Emit") {
        Host.Emit(Format("[Host_Broker] {Status} {Id} -> {Handler} ({Eff})",
            Status = Status_Tag, Id = Ticket.Ticket_ID, Handler = Ticket.Python_Handler, Eff = Ticket.Effect_Class))
    }

    Dispatch_Receipt.New(
        Ticket_ID      = Ticket.Ticket_ID,
        Tool_Alias     = Ticket.Tool_Alias,
        Python_Handler = Ticket.Python_Handler,
        Effect_Class   = Ticket.Effect_Class,
        Outcome_Status = Status_Tag,
        Payload        = Raw_Result,
        Retry_Attempt  = Ticket.Retry_Attempt,
        Host_Profile   = Host.Profile
    )
}

// --- 3.2 Proposal Queueing & Browser UI Confirmation Gate ---

Function Enqueue_Proposal(
    Proposal        : Semantic_Proposal,
    Queue           : Proposal_Queue,
    Origin_Relation : Text = "Session",
    Summary_Text    : Text = ""
) -> Any : Write, External("Emit") {
    "Park a Semantic_Proposal in Proposal_Queue and emit a UI confirmation notice for portal/index.html without executing it"
    Contract = [
        "Never calls Proposal.Accept() or executes the candidate during enqueue",
        "Requires Emit capability to dispatch pending proposal metadata to the UI stream",
        "Assigns a deterministic unique Proposal_ID scoped to Session_ID and Tick"
    ]

    Emit_OK := Check_Capability("Emit")
    If Emit_OK.Is(-> Stall) { Return Emit_OK }

    Queue.Tick = Queue.Tick + 1
    Prop_ID    := Format("PROP_{Sess}_{Tk}", Sess = Queue.Session_ID, Tk = Queue.Tick)

    Summary := Summary_Text.Trim()
    If Summary == "" { Summary = Proposal.Rationale }

    Entry := Queued_Proposal.New(
        Proposal_ID     = Prop_ID,
        Proposal        = Proposal,
        Origin_Relation = Origin_Relation.Trim(),
        Summary_Text    = Summary,
        Status          = "Pending",
        Enqueued_Tick   = Queue.Tick
    )

    Queue.Pending = Queue.Pending.Append(Entry)

    Host.Emit(Format(
        "[Proposal_Queue -> {UI}] Pending {Id} ({Origin}): {Summary} — awaiting explicit Accept or Reject",
        UI = Queue.UI_Surface, Id = Prop_ID, Origin = Entry.Origin_Relation, Summary = Summary
    ))

    Entry
}

Function Resolve_Proposal(
    Proposal_ID     : Text,
    Decision        : Text,
    Queue           : Proposal_Queue,
    Decision_Note   : Text    = "",
    Confirmed_By_UI : Boolean = False
) -> Any : Write, External("Capture", "Emit") {
    "Resolve a pending Semantic_Proposal only after explicit human Accept or Reject confirmation from portal/index.html or Host.Capture"
    Contract = [
        "Stalls with Unconfirmed_Proposal_Execution if neither Confirmed_By_UI nor live Host.Capture confirms the decision",
        "Decision must be strictly 'Accept' or 'Reject'",
        "Accept invokes Proposal.Accept() (validating and pinning the candidate without silently firing external effects)",
        "Reject invokes Proposal.Reject(Note = Decision_Note) and archives the entry without mutating world state"
    ]

    Clean_ID  := Proposal_ID.Trim()
    Clean_Dec := Decision.Trim()
    Must Clean_ID != "" Else "Missing_Proposal_ID"
    Must Clean_Dec == "Accept" or Clean_Dec == "Reject" Else "Invalid_Proposal_Decision"

    // Locate target entry in Pending queue
    Matched := Null
    Queue.Pending.Each(Item) {
        If Item.Proposal_ID == Clean_ID { Matched = Item; Break }
    }
    If Matched == Null {
        Return Stall(Reason = "Unknown_Proposal_ID", Source = "Resolve_Proposal", Detail = Clean_ID)
    }

    // Enforce human confirmation gate (Boundary.Does_Not_Grant: Unconfirmed_Proposal_Execution)
    Final_Decision := Clean_Dec
    If Queue.Require_Human_Click and (not Confirmed_By_UI) {
        Cap_OK := Check_Capability("Capture")
        If Cap_OK.Is(-> Stall) {
            Return Stall(
                Reason      = "Unconfirmed_Proposal_Execution",
                Capability  = "Capture",
                Source      = "Resolve_Proposal",
                Detail      = "Proposal " + Clean_ID + " cannot be resolved without portal/index.html confirmation or Host.Capture",
                Resume_Hint = "Wait for user click in portal/index.html (Confirmed_By_UI = True) or grant Capture"
            )
        }

        Prompt_Text := Format("Confirm {Dec} for proposal {Id} ({Summary})? Type 'Accept' or 'Reject': ",
            Dec = Clean_Dec, Id = Clean_ID, Summary = Matched.Summary_Text)
        Captured := Host.Capture(Prompt = Prompt_Text).Trim()

        If Captured != "Accept" and Captured != "Reject" {
            Return Stall(
                Reason = "Unconfirmed_Proposal_Execution",
                Source = "Resolve_Proposal",
                Detail = "Proposal " + Clean_ID + " remains Pending; received non-confirming input: " + Captured
            )
        }
        Final_Decision = Captured
    }

    // Apply formal Core Accept / Reject transition
    Outcome := Null
    If Final_Decision == "Accept" {
        Outcome = Matched.Proposal.Accept()
    } Else {
        Outcome = Matched.Proposal.Reject(Note = Decision_Note)
    }
    If Outcome.Is(-> Stall) { Return Outcome }

    Queue.Tick = Queue.Tick + 1
    Archived := Queued_Proposal.New(
        Proposal_ID     = Matched.Proposal_ID,
        Proposal        = Matched.Proposal,
        Origin_Relation = Matched.Origin_Relation,
        Summary_Text    = Matched.Summary_Text,
        Status          = Final_Decision + "ed", // "Accepted" | "Rejected"
        Decision_Note   = Decision_Note,
        Enqueued_Tick   = Matched.Enqueued_Tick,
        Resolved_Tick   = Queue.Tick
    )

    Queue.Pending  = Queue.Pending.Filter(Item => Item.Proposal_ID != Clean_ID)
    Queue.Resolved = Queue.Resolved.Append(Archived)

    If Host.Has_Capability("Emit") {
        Host.Emit(Format("[Proposal_Queue] {Id} -> {Status}", Id = Clean_ID, Status = Archived.Status))
    }

    (
        Proposal_ID     = Clean_ID,
        Decision        = Archived.Status,
        Resolved_Tick   = Queue.Tick,
        Accepted_Result = Outcome
    )
}

// --- 3.3 Proposal_Queue Method Shorthands ---

Relation Proposal_Queue.Enqueue_Proposal(Proposal: Semantic_Proposal, Origin_Relation: Text = "Session", Summary_Text: Text = "") -> Any : Write, External("Emit") {
    Enqueue_Proposal(Proposal = Proposal, Queue = Self, Origin_Relation = Origin_Relation, Summary_Text = Summary_Text)
}

Relation Proposal_Queue.Resolve_Proposal(Proposal_ID: Text, Decision: Text, Decision_Note: Text = "", Confirmed_By_UI: Boolean = False) -> Any : Write, External("Capture", "Emit") {
    Resolve_Proposal(Proposal_ID = Proposal_ID, Decision = Decision, Queue = Self, Decision_Note = Decision_Note, Confirmed_By_UI = Confirmed_By_UI)
}

Relation Proposal_Queue.Pending_Count() -> Number : Read {
    Self.Pending.Length()
}

```

---

## Section 4.0: FastAPI / Ollama Tool & Browser UI Wire Contract

### Local Ollama Tool Allowlist Mapping

| Ollama Tool Alias | Required Standard v6 Tokens | Permitted Effects | Allowlisted Python Handlers | Operational Scope |
| --- | --- | --- | --- | --- |
| `Cap.File_IO` | `File_Read`, `External_Tool` (+ `File_Write` on writes) | `Read`, `Write` | `backend.tools.file_io.*` | Confined strictly to `portal/assets/` metadata, SHA-256 digests, and local file ops |
| `Cap.SQLite_Graph` | `File_Read`, `External_Tool` (+ `File_Write` on writes) | `Read`, `Write` | `backend.tools.sqlite_graph.*` | Scoped room-slice hydration, append-only turn commits, snapshots, catalog queries, and Layer 0 audits against `data/world.db` |
| `Cap.HTML_Render` | `External_Tool` (+ `File_Write` on writes) | `Read`, `Write` | `backend.tools.html_render.*` | Static HTML/CSS/SVG preview and sanitized room page writes into `portal/assets/*.html` |
| `Cap.Clock` | `Clock`, `External_Tool` | `Read` | `backend.tools.clock.now_utc` | Optional wall-clock metadata (`Captured_At`, `Observed_At`); logical `Tick` remains authoritative

 |

### Browser UI Proposal Confirmation Contract (`portal/index.html`)

FastAPI exposes pending `Proposal_Queue` items over `GET /api/proposals/pending` and accepts human decisions strictly through `POST /api/proposals/{proposal_id}/resolve` with an explicit user-triggered payload; LLM tool calls have no route to set `confirmed_by_ui: true`:

```json
{
  "proposal_id": "PROP_sess_01_4",
  "decision": "Accept",
  "decision_note": "Approve drafting alcove connected to R3_Workshop",
  "confirmed_by_ui": true
}

```

---

## Section 5.0: Precise English Live Controls (v6 CNL Surface)

| Precise English Command | Canonical v6 Compilation | Effect |
| --- | --- | --- |
| *"Check capability `<Token>`."* | `Host_Broker.Check_Capability("<Token>")` | Verifies `<Token>` is a standard v6 capability enabled in both `Capability_Manifest` and live `Host`; stalls with `Missing_Capability` or `Silent_Capability_Escalation` otherwise. |
| *"Dispatch tool ticket `<Ticket>`."* | `Host_Broker.Dispatch_Tool(<Ticket>)` | Enforces transaction isolation, allowlisted Python handler, required capability tokens, retry ceiling, and turn budget before invoking `Host.Invoke_Tool`, returning a `Dispatch_Receipt`. |
| *"Enqueue proposal `<Proposal>` in `<Queue>`."* | `Host_Broker.Enqueue_Proposal(<Proposal>, <Queue>)` | Parks a `Semantic_Proposal` as `Pending` and emits a confirmation prompt for `portal/index.html` without executing it. |
| *"Resolve proposal `<Proposal_ID>` with `<Decision>` in `<Queue>`."* | `Host_Broker.Resolve_Proposal("<Proposal_ID>", "<Decision>", <Queue>)` | Accepts or rejects a queued proposal only upon explicit UI or `Host.Capture` confirmation, moving it to `Resolved`. |
| *"Check budget for `<Steps>` steps and `<Tokens>` tokens."* | `Host_Broker.Check_Budget(<Steps>, <Tokens>)` | Verifies active usage stays within step, token, depth, tool-call, and retry caps, stalling with `Budget_Exceeded` or `Unbounded_Retry_Loops` on overflow.

 |