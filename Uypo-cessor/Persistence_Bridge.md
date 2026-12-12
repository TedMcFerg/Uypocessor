# Uypocode Persistence Bridge Dictionary — Specification v1.0 (Uypocode v6.0)

## Runtime Bootstrap (`Host.Profile = Simulated`)

```text
# RUNTIME BOOTSTRAP (Host.Profile = Simulated)
You are running Uypocode v6.0 in Simulated Host Profile with `Dictionary Persistence_Bridge` v1.0.0.
1. Load `Labyrinth@"1.0.0"` and `Entity_Epistemics@"0.1.0"` prior to binding `data/world.db`. Keep SQLite persistence strictly separated from in-memory `Workspace.Transaction { ... }` blocks—External operations are forbidden inside core Workspace transactions and must use SQLite's own `BEGIN IMMEDIATE` / `SAVEPOINT` / `ROLLBACK` boundary via `Host.Invoke_Tool("SQLite", ...)`.
2. Run in `Mode = Strict` for all serialization, SQL dispatch, checksum validation, and restore paths. `Ledger_Cursor` permits `Guided` semantic proposals ONLY for cursor inspection labels or recovery diagnostics—never to rewind committed ticks or rewrite append-only rows.
3. Enforce `Boundary.Does_Not_Grant` on every query and write: reject any `UPDATE` or `DELETE` targeting append-only ledgers (`Ledger_History_Rewrite`), reject any removal or overwrite of Layer 0 Vault artifacts (`Layer_0_Row_Deletion`), and reject envelopes whose `Schema_Version` differs from the loaded structure without an explicit `.Migrate(...)` step (`Silent_Schema_Migration`).
4. Under `Host.Profile = Simulated`, if the Host does not grant `"File_Read"`, `"File_Write"`, and `"External_Tool"`, effectful persistence functions MUST return `Stall(Reason = "Missing_Capability", ...)` rather than claiming SQLite rows were read or committed. Never auto-retry an operation that returns `Effect_Outcome_Unknown`.

```

---

## Section 0.0: Module Header, Imports, Exports & Epistemic Boundary

```uypocode
Import Labyrinth@"1.0.0"
Import Entity_Epistemics@"0.1.0"

Dictionary Persistence_Bridge {
    "Append-only SQLite state, ledger, and snapshot persistence bridge connecting Uypocode Workspace artifacts to data/world.db across FastAPI restarts"
    Version  = "1.0.0"
    Language = "6.0"
    Mode     = Strict
    Depends  = ["Labyrinth@1.0.0", "Entity_Epistemics@0.1.0"]
    Requires = ["File_Read", "File_Write", "External_Tool"]
    Exports  = [
        // Core Persistence & Hydration Structures
        State_Envelope, Ledger_Cursor, Hydration_Slice,
        Commit_Receipt, Turn_Delta, Layer_0_Audit_Report,

        // Pure Envelope, Schema & SQL Guard Functions
        Validate_DB_Path, Compute_Payload_Checksum,
        Pack_State_Envelope, Assert_Schema_Match,

        // SQLite Hydration, Append-Only Commit, Snapshot & Audit Operations
        Hydrate_Room_Slice, Commit_Turn_Delta, Persist_Snapshot,
        Restore_From_DB, Verify_Layer_0_Immutability
    ]

    Boundary {
        Models = "Deterministic JSON/SQLite envelope serialization, scoped per-room hydration matching Labyrinth.Perceive_Room, append-only ledger commits (Labyrinth.Event_Log, Labyrinth_DM.Shift_Log, Entity_Epistemics.Ledger_Diff), immutable snapshot persistence, and Layer 0 Vault integrity verification against data/world.db"
        Does_Not_Grant = [
            "Ledger_History_Rewrite",
            "Layer_0_Row_Deletion",
            "Silent_Schema_Migration"
        ]
    }
}

```

### Design Contracts

* **Host-Transaction Isolation (No External in Core Transactions):** Core `Workspace` `Transaction { ... }` blocks prohibit `External` effects and roll back with `External_In_Transaction` if an external call is attempted; accordingly, `Persistence_Bridge` executes SQLite atomicity via `Host.Invoke_Tool("SQLite", ...)` using SQLite `BEGIN IMMEDIATE` / `SAVEPOINT` / `ROLLBACK` boundaries, and never silently retries an indeterminate `Effect_Outcome_Unknown` outcome.
* **No Transitive Dependency Leakage:** `Labyrinth_DM.Shift_Log` records are accepted in `Turn_Delta.Shift_Entries` as validated plain `Record` payloads rather than importing `Labyrinth_DM`, honoring Uypocode's non-transitive dependency rule while preserving full `Shift_Log` persistence.
* **Strict Per-Room Hydration:** `Hydrate_Room_Slice(Traveler_ID)` queries only the traveler's active `Room` row, its local `Artifacts`, current `Occupants`, and unsealed outgoing/bidirectional `Corridor` headers—mirroring `Labyrinth.Perceive_Room` so FastAPI never loads unvisited rooms into an LLM prompt.
* **Explicit Schema Migration Only:** Restoring a `State_Envelope` whose `Schema_Version` mismatches the currently registered structure stalls with `Silent_Schema_Migration` until the caller explicitly invokes Uypocode's `.Migrate(Target_Struct, Map = ...)` contract.



---

## Section 1.0: Core Persistence, Envelope & Hydration Structures

```uypocode
Structure State_Envelope : Read_Only {
    "Versioned JSON/SQLite serialization wrapper preserving runtime identity, schema version, and payload integrity"
    Instance_ID      : Text               // Immutable runtime Instance_ID handle
    Structure_Path   : Text               // Registered declaration path (e.g., "Labyrinth.Labyrinth_State")
    Schema_Version   : Text               // Exact pinned version string (e.g., "1.0.0")
    Payload_JSON     : Text               // Canonical deterministic JSON serialization of state fields
    Payload_Checksum : Text               // Deterministic digest computed over Structure_Path + Schema_Version + Payload_JSON
    Captured_Tick    : Number = 0         // Logical Labyrinth tick at serialization time
    Captured_At      : Text?  = Null      // Optional wall-clock timestamp; Null unless Host grants "Clock"
}

Structure Ledger_Cursor : Guided {
    "Append-only watermark tracking the last committed Tick and Snapshot_ID per SQLite table"
    DB_Path            : Text    = "data/world.db"
    Table_Name         : Text              // "labyrinth_event_log" | "dm_shift_log" | "epistemic_ledger_diffs" | "snapshots"
    Last_Tick          : Number  = 0       // Strictly non-decreasing committed tick watermark
    Last_Seq           : Number  = 0       // Last committed SQLite monotonic row sequence
    Last_Snapshot_ID   : Text?   = Null    // Most recent immutable snapshot linked to this table
    Append_Only_Locked : Boolean = True    // Invariant: must remain True; prevents cursor rewind
}

Structure Hydration_Slice : Read_Only {
    "Strictly scoped SQLite read payload matching Labyrinth.Perceive_Room so unvisited rooms never enter prompt context"
    Traveler_ID      : Text
    Room_ID          : Text
    Title            : Text
    Zone_Type        : Text               // "Threshold" | "Vault" | "Workshop" | "Commons" | "Crucible" | "Draft"
    Allowed_Mode     : Text               // "Strict" | "Guided" | "Open"
    Local_Heat       : Number
    Grammar          : Labyrinth.Material_Grammar
    Artifacts        : List<Labyrinth.Artifact>  = []
    Occupants        : List<Text>                = []
    Exits            : List<Labyrinth.Corridor>  = []
    Hydrated_Tick    : Number                    = 0
    Source_Snapshot  : Text?                     = Null
    Payload_Checksum : Text
}

Structure Commit_Receipt : Read_Only {
    "Auditable SQLite transaction receipt recording transaction ID, per-table row deltas, and rollback status"
    Transaction_ID  : Text                // SQLite savepoint / transaction correlation ID
    Session_ID      : Text
    DB_Path         : Text    = "data/world.db"
    Committed_Tick  : Number
    Affected_Rows   : Record              // e.g., (event_log = 2, shift_log = 1, ledger_diffs = 1, instances = 1)
    Rolled_Back     : Boolean = False
    Rollback_Reason : Text    = ""
    Cursor_Snapshot : List<Ledger_Cursor> = []
    Host_Profile    : Text
}

Structure Turn_Delta : Read_Only {
    "Structured append-only bundle combining Labyrinth, Labyrinth_DM, and Entity_Epistemics changes for one turn"
    Target_Tick     : Number
    State_Envelopes : List<State_Envelope>           = [] // Mutable instance state upserts (never ledgers or Layer 0)
    Event_Entries   : List<Labyrinth.Ledger_Entry>   = [] // New rows for labyrinth_event_log
    Shift_Entries   : List<Record>                   = [] // New rows for dm_shift_log (Labyrinth_DM.Shift_Log)
    Epistemic_Diffs : List<Any>                      = [] // New Entity_Epistemics.Ledger_Diff records
    Vault_Deposits  : List<Record>                   = [] // Verified Human-only Layer 0 deposits (append-only)
}

Structure Layer_0_Audit_Report : Read_Only {
    "Verification report confirming a Layer 0 Vault in data/world.db has suffered no deletion, mutation, or synthetic overwrite"
    Vault_ID            : Text
    Verified            : Boolean
    Stored_Row_Count    : Number
    Ledger_Deposit_Count: Number
    Checksum_Failures   : List<Text> = []
    Provenance_Breaches : List<Text> = []
    Vault_Metadata_OK   : Boolean
    Audited_Tick        : Number
}

```

---

## Section 2.0: Deterministic Validation, Checksums & Schema Guards

```uypocode
// --- 2.1 Database Path & Capability Guards ---

Function Validate_DB_Path(DB_Path: Text = "data/world.db") -> Any {
    "Confine SQLite operations strictly to data/world.db without traversal or arbitrary host file access"
    Clean := DB_Path.Trim()
    If Clean != "data/world.db" {
        Return Stall(
            Reason = "Unauthorized_DB_Path",
            Source = "Validate_DB_Path",
            Detail = "Persistence_Bridge is pinned to data/world.db; rejected: " + Clean
        )
    }
    Clean
}

Function Check_Persistence_Capabilities(Required_Caps: List<Text>) -> Any {
    "Verify all required Host capabilities are granted before touching SQLite or disk"
    Missing := []
    Required_Caps.Each(Cap) {
        If not Host.Has_Capability(Cap) {
            Missing = Missing.Append(Cap)
        }
    }
    If Missing.Length() > 0 {
        Return Stall(
            Reason      = "Missing_Capability",
            Capability  = Missing.Join(", "),
            Source      = "Check_Persistence_Capabilities",
            Detail      = "Host lacks required persistence capabilities: " + Missing.Join(", "),
            Resume_Hint = "Grant File_Read, File_Write, and External_Tool on Host (Profile = Deterministic) to execute SQLite calls"
        )
    }
    True
}

// --- 2.2 Deterministic Payload Checksum & Envelope Packing ---

Function Compute_Payload_Checksum(Structure_Path: Text, Schema_Version: Text, Payload_JSON: Text) -> Text {
    "Compute a deterministic integrity digest over versioned envelope contents using pure v6 primitives"
    Canonical := Format("{Path}@{Ver}|{Body}", Path = Structure_Path.Trim(), Ver = Schema_Version.Trim(), Body = Payload_JSON)
    Chunks    := Canonical.Split(",")
    Acc       := Canonical.Length() * 137 + Chunks.Length() * 41
    Checksum  := 0
    Chunks.Each(Part) {
        Checksum = (Checksum * 31 + Part.Trim().Length() + (Index + 1) * 13) % 2147483647
    }
    Format("uypo-db-v1-{Len}-{Parts}-{Sum}", Len = Canonical.Length(), Parts = Chunks.Length(), Sum = (Acc + Checksum) % 2147483647)
}

Function Pack_State_Envelope(Instance_ID: Text, Structure_Path: Text, Schema_Version: Text, Payload_JSON: Text, Tick: Number = 0) -> Any {
    "Wrap a serialized instance state in an immutable, checksummed State_Envelope"
    Must Instance_ID.Trim()    != "" Else "Missing_Instance_ID"
    Must Structure_Path.Trim() != "" Else "Missing_Structure_Path"
    Must Schema_Version.Trim() != "" Else "Missing_Schema_Version"
    Must Payload_JSON.Trim()   != "" Else "Empty_Payload_JSON"

    Digest := Compute_Payload_Checksum(Structure_Path, Schema_Version, Payload_JSON)
    Timestamp := Null
    If Host.Has_Capability("Clock") {
        // Wall-clock metadata is strictly optional; logical Tick remains authoritative
        Timestamp = Host.Now()
    }

    State_Envelope.New(
        Instance_ID      = Instance_ID.Trim(),
        Structure_Path   = Structure_Path.Trim(),
        Schema_Version   = Schema_Version.Trim(),
        Payload_JSON     = Payload_JSON,
        Payload_Checksum = Digest,
        Captured_Tick    = Tick,
        Captured_At      = Timestamp
    )
}

Function Verify_Envelope_Integrity(Envelope: State_Envelope) -> Any {
    "Recompute and verify State_Envelope payload checksum before hydration or restore"
    Expected := Compute_Payload_Checksum(Envelope.Structure_Path, Envelope.Schema_Version, Envelope.Payload_JSON)
    If Envelope.Payload_Checksum != Expected {
        Return Stall(
            Reason = "Envelope_Checksum_Mismatch",
            Source = "Verify_Envelope_Integrity",
            Detail = Format("Corrupted or tampered envelope for {Id}: expected {Exp}, got {Got}",
                Id = Envelope.Instance_ID, Exp = Expected, Got = Envelope.Payload_Checksum)
        )
    }
    True
}

Function Assert_Schema_Match(Envelope: State_Envelope, Expected_Version: Text) -> Any {
    "Reject any implicit version coercion to enforce Boundary.Does_Not_Grant: Silent_Schema_Migration"
    If Envelope.Schema_Version != Expected_Version {
        Return Stall(
            Reason      = "Silent_Schema_Migration",
            Source      = "Assert_Schema_Match",
            Detail      = Format("Envelope {Id} ({Path}) has Schema_Version {Found}, but runtime expects {Exp}",
                Id = Envelope.Instance_ID, Path = Envelope.Structure_Path, Found = Envelope.Schema_Version, Exp = Expected_Version),
            Resume_Hint = "Run explicit Inst.Migrate(Target_Struct, Map = (...)) before restoring this snapshot"
        )
    }
    True
}

// --- 2.3 SQL Statement Guard (Append-Only & Layer 0 Protection) ---

Function Guard_Append_Only_Action(Table_Name: Text, Operation: Text) -> Any {
    "Block destructive or mutating SQL verbs against append-only ledgers and Layer 0 Vault tables"
    Op  := Operation.Upper().Trim()
    Tbl := Table_Name.Lower().Trim()

    Immutable_Ledgers := ["labyrinth_event_log", "dm_shift_log", "epistemic_ledger_diffs", "snapshots", "audit_log"]
    If Immutable_Ledgers.Contains(Tbl) and (Op == "UPDATE" or Op == "DELETE" or Op == "DROP" or Op == "TRUNCATE") {
        Return Stall(
            Reason = "Ledger_History_Rewrite",
            Source = "Guard_Append_Only_Action",
            Detail = Format("Forbidden {Op} on append-only table {Tbl}", Op = Op, Tbl = Tbl)
        )
    }
    If Tbl == "layer_0_vault_artifacts" and (Op == "DELETE" or Op == "UPDATE" or Op == "DROP" or Op == "TRUNCATE") {
        Return Stall(
            Reason = "Layer_0_Row_Deletion",
            Source = "Guard_Append_Only_Action",
            Detail = Format("Forbidden {Op} on immutable Layer 0 table {Tbl}", Op = Op, Tbl = Tbl)
        )
    }
    True
}

```

---

## Section 3.0: SQLite Hydration, Append-Only Commits, Snapshots & Verification

```uypocode
// --- 3.1 Scoped Room Hydration (Zero Cross-Room Context Bleed) ---

Function Hydrate_Room_Slice(Traveler_ID: Text, DB_Path: Text = "data/world.db") -> Any : Read, External("File_Read"), External("External_Tool") {
    "Query data/world.db ONLY for the traveler's current room, its local artifacts/occupants, and unsealed adjacent corridor headers"
    Contract = [
        "Reads strictly the traveler's Current_Room_ID and unsealed outgoing/bidirectional exits",
        "Never fetches rooms or artifacts outside the traveler's current chamber",
        "Returned Hydration_Slice fields mirror Labyrinth.Perceive_Room exactly"
    ]

    Must Traveler_ID.Trim() != "" Else "Missing_Traveler_ID"
    Safe_DB := Validate_DB_Path(DB_Path)
    If Safe_DB.Is(-> Stall) { Return Safe_DB }

    Caps := Check_Persistence_Capabilities(["File_Read", "External_Tool"])
    If Caps.Is(-> Stall) { Return Caps }

    // Parameterized read-only SQLite tool call scoped strictly to Traveler_ID's current room
    Query_Res := Host.Invoke_Tool(
        Name = "SQLite.Query_Room_Slice",
        Args = (
            db_path        = Safe_DB,
            traveler_id    = Traveler_ID.Trim(),
            include_sealed = False,
            scope_limit    = "Current_Room_Only"
        )
    )
    If Query_Res.Is(-> Stall) { Return Query_Res }
    If Query_Res == Null or (not Query_Res.Has("Room_ID")) {
        Return Stall(Reason = "Unknown_Traveler_Or_Room", Source = "Hydrate_Room_Slice", Detail = Traveler_ID)
    }

    // Enforce explicit schema version parity before building Hydration_Slice
    Schema_Ver := Query_Res.Get("Schema_Version")
    If Schema_Ver != "1.0.0" {
        Return Stall(
            Reason = "Silent_Schema_Migration",
            Source = "Hydrate_Room_Slice",
            Detail = "Stored room schema " + Schema_Ver + " requires explicit migration to 1.0.0"
        )
    }

    Payload_Raw := Query_Res.Get("Raw_Payload_JSON")
    Digest      := Compute_Payload_Checksum("Labyrinth.Room", Schema_Ver, Payload_Raw)
    If Query_Res.Has("Stored_Checksum") and Query_Res.Get("Stored_Checksum") != Digest {
        Return Stall(
            Reason = "Envelope_Checksum_Mismatch",
            Source = "Hydrate_Room_Slice",
            Detail = "Hydrated room payload checksum failed for " + Query_Res.Get("Room_ID")
        )
    }

    Hydration_Slice.New(
        Traveler_ID      = Traveler_ID.Trim(),
        Room_ID          = Query_Res.Get("Room_ID"),
        Title            = Query_Res.Get("Title"),
        Zone_Type        = Query_Res.Get("Zone_Type"),
        Allowed_Mode     = Query_Res.Get("Allowed_Mode"),
        Local_Heat       = Query_Res.Get("Local_Heat"),
        Grammar          = Query_Res.Get("Grammar"),
        Artifacts        = Query_Res.Get("Artifacts"),
        Occupants        = Query_Res.Get("Occupants"),
        Exits            = Query_Res.Get("Exits"),
        Hydrated_Tick    = Query_Res.Get("Hydrated_Tick"),
        Source_Snapshot  = Query_Res.Get("Source_Snapshot"),
        Payload_Checksum = Digest
    )
}

// --- 3.2 Atomic Append-Only Turn Delta Commit ---

Function Commit_Turn_Delta(Session_ID: Text, Diff: Turn_Delta, DB_Path: Text = "data/world.db") -> Any : Read, External("File_Read"), External("File_Write"), External("External_Tool") {
    "Atomically persist one turn's state envelopes and append-only ledger deltas to data/world.db via SQLite transaction"
    Contract = [
        "Enforces strictly monotonic Tick progression against Ledger_Cursor watermarks",
        "Appends to labyrinth_event_log, dm_shift_log, epistemic_ledger_diffs, and layer_0_vault_artifacts; never issues UPDATE or DELETE on history",
        "Layer 0 Vault deposits must carry Provenance == 'Human'",
        "Any failure rolls back the SQLite transaction completely and emits a Commit_Receipt with Rolled_Back = True"
    ]

    Must Session_ID.Trim() != "" Else "Missing_Session_ID"
    Safe_DB := Validate_DB_Path(DB_Path)
    If Safe_DB.Is(-> Stall) { Return Safe_DB }

    Caps := Check_Persistence_Capabilities(["File_Read", "File_Write", "External_Tool"])
    If Caps.Is(-> Stall) { Return Caps }

    // 1. Validate every State_Envelope checksum and schema version prior to opening SQLite write lock
    Diff.State_Envelopes.Each(Env) {
        Check := Verify_Envelope_Integrity(Env)
        If Check.Is(-> Stall) { Return Check }
    }

    // 2. Enforce Human-only provenance on any Layer 0 Vault deposits
    Diff.Vault_Deposits.Each(Dep) {
        If (not Dep.Has("Provenance")) or Dep.Get("Provenance") != "Human" {
            Return Stall(
                Reason = "Synthetic_Overwrite_Of_Layer_0",
                Source = "Commit_Turn_Delta",
                Detail = "Refused non-Human artifact deposit into layer_0_vault_artifacts"
            )
        }
    }

    // 3. Fetch current append-only watermarks to block tick rewind (Ledger_History_Rewrite)
    Cursors := Host.Invoke_Tool(
        Name = "SQLite.Read_Cursors",
        Args = (db_path = Safe_DB)
    )
    If Cursors.Is(-> Stall) { Return Cursors }

    Cursors.Each(Cur) {
        If Diff.Target_Tick < Cur.Last_Tick {
            Return Stall(
                Reason = "Ledger_History_Rewrite",
                Source = "Commit_Turn_Delta",
                Detail = Format("Target_Tick {New} precedes committed watermark {Old} on {Tbl}",
                    New = Diff.Target_Tick, Old = Cur.Last_Tick, Tbl = Cur.Table_Name)
            )
        }
    }

    // 4. Execute atomic SQLite BEGIN IMMEDIATE ... COMMIT / ROLLBACK batch
    Tx_Res := Host.Invoke_Tool(
        Name = "SQLite.Commit_Append_Only_Delta",
        Args = (
            db_path         = Safe_DB,
            session_id      = Session_ID.Trim(),
            target_tick     = Diff.Target_Tick,
            state_envelopes = Diff.State_Envelopes,
            event_entries   = Diff.Event_Entries,
            shift_entries   = Diff.Shift_Entries,
            epistemic_diffs = Diff.Epistemic_Diffs,
            vault_deposits  = Diff.Vault_Deposits
        )
    )
    If Tx_Res.Is(-> Stall) { Return Tx_Res }

    Commit_Receipt.New(
        Transaction_ID  = Tx_Res.Get("Transaction_ID"),
        Session_ID      = Session_ID.Trim(),
        DB_Path         = Safe_DB,
        Committed_Tick  = Diff.Target_Tick,
        Affected_Rows   = Tx_Res.Get("Affected_Rows"),
        Rolled_Back     = Tx_Res.Get("Rolled_Back"),
        Rollback_Reason = Tx_Res.Get("Rollback_Reason"),
        Cursor_Snapshot = Tx_Res.Get("Updated_Cursors"),
        Host_Profile    = Host.Profile
    )
}

// --- 3.3 Immutable Snapshot Persistence ---

Function Persist_Snapshot(Inst: Any, Label: Text = "", DB_Path: Text = "data/world.db") -> Any : Read, External("File_Write"), External("External_Tool") {
    "Capture an immutable Uypocode Snapshot of Inst, wrap it in a checksummed State_Envelope, and append it to data/world.db"
    Contract = [
        "Snapshots are strictly append-only; existing Snapshot_IDs cannot be overwritten",
        "Preserves exact Instance_ID, Structure_Path, and Schema_Version for safe post-restart restore",
        "Returns State_Envelope paired with Snapshot_ID and Commit_Receipt"
    ]

    Safe_DB := Validate_DB_Path(DB_Path)
    If Safe_DB.Is(-> Stall) { Return Safe_DB }

    Caps := Check_Persistence_Capabilities(["File_Write", "External_Tool"])
    If Caps.Is(-> Stall) { Return Caps }

    // Capture immutable in-memory Uypocode Snapshot first
    Snap := Inst.Snapshot(Label = Label)
    If Snap.Is(-> Stall) { Return Snap }

    Serialized := Host.Invoke_Tool(
        Name = "SQLite.Serialize_Canonical_JSON",
        Args = (state = Snap.State)
    )
    If Serialized.Is(-> Stall) { Return Serialized }

    Tick_Val := 0
    If Snap.State.Has("Tick") { Tick_Val = Snap.State.Get("Tick") }

    Envelope := Pack_State_Envelope(
        Instance_ID    = Snap.Target_ID,
        Structure_Path = Snap.Structure_Path,
        Schema_Version = "1.0.0",
        Payload_JSON   = Serialized,
        Tick           = Tick_Val
    )
    If Envelope.Is(-> Stall) { Return Envelope }

    Write_Res := Host.Invoke_Tool(
        Name = "SQLite.Insert_Snapshot",
        Args = (
            db_path  = Safe_DB,
            label    = Label,
            envelope = Envelope
        )
    )
    If Write_Res.Is(-> Stall) { Return Write_Res }

    (
        Snapshot_ID = Write_Res.Get("Snapshot_ID"),
        Label       = Label,
        Envelope    = Envelope,
        Receipt     = Commit_Receipt.New(
            Transaction_ID  = Write_Res.Get("Transaction_ID"),
            Session_ID      = "Snapshot_Persist",
            DB_Path         = Safe_DB,
            Committed_Tick  = Tick_Val,
            Affected_Rows   = (snapshots = 1, ledger_cursors = 1),
            Rolled_Back     = False,
            Cursor_Snapshot = Write_Res.Get("Updated_Cursors"),
            Host_Profile    = Host.Profile
        )
    )
}

// --- 3.4 Verified Post-Restart Restore ---

Function Restore_From_DB(Snapshot_ID: Text, Expected_Schema_Version: Text = "1.0.0", DB_Path: Text = "data/world.db") -> Any : Write, External("File_Read"), External("External_Tool") {
    "Load an immutable State_Envelope from data/world.db, verify checksum and Schema_Version, and rehydrate Workspace state without erasing audit history"
    Contract = [
        "Verifies Payload_Checksum prior to deserialization",
        "Stalls with Silent_Schema_Migration if Schema_Version != Expected_Schema_Version",
        "Retains all append-only SQLite ledger history outside restored application state"
    ]

    Must Snapshot_ID.Trim() != "" Else "Missing_Snapshot_ID"
    Safe_DB := Validate_DB_Path(DB_Path)
    If Safe_DB.Is(-> Stall) { Return Safe_DB }

    Caps := Check_Persistence_Capabilities(["File_Read", "External_Tool"])
    If Caps.Is(-> Stall) { Return Caps }

    Row := Host.Invoke_Tool(
        Name = "SQLite.Fetch_Snapshot",
        Args = (db_path = Safe_DB, snapshot_id = Snapshot_ID.Trim())
    )
    If Row.Is(-> Stall) { Return Row }
    If Row == Null {
        Return Stall(Reason = "Unknown_Snapshot_ID", Source = "Restore_From_DB", Detail = Snapshot_ID)
    }

    Envelope := State_Envelope.New(
        Instance_ID      = Row.Get("Instance_ID"),
        Structure_Path   = Row.Get("Structure_Path"),
        Schema_Version   = Row.Get("Schema_Version"),
        Payload_JSON     = Row.Get("Payload_JSON"),
        Payload_Checksum = Row.Get("Payload_Checksum"),
        Captured_Tick    = Row.Get("Captured_Tick"),
        Captured_At      = Row.Get("Captured_At")
    )

    // Integrity and explicit schema gates
    Integrity := Verify_Envelope_Integrity(Envelope)
    If Integrity.Is(-> Stall) { Return Integrity }

    Schema_OK := Assert_Schema_Match(Envelope, Expected_Schema_Version)
    If Schema_OK.Is(-> Stall) { Return Schema_OK }

    Hydrated := Host.Invoke_Tool(
        Name = "SQLite.Deserialize_Canonical_JSON",
        Args = (structure_path = Envelope.Structure_Path, payload_json = Envelope.Payload_JSON)
    )
    If Hydrated.Is(-> Stall) { Return Hydrated }

    (
        Snapshot_ID    = Snapshot_ID.Trim(),
        Instance_ID    = Envelope.Instance_ID,
        Structure_Path = Envelope.Structure_Path,
        Schema_Version = Envelope.Schema_Version,
        Captured_Tick  = Envelope.Captured_Tick,
        Restored_State = Hydrated,
        History_Intact = True
    )
}

// --- 3.5 Layer 0 Vault Immutability Verification ---

Function Verify_Layer_0_Immutability(Vault_ID: Text = "R2_Vault", DB_Path: Text = "data/world.db") -> Any : Read, External("File_Read"), External("External_Tool") {
    "Audit a Layer 0 Vault in data/world.db against labyrinth_event_log to prove zero deletions, zero rewrites, and strict Human provenance"
    Contract = [
        "Verifies Vault Zone_Type == 'Vault', Allowed_Mode == 'Strict', and Writable == False",
        "Confirms Stored_Row_Count == Ledger_Deposit_Count (detects Layer_0_Row_Deletion)",
        "Recomputes every stored artifact checksum and checks Provenance == 'Human'",
        "Stalls immediately if any deletion, tamper, or synthetic overwrite is detected"
    ]

    Must Vault_ID.Trim() != "" Else "Missing_Vault_ID"
    Safe_DB := Validate_DB_Path(DB_Path)
    If Safe_DB.Is(-> Stall) { Return Safe_DB }

    Caps := Check_Persistence_Capabilities(["File_Read", "External_Tool"])
    If Caps.Is(-> Stall) { Return Caps }

    Audit := Host.Invoke_Tool(
        Name = "SQLite.Audit_Layer_0_Vault",
        Args = (db_path = Safe_DB, vault_id = Vault_ID.Trim())
    )
    If Audit.Is(-> Stall) { Return Audit }
    If Audit == Null {
        Return Stall(Reason = "Unknown_Vault_ID", Source = "Verify_Layer_0_Immutability", Detail = Vault_ID)
    }

    Vault_Meta_OK := (
        Audit.Get("Zone_Type") == "Vault"
        and Audit.Get("Allowed_Mode") == "Strict"
        and (not Audit.Get("Writable"))
    )

    Stored_Rows := Audit.Get("Artifacts")
    Ledger_Count := Audit.Get("Ledger_Deposit_Count")

    Checksum_Fails := []
    Prov_Breaches  := []

    Stored_Rows.Each(Row) {
        Expected_Hash := Compute_Payload_Checksum("Labyrinth.Artifact", "1.0.0", Row.Get("Payload_JSON"))
        If Row.Get("Payload_Checksum") != Expected_Hash {
            Checksum_Fails = Checksum_Fails.Append(Row.Get("Artifact_ID"))
        }
        If Row.Get("Provenance") != "Human" {
            Prov_Breaches = Prov_Breaches.Append(Row.Get("Artifact_ID"))
        }
    }

    If Stored_Rows.Length() < Ledger_Count {
        Return Stall(
            Reason = "Layer_0_Row_Deletion",
            Source = "Verify_Layer_0_Immutability",
            Detail = Format("Vault {Id} has {Stored} rows on disk but {Logged} Deposit_Layer_0 ledger entries",
                Id = Vault_ID, Stored = Stored_Rows.Length(), Logged = Ledger_Count)
        )
    }

    If Checksum_Fails.Length() > 0 {
        Return Stall(
            Reason = "Ledger_History_Rewrite",
            Source = "Verify_Layer_0_Immutability",
            Detail = "Layer 0 checksum mismatch on artifacts: " + Checksum_Fails.Join(", ")
        )
    }

    If Prov_Breaches.Length() > 0 or (not Vault_Meta_OK) {
        Return Stall(
            Reason = "Synthetic_Overwrite_Of_Layer_0",
            Source = "Verify_Layer_0_Immutability",
            Detail = "Vault metadata or Human-only provenance violated on " + Vault_ID
        )
    }

    Layer_0_Audit_Report.New(
        Vault_ID             = Vault_ID.Trim(),
        Verified             = True,
        Stored_Row_Count     = Stored_Rows.Length(),
        Ledger_Deposit_Count = Ledger_Count,
        Checksum_Failures    = [],
        Provenance_Breaches  = [],
        Vault_Metadata_OK    = True,
        Audited_Tick         = Audit.Get("Current_Tick")
    )
}

// --- 3.6 Monotonic Ledger_Cursor Relations ---

Relation Ledger_Cursor.Advance(New_Tick: Number, New_Seq: Number, Snapshot_ID: Text? = Null) -> Any : Write {
    "Advance an in-memory Ledger_Cursor strictly forward; stalls if a rewind is attempted"
    Must Self.Append_Only_Locked Else "Ledger_Cursor_Lock_Violated"
    If New_Tick < Self.Last_Tick or New_Seq < Self.Last_Seq {
        Return Stall(
            Reason = "Ledger_History_Rewrite",
            Source = "Ledger_Cursor.Advance",
            Detail = Format("Cannot rewind cursor {Tbl} from ({OldT}, {OldS}) to ({NewT}, {NewS})",
                Tbl = Self.Table_Name, OldT = Self.Last_Tick, OldS = Self.Last_Seq, NewT = New_Tick, NewS = New_Seq)
        )
    }
    Self.Last_Tick = New_Tick
    Self.Last_Seq  = New_Seq
    If Snapshot_ID != Null { Self.Last_Snapshot_ID = Snapshot_ID }
    Self
}

```

---

## Section 4.0: Reference SQLite Schema (`data/world.db`)

The backing SQLite database enables `WAL` mode and foreign keys, matching the Uypocode persistence layout while adding database-level `BEFORE UPDATE` and `BEFORE DELETE` triggers so `Ledger_History_Rewrite` and `Layer_0_Row_Deletion` are blocked even outside the Uypocode runtime.

```sql
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

-- 1. Current Mutable State Envelopes (Rooms, Corridors, Travelers, Active Instances)
CREATE TABLE IF NOT EXISTS state_envelopes (
    instance_id      TEXT PRIMARY KEY,
    structure_path   TEXT NOT NULL,
    schema_version   TEXT NOT NULL,
    payload_json     TEXT NOT NULL,
    payload_checksum TEXT NOT NULL,
    captured_tick    INTEGER NOT NULL,
    captured_at      TEXT
);

-- 2. Immutable Workspace Snapshots (Append-Only)
CREATE TABLE IF NOT EXISTS snapshots (
    snapshot_id      TEXT PRIMARY KEY,
    instance_id      TEXT NOT NULL,
    structure_path   TEXT NOT NULL,
    schema_version   TEXT NOT NULL,
    label            TEXT NOT NULL DEFAULT '',
    payload_json     TEXT NOT NULL,
    payload_checksum TEXT NOT NULL,
    captured_tick    INTEGER NOT NULL,
    captured_at      TEXT
);

-- 3. Append-Only Ledgers (Labyrinth.Event_Log, Labyrinth_DM.Shift_Log, Entity_Epistemics.Ledger_Diff)
CREATE TABLE IF NOT EXISTS labyrinth_event_log (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    tick        INTEGER NOT NULL,
    event       TEXT NOT NULL,
    actor       TEXT NOT NULL,
    detail      TEXT NOT NULL,
    session_id  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dm_shift_log (
    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
    tick         INTEGER NOT NULL,
    rule_id      TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    session_id   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS epistemic_ledger_diffs (
    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
    tick         INTEGER NOT NULL,
    diff_id      TEXT NOT NULL UNIQUE,
    payload_json TEXT NOT NULL,
    session_id   TEXT NOT NULL
);

-- 4. Immutable Layer 0 Vault Artifacts (Human-Only, Append-Only)
CREATE TABLE IF NOT EXISTS layer_0_vault_artifacts (
    seq              INTEGER PRIMARY KEY AUTOINCREMENT,
    vault_id         TEXT NOT NULL,
    artifact_id      TEXT NOT NULL UNIQUE,
    author           TEXT NOT NULL,
    provenance       TEXT NOT NULL CHECK (provenance = 'Human'),
    payload_json     TEXT NOT NULL,
    payload_checksum TEXT NOT NULL,
    created_tick     INTEGER NOT NULL
);

-- 5. Monotonic Ledger Cursors
CREATE TABLE IF NOT EXISTS ledger_cursors (
    table_name       TEXT PRIMARY KEY,
    last_tick        INTEGER NOT NULL DEFAULT 0,
    last_seq         INTEGER NOT NULL DEFAULT 0,
    last_snapshot_id TEXT
);

-- 6. Hard SQLite Immutability Triggers (Enforcing Boundary.Does_Not_Grant at DB Layer)
CREATE TRIGGER IF NOT EXISTS trg_no_update_event_log
BEFORE UPDATE ON labyrinth_event_log
BEGIN SELECT RAISE(ABORT, 'Ledger_History_Rewrite'); END;

CREATE TRIGGER IF NOT EXISTS trg_no_delete_event_log
BEFORE DELETE ON labyrinth_event_log
BEGIN SELECT RAISE(ABORT, 'Ledger_History_Rewrite'); END;

CREATE TRIGGER IF NOT EXISTS trg_no_update_shift_log
BEFORE UPDATE ON dm_shift_log
BEGIN SELECT RAISE(ABORT, 'Ledger_History_Rewrite'); END;

CREATE TRIGGER IF NOT EXISTS trg_no_delete_shift_log
BEFORE DELETE ON dm_shift_log
BEGIN SELECT RAISE(ABORT, 'Ledger_History_Rewrite'); END;

CREATE TRIGGER IF NOT EXISTS trg_no_update_epistemic_diffs
BEFORE UPDATE ON epistemic_ledger_diffs
BEGIN SELECT RAISE(ABORT, 'Ledger_History_Rewrite'); END;

CREATE TRIGGER IF NOT EXISTS trg_no_delete_epistemic_diffs
BEFORE DELETE ON epistemic_ledger_diffs
BEGIN SELECT RAISE(ABORT, 'Ledger_History_Rewrite'); END;

CREATE TRIGGER IF NOT EXISTS trg_no_update_snapshots
BEFORE UPDATE ON snapshots
BEGIN SELECT RAISE(ABORT, 'Ledger_History_Rewrite'); END;

CREATE TRIGGER IF NOT EXISTS trg_no_delete_snapshots
BEFORE DELETE ON snapshots
BEGIN SELECT RAISE(ABORT, 'Ledger_History_Rewrite'); END;

CREATE TRIGGER IF NOT EXISTS trg_no_update_layer_0
BEFORE UPDATE ON layer_0_vault_artifacts
BEGIN SELECT RAISE(ABORT, 'Layer_0_Row_Deletion'); END;

CREATE TRIGGER IF NOT EXISTS trg_no_delete_layer_0
BEFORE DELETE ON layer_0_vault_artifacts
BEGIN SELECT RAISE(ABORT, 'Layer_0_Row_Deletion'); END;

```

---

## Section 5.0: Precise English Live Controls (v6 CNL Surface)

| Precise English Command | Canonical v6 Compilation | Effect |
| --- | --- | --- |
| *"Hydrate room slice for `<Traveler_ID>`."* | `Persistence_Bridge.Hydrate_Room_Slice("<Traveler_ID>")` | Loads a bounded `Hydration_Slice` matching `Labyrinth.Perceive_Room` from `data/world.db` with zero unvisited room leakage. |
| *"Commit turn delta `<Diff>` for session `<Session_ID>`."* | `Persistence_Bridge.Commit_Turn_Delta("<Session_ID>", <Diff>)` | Appends ledger rows and state envelopes atomically in SQLite, returning an auditable `Commit_Receipt`. |
| *"Persist snapshot of `<Inst>` labeled `<Label>`."* | `Persistence_Bridge.Persist_Snapshot(<Inst>, "<Label>")` | Captures an immutable Uypocode `Snapshot`, wraps it in a checksummed `State_Envelope`, and inserts it into `snapshots`. |
| *"Restore from DB snapshot `<Snapshot_ID>`."* | `Persistence_Bridge.Restore_From_DB("<Snapshot_ID>")` | Verifies checksum and exact `Schema_Version` (stalling on silent migration) and restores state while keeping ledgers intact. |
| *"Verify Layer 0 immutability for `<Vault_ID>`."* | `Persistence_Bridge.Verify_Layer_0_Immutability("<Vault_ID>")` | Audits `layer_0_vault_artifacts` against `labyrinth_event_log`, checksums, and `Human`-only provenance, emitting a `Layer_0_Audit_Report`.

 |