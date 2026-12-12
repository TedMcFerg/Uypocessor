Uypocode Computer Basics Dictionary — Specification v1.0 (Uypocode v6.0)Section 0.0: Module Header, Exports & Epistemic BoundaryComputer_Basics has zero dictionary dependencies (Depends = []) so any domain dictionary can import it directly. Per v6 capability rules, loading this module never requires all listed Host capabilities to be active at once—pure structures (Queue, Stack, File_Path transforms, JSON, bitwise math) work everywhere, while external operations stall cleanly with Missing_Capability if the Host omits their specific token.Code snippetDictionary Computer_Basics {
    "Foundational computer functionality missing from the Uypocode v6.0 Master Dictionary: filesystem I/O, binary/JSON encoding, structured time, networking, allowlisted processes, bitwise/collection utilities, and core computer data structures"
    Version  = "1.0.0"
    Language = "6.0"
    Mode     = Strict
    Depends  = []
    Requires = ["File_Read", "File_Write", "Network", "Clock", "Random", "External_Tool"]
    Exports  = [
        // 1. Filesystem & Paths
        File_Path, File_Stat, Dir_Entry,

        // 2. Binary, Encoding, Hashing & Serialization
        Byte_Buffer, Hash_Digest,
        JSON_Parse, JSON_Stringify, Base64_Encode, Base64_Decode,
        Hex_Encode, Hex_Decode, SHA256_Text,

        // 3. Structured Time, Durations & Timers
        Timestamp, Duration, Timer,
        Now_UTC, Sleep_Ms,

        // 4. Networking & HTTP
        URL, HTTP_Request, HTTP_Response,
        Parse_URL, HTTP_Get, HTTP_Post_JSON,

        // 5. Processes, Environment & System Info
        Process_Spec, Process_Result, System_Info,
        Get_Env, Get_System_Info,

        // 6. Core Data Structures & Deterministic/Random Utilities
        Queue, Stack, Unique_Set, PRNG_Stream,
        Bit_And, Bit_Or, Bit_Xor, Bit_Not, Bit_Shift_Left, Bit_Shift_Right,
        Clamp, Sqrt, Log_Natural, Range, Sort_List, Unique_List,
        Random_Int, Random_Choice, Generate_UUID
    ]

    Boundary {
        Models = "Standard computer primitives: sandboxed file/directory access, byte buffers, text/JSON/Base64/SHA-256 transforms, structured timestamps and timers, HTTP client requests, allowlisted subprocess execution, bitwise operations, and FIFO/LIFO/set containers"
        Does_Not_Grant = [
            "Raw_Memory_Pointers",
            "Kernel_Privilege_Escalation",
            "Unbounded_Shell_Execution",
            "Arbitrary_Filesystem_Escape",
            "Implicit_Network_Access",
            "Cryptographic_Security_Guarantee"
        ]
    }
}
Section 1.0: Filesystem & Path OperationsSeparates pure path manipulation (safe anywhere, no Host capability needed) from capability-gated I/O (File_Read / File_Write). Method names intentionally avoid reserved Core operations such as .Copy() and .Delete().Code snippetStructure File_Path : Read_Only {
    "Normalized filesystem path value; pure path operations never touch the Host disk"
    Raw_Path  : Text
    Separator : Text = "/"
}

Structure File_Stat : Read_Only {
    "Metadata snapshot of a filesystem entry"
    Path        : Text
    Kind        : Text          // "File" | "Directory" | "Symlink" | "Other"
    Size_Bytes  : Number
    Read_Only   : Boolean = False
    Modified_At : Text?   = Null
}

Structure Dir_Entry : Read_Only {
    "Single entry returned by directory listing"
    Name : Text
    Path : Text
    Kind : Text                 // "File" | "Directory" | "Symlink" | "Other"
}

// --- Pure Path Relations ---

Relation File_Path.Join(Segment: Text) -> File_Path {
    "Append a path segment without performing disk I/O"
    Contract = ["Reject empty segments or null bytes"]
    Must Segment.Length() > 0 Else "Empty_Path_Segment"
    Base := Self.Raw_Path
    Joined := If Base.Ends_With(Self.Separator) { Base + Segment } Else { Base + Self.Separator + Segment }
    File_Path.New(Raw_Path = Joined, Separator = Self.Separator)
}

Relation File_Path.Basename() -> Text {
    "Return the final path component"
    Parts := Self.Raw_Path.Split(Self.Separator)
    Parts.At(Parts.Length() - 1)
}

Relation File_Path.Extension() -> Text {
    "Return the trailing file extension (without dot) or empty Text if none"
    Name := Self.Basename()
    Parts := Name.Split(".")
    If Parts.Length() <= 1 { "" } Else { Parts.At(Parts.Length() - 1) }
}

// --- Capability-Gated Disk Relations ---

Relation File_Path.Exists() -> Boolean : External("File_Read") {
    "Check whether the target path exists on the Host filesystem"
    Host.Invoke_Tool("FS.Exists", (Path = Self.Raw_Path))
}

Relation File_Path.Stat() -> File_Stat : External("File_Read") {
    "Retrieve size, kind, and modification timestamp for a path; stalls with File_Not_Found if missing"
    Host.Invoke_Tool("FS.Stat", (Path = Self.Raw_Path))
}

Relation File_Path.Read_Text(Encoding: Text = "UTF-8") -> Text : External("File_Read") {
    "Read full file contents as Text; stalls on File_Not_Found, Permission_Denied, or Decode_Error"
    Contract = ["Must respect Host sandbox root; never follow escaping paths"]
    Host.Invoke_Tool("FS.Read_Text", (Path = Self.Raw_Path, Encoding = Encoding))
}

Relation File_Path.Read_Bytes() -> Byte_Buffer : External("File_Read") {
    "Read raw binary contents into an immutable Byte_Buffer"
    Host.Invoke_Tool("FS.Read_Bytes", (Path = Self.Raw_Path))
}

Relation File_Path.Write_Text(Content: Text, Encoding: Text = "UTF-8", Overwrite: Boolean = True) -> Number : External("File_Write") {
    "Write Text to disk and return bytes written; stalls with File_Exists if Overwrite is False and target exists"
    Contract = [
        "Forbidden inside Workspace Transaction { ... } blocks",
        "Yields Effect_Outcome_Unknown on interrupted write and never auto-retries"
    ]
    Host.Invoke_Tool("FS.Write_Text", (Path = Self.Raw_Path, Content = Content, Encoding = Encoding, Overwrite = Overwrite))
}

Relation File_Path.Append_Text(Content: Text, Encoding: Text = "UTF-8") -> Number : External("File_Write") {
    "Append Text to the end of a file (creating it if absent) and return bytes written"
    Host.Invoke_Tool("FS.Append_Text", (Path = Self.Raw_Path, Content = Content, Encoding = Encoding))
}

Relation File_Path.Write_Bytes(Data: Byte_Buffer, Overwrite: Boolean = True) -> Number : External("File_Write") {
    "Write a Byte_Buffer to disk and return bytes written"
    Host.Invoke_Tool("FS.Write_Bytes", (Path = Self.Raw_Path, Hex_Data = Data.Hex_Data, Overwrite = Overwrite))
}

Relation File_Path.List_Entries() -> List<Dir_Entry> : External("File_Read") {
    "List immediate entries in a directory sorted lexicographically by Name"
    Host.Invoke_Tool("FS.List_Dir", (Path = Self.Raw_Path))
}

Relation File_Path.Make_Dir(Recursive: Boolean = True) -> Boolean : External("File_Write") {
    "Create directory at Self.Raw_Path; returns True if created, False if already present"
    Host.Invoke_Tool("FS.Make_Dir", (Path = Self.Raw_Path, Recursive = Recursive))
}

Relation File_Path.Copy_To(Destination: File_Path, Overwrite: Boolean = False) -> File_Path : External("File_Read", "File_Write") {
    "Copy file on disk to Destination without shadowing reserved Core .Copy()"
    Host.Invoke_Tool("FS.Copy_File", (Source = Self.Raw_Path, Dest = Destination.Raw_Path, Overwrite = Overwrite))
}

Relation File_Path.Move_To(Destination: File_Path, Overwrite: Boolean = False) -> File_Path : External("File_Write") {
    "Move or rename a file or directory on disk"
    Host.Invoke_Tool("FS.Move_File", (Source = Self.Raw_Path, Dest = Destination.Raw_Path, Overwrite = Overwrite))
}

Relation File_Path.Remove_File() -> Boolean : External("File_Write") {
    "Remove a file from disk without shadowing reserved Core .Delete(); stalls if path is a non-empty directory"
    Host.Invoke_Tool("FS.Remove_File", (Path = Self.Raw_Path))
}
Section 2.0: Binary Data, Encoding, Hashing & SerializationBecause Master v6.0 only provides UTF-8 Text, binary payloads are represented as immutable hex-backed Byte_Buffer objects alongside pure JSON, Base64, Hex, and SHA-256 functions.Code snippetStructure Byte_Buffer : Read_Only {
    "Immutable binary payload stored canonically as lowercase hexadecimal for deterministic inspection and SQLite persistence"
    Hex_Data   : Text   = ""
    Byte_Count : Number = 0
}

Structure Hash_Digest : Read_Only {
    "Immutable cryptographic or integrity digest output"
    Algorithm : Text              // "SHA-256"
    Hex_Value : Text
}

Relation Byte_Buffer.Slice_Bytes(Start: Number, End: Number) -> Byte_Buffer {
    "Return a sub-buffer over byte range [Start, End); stalls with Index_Out_Of_Bounds on invalid bounds"
    Must Start >= 0 and End >= Start and End <= Self.Byte_Count Else "Index_Out_Of_Bounds"
    Sub_Hex := Self.Hex_Data.Slice(Start * 2, End * 2)
    Byte_Buffer.New(Hex_Data = Sub_Hex, Byte_Count = End - Start)
}

Relation Byte_Buffer.Concat_Bytes(Other: Byte_Buffer) -> Byte_Buffer {
    "Return a new Byte_Buffer concatenating Self and Other"
    Byte_Buffer.New(
        Hex_Data   = Self.Hex_Data + Other.Hex_Data,
        Byte_Count = Self.Byte_Count + Other.Byte_Count
    )
}

Relation Byte_Buffer.Decode_UTF8() -> Text {
    "Decode bytes as strict UTF-8 Text; stalls with Invalid_UTF8 on malformed byte sequences"
    Contract = ["Deterministic pure decoding via Host runtime codec"]
    Host.Invoke_Tool("Codec.UTF8_Decode", (Hex_Data = Self.Hex_Data))
}

Function JSON_Parse(Source: Text) -> Any {
    "Parse strict RFC 8259 JSON into Uypocode Record, List, Text, Number, Boolean, or Null; stalls with JSON_Parse_Error on invalid input"
    Contract = ["Pure value transform; never executes embedded code or instantiates Structures"]
    Host.Invoke_Tool("Codec.JSON_Parse", (Source = Source))
}

Function JSON_Stringify(Value: Any, Pretty: Boolean = False) -> Text {
    "Serialize Uypocode values into canonical JSON text; stalls with Non_Serializable on Logic, Callable, or Reference"
    Host.Invoke_Tool("Codec.JSON_Stringify", (Value = Value, Pretty = Pretty))
}

Function Base64_Encode(Data: Byte_Buffer) -> Text {
    "Encode a Byte_Buffer into standard RFC 4648 Base64 Text"
    Host.Invoke_Tool("Codec.Base64_Encode", (Hex_Data = Data.Hex_Data))
}

Function Base64_Decode(Encoded: Text) -> Byte_Buffer {
    "Decode Base64 Text into a Byte_Buffer; stalls with Invalid_Base64 on malformed input"
    Host.Invoke_Tool("Codec.Base64_Decode", (Encoded = Encoded))
}

Function Hex_Encode(Source: Text) -> Byte_Buffer {
    "Encode UTF-8 Text into a canonical Byte_Buffer"
    Host.Invoke_Tool("Codec.UTF8_Encode", (Source = Source))
}

Function Hex_Decode(Hex_Text: Text) -> Byte_Buffer {
    "Construct a validated Byte_Buffer from a hexadecimal string; stalls with Invalid_Hex if odd length or non-hex"
    Must (Hex_Text.Length() % 2) == 0 Else "Invalid_Hex"
    Byte_Buffer.New(Hex_Data = Hex_Text.Lower(), Byte_Count = Hex_Text.Length() / 2)
}

Function SHA256_Text(Source: Text) -> Hash_Digest {
    "Compute deterministic SHA-256 digest of UTF-8 Text (integrity checks only; not a full crypto suite)"
    Host.Invoke_Tool("Codec.SHA256", (Source = Source))
}
Section 3.0: Structured Time, Durations & TimersUpgrades Host.Now() from an opaque string into structured timestamps, monotonic durations, and bounded waits.Code snippetStructure Duration : Read_Only {
    "Immutable signed time span measured in milliseconds"
    Milliseconds : Number = 0
}

Structure Timestamp : Read_Only {
    "Immutable UTC point-in-time represented in both epoch milliseconds and ISO-8601 text"
    Epoch_Ms : Number
    ISO_8601 : Text
}

Structure Timer {
    "Mutable elapsed-time stopwatch driven by Host Clock"
    Label      : Text    = ""
    Started_Ms : Number? = Null
    Elapsed_Ms : Number  = 0
    Running    : Boolean = False
}

// --- Pure Time Math ---

Relation Duration.To_Seconds() -> Number {
    "Convert Duration to fractional seconds"
    Self.Milliseconds / 1000
}

Relation Timestamp.Add_Duration(Span: Duration) -> Timestamp {
    "Shift Timestamp forward or backward by Span"
    New_Epoch := Self.Epoch_Ms + Span.Milliseconds
    Host.Invoke_Tool("Time.Format_Epoch", (Epoch_Ms = New_Epoch))
}

Relation Timestamp.Elapsed_Since(Earlier: Timestamp) -> Duration {
    "Compute Duration from Earlier to Self"
    Duration.New(Milliseconds = Self.Epoch_Ms - Earlier.Epoch_Ms)
}

// --- Clock-Gated Operations ---

Function Now_UTC() -> Timestamp : External("Clock") {
    "Capture current UTC Timestamp from the Host clock"
    Host.Invoke_Tool("Time.Now_UTC", ())
}

Function Sleep_Ms(Milliseconds: Number) -> Null : External("Clock") {
    "Pause execution for a bounded non-negative duration (capped by Host policy; stalls on Negative_Duration or Sleep_Cap_Exceeded)"
    Must Milliseconds >= 0 Else "Negative_Duration"
    Host.Invoke_Tool("Time.Sleep_Ms", (Milliseconds = Milliseconds))
}

Relation Timer.Start() -> Timer : Write, External("Clock") {
    "Start or resume the timer using the Host clock"
    If not Self.Running {
        Now := Now_UTC()
        Self.Started_Ms = Now.Epoch_Ms
        Self.Running = True
    }
    Self
}

Relation Timer.Stop() -> Duration : Write, External("Clock") {
    "Stop the timer, accumulate elapsed time, and return total Duration"
    If Self.Running {
        Now := Now_UTC()
        Self.Elapsed_Ms = Self.Elapsed_Ms + (Now.Epoch_Ms - Self.Started_Ms)
        Self.Started_Ms = Null
        Self.Running = False
    }
    Duration.New(Milliseconds = Self.Elapsed_Ms)
}
Section 4.0: Networking & HTTP ClientProvides structured URL handling and timeout-bounded HTTP requests gated by External("Network"), honoring v6's strict rule against auto-retrying uncertain external side effects.Code snippetStructure URL : Read_Only {
    "Parsed immutable Uniform Resource Locator"
    Scheme : Text               // "http" | "https"
    Host   : Text
    Port   : Number? = Null
    Path   : Text    = "/"
    Query  : Record  = ()
}

Structure HTTP_Request : Read_Only {
    "Immutable outbound HTTP request specification"
    Method     : Text           // "GET" | "POST" | "PUT" | "PATCH" | "DELETE" | "HEAD"
    Target_URL : Text
    Headers    : Record = ()
    Body       : Text?  = Null
    Timeout_Ms : Number = 10000
}

Structure HTTP_Response : Read_Only {
    "Immutable HTTP response returned by Host network layer"
    Status_Code : Number
    Headers     : Record = ()
    Body_Text   : Text   = ""
    Elapsed_Ms  : Number = 0
}

Function Parse_URL(Raw: Text) -> URL {
    "Parse a URL string into structured components; stalls with Invalid_URL on malformed input"
    Host.Invoke_Tool("Net.Parse_URL", (Raw = Raw))
}

Relation HTTP_Request.Send() -> HTTP_Response : External("Network") {
    "Execute HTTP request through Host network stack; yields Effect_Outcome_Unknown on timeout/reset and never auto-retries"
    Contract = [
        "Timeout_Ms must be strictly positive",
        "Must honor Host domain allowlist/denylist",
        "Forbidden inside Workspace Transaction { ... } blocks"
    ]
    Must Self.Timeout_Ms > 0 Else "Invalid_Timeout"
    Host.Invoke_Tool("Net.HTTP_Send", (
        Method     = Self.Method,
        Target_URL = Self.Target_URL,
        Headers    = Self.Headers,
        Body       = Self.Body,
        Timeout_Ms = Self.Timeout_Ms
    ))
}

Function HTTP_Get(Target_URL: Text, Headers: Record = (), Timeout_Ms: Number = 10000) -> HTTP_Response : External("Network") {
    "Convenience wrapper for a bounded HTTP GET request"
    Req := HTTP_Request.New(Method = "GET", Target_URL = Target_URL, Headers = Headers, Timeout_Ms = Timeout_Ms)
    Req.Send()
}

Function HTTP_Post_JSON(Target_URL: Text, Payload: Any, Headers: Record = (), Timeout_Ms: Number = 10000) -> HTTP_Response : External("Network") {
    "Serialize Payload to JSON and dispatch a bounded HTTP POST request"
    Encoded := JSON_Stringify(Value = Payload, Pretty = False)
    Merged_Headers := Headers.Merge((Content_Type = "application/json"))
    Req := HTTP_Request.New(
        Method     = "POST",
        Target_URL = Target_URL,
        Headers    = Merged_Headers,
        Body       = Encoded,
        Timeout_Ms = Timeout_Ms
    )
    Req.Send()
}
Section 5.0: Processes, Environment & System InfoModels subprocess invocation using explicit argument arrays (Args: List<Text>) rather than raw shell strings so shell injection is excluded by construction, enforcing Boundary.Does_Not_Grant = ["Unbounded_Shell_Execution"].Code snippetStructure Process_Spec : Read_Only {
    "Allowlisted subprocess specification (explicit argv array; no shell interpolation)"
    Program     : Text
    Args        : List<Text> = []
    Working_Dir : Text?      = Null
    Env_Patch   : Record     = ()
    Stdin_Text  : Text?      = Null
    Timeout_Ms  : Number     = 30000
}

Structure Process_Result : Read_Only {
    "Completed subprocess output envelope"
    Exit_Code  : Number
    Stdout     : Text   = ""
    Stderr     : Text   = ""
    Timed_Out  : Boolean = False
    Elapsed_Ms : Number = 0
}

Structure System_Info : Read_Only {
    "Read-only snapshot of Host OS and compute environment"
    OS_Name      : Text         // "Windows" | "Linux" | "macOS" | "Unknown"
    Architecture : Text         // e.g., "x86_64", "arm64"
    CPU_Count    : Number
    Working_Dir  : Text
}

Relation Process_Spec.Execute() -> Process_Result : External("External_Tool") {
    "Run an allowlisted executable without shell expansion; stalls with Command_Denied if Program is not on Host allowlist"
    Contract = [
        "Never invoke via shell=True",
        "Yields Effect_Outcome_Unknown if process state cannot be verified after timeout"
    ]
    Must Self.Program.Length() > 0 Else "Empty_Program"
    Must Self.Timeout_Ms > 0 Else "Invalid_Timeout"
    Host.Invoke_Tool("Proc.Run", (
        Program     = Self.Program,
        Args        = Self.Args,
        Working_Dir = Self.Working_Dir,
        Env_Patch   = Self.Env_Patch,
        Stdin_Text  = Self.Stdin_Text,
        Timeout_Ms  = Self.Timeout_Ms
    ))
}

Function Get_Env(Key: Text, Default: Text? = Null) -> Text? : External("External_Tool") {
    "Read an allowlisted environment variable from the Host, returning Default if absent"
    Contract = ["Host must filter sensitive secret keys unless explicitly authorized"]
    Host.Invoke_Tool("Sys.Get_Env", (Key = Key, Default = Default))
}

Function Get_System_Info() -> System_Info : External("External_Tool") {
    "Query basic Host OS, CPU count, architecture, and current working directory"
    Host.Invoke_Tool("Sys.Info", ())
}
Section 6.0: Core Data Structures, Bitwise Ops & UtilitiesFills the everyday algorithmic gaps in Master v6.0: mutable Queue (FIFO), Stack (LIFO), Unique_Set, deterministic seeded PRNG_Stream, bitwise integer arithmetic, sorting, ranges, and UUIDs.Code snippet// --- Stateful Containers ---

Structure Queue {
    "First-in, first-out (FIFO) container with optional capacity bound"
    Items    : List<Any> = []
    Max_Size : Number?   = Null
}

Relation Queue.Enqueue(Item: Any) -> Queue : Write {
    "Append Item to back of queue; stalls with Queue_Full if Max_Size is reached"
    If Self.Max_Size != Null {
        Must Self.Items.Length() < Self.Max_Size Else "Queue_Full"
    }
    Self.Items = Self.Items.Append(Item)
    Self
}

Relation Queue.Dequeue() -> Any : Write {
    "Remove and return front item; stalls with Queue_Empty if empty"
    Must not Self.Items.Is_Empty() Else "Queue_Empty"
    Head := Self.Items.At(0)
    Self.Items = Self.Items.Slice(1, Self.Items.Length())
    Head
}

Relation Queue.Peek() -> Any : Read {
    "Inspect front item without removing it; stalls with Queue_Empty if empty"
    Must not Self.Items.Is_Empty() Else "Queue_Empty"
    Self.Items.At(0)
}

Structure Stack {
    "Last-in, first-out (LIFO) container with optional depth bound"
    Items     : List<Any> = []
    Max_Depth : Number?   = Null
}

Relation Stack.Push(Item: Any) -> Stack : Write {
    "Push Item onto top of stack; stalls with Stack_Overflow if Max_Depth is reached"
    If Self.Max_Depth != Null {
        Must Self.Items.Length() < Self.Max_Depth Else "Stack_Overflow"
    }
    Self.Items = Self.Items.Append(Item)
    Self
}

Relation Stack.Pop() -> Any : Write {
    "Remove and return top item; stalls with Stack_Empty if empty"
    Must not Self.Items.Is_Empty() Else "Stack_Empty"
    Top_Idx := Self.Items.Length() - 1
    Top := Self.Items.At(Top_Idx)
    Self.Items = Self.Items.Slice(0, Top_Idx)
    Top
}

Relation Stack.Peek() -> Any : Read {
    "Inspect top item without removing it; stalls with Stack_Empty if empty"
    Must not Self.Items.Is_Empty() Else "Stack_Empty"
    Self.Items.At(Self.Items.Length() - 1)
}

Structure Unique_Set {
    "Value-equality deduplicated collection"
    Elements : List<Any> = []
}

Relation Unique_Set.Insert(Item: Any) -> Boolean : Write {
    "Insert Item if not already present; returns True if added, False if already contained"
    If Self.Elements.Contains(Item) { Return False }
    Self.Elements = Self.Elements.Append(Item)
    True
}

Relation Unique_Set.Remove_Item(Item: Any) -> Boolean : Write {
    "Remove Item if present; returns True if removed"
    If not Self.Elements.Contains(Item) { Return False }
    Next := []
    Self.Elements.Each(El) {
        If El != Item { Next = Next.Append(El) }
    }
    Self.Elements = Next
    True
}

// --- Seeded Deterministic PRNG (Pure/Write, No Host "Random" Required) ---

Structure PRNG_Stream {
    "Deterministic linear-congruential pseudo-random generator for reproducible runs"
    Seed  : Number = 1
    State : Number = 1
}

Relation PRNG_Stream.Next_Float() -> Number : Write {
    "Advance internal state deterministically and return a Number in [0.0, 1.0)"
    Self.State = ((Self.State * 1664525) + 1013904223) % 4294967296
    Self.State / 4294967296
}

Relation PRNG_Stream.Next_Int(Min: Number, Max: Number) -> Number : Write {
    "Return deterministic integer in inclusive range [Min, Max]"
    Must Min <= Max Else "Invalid_Range"
    Span := (Max - Min) + 1
    Min + (Self.Next_Float() * Span).Floor()
}

// --- Pure Bitwise, Math & Collection Functions ---

Function Bit_And(A: Number, B: Number) -> Number {
    "32-bit integer bitwise AND; stalls with Non_Integer on fractional inputs"
    Must A == A.Floor() and B == B.Floor() Else "Non_Integer"
    Host.Invoke_Tool("Math.Bit_And", (A = A, B = B))
}

Function Bit_Or(A: Number, B: Number) -> Number {
    "32-bit integer bitwise OR"
    Must A == A.Floor() and B == B.Floor() Else "Non_Integer"
    Host.Invoke_Tool("Math.Bit_Or", (A = A, B = B))
}

Function Bit_Xor(A: Number, B: Number) -> Number {
    "32-bit integer bitwise XOR"
    Must A == A.Floor() and B == B.Floor() Else "Non_Integer"
    Host.Invoke_Tool("Math.Bit_Xor", (A = A, B = B))
}

Function Bit_Not(A: Number) -> Number {
    "32-bit integer bitwise NOT"
    Must A == A.Floor() Else "Non_Integer"
    Host.Invoke_Tool("Math.Bit_Not", (A = A))
}

Function Bit_Shift_Left(A: Number, Bits: Number) -> Number {
    "Shift integer A left by Bits positions (0..31)"
    Must A == A.Floor() and Bits >= 0 and Bits <= 31 Else "Invalid_Shift"
    Host.Invoke_Tool("Math.Bit_Shift_Left", (A = A, Bits = Bits))
}

Function Bit_Shift_Right(A: Number, Bits: Number) -> Number {
    "Logical right shift of integer A by Bits positions (0..31)"
    Must A == A.Floor() and Bits >= 0 and Bits <= 31 Else "Invalid_Shift"
    Host.Invoke_Tool("Math.Bit_Shift_Right", (A = A, Bits = Bits))
}

Function Clamp(Val: Number, Low: Number, High: Number) -> Number {
    "Bound Val to inclusive range [Low, High]"
    Must Low <= High Else "Invalid_Range"
    If Val < Low { Low } Else If Val > High { High } Else { Val }
}

Function Sqrt(Val: Number) -> Number {
    "Square root of non-negative Number; stalls with Domain_Error on negative inputs"
    Must Val >= 0 Else "Domain_Error"
    Val.Pow(0.5)
}

Function Log_Natural(Val: Number) -> Number {
    "Natural logarithm of strictly positive Number; stalls with Domain_Error if Val <= 0"
    Must Val > 0 Else "Domain_Error"
    Host.Invoke_Tool("Math.Ln", (Val = Val))
}

Function Range(Start: Number, Stop: Number, Step: Number = 1) -> List<Number> {
    "Generate arithmetic sequence from Start (inclusive) to Stop (exclusive)"
    Must Step != 0 Else "Zero_Step"
    Out := []
    Cur := Start
    While (Step > 0 and Cur < Stop) or (Step < 0 and Cur > Stop) {
        Out = Out.Append(Cur)
        Cur = Cur + Step
    }
    Out
}

Function Sort_List(Items: List<Any>, Descending: Boolean = False) -> List<Any> {
    "Return a new sorted List of homogeneous comparable items (Number or Text); stalls with Type_Mismatch on mixed types"
    Host.Invoke_Tool("Coll.Sort", (Items = Items, Descending = Descending))
}

Function Unique_List(Items: List<Any>) -> List<Any> {
    "Return a new List preserving first-occurrence order with duplicates removed"
    Seen := []
    Items.Each(El) {
        If not Seen.Contains(El) { Seen = Seen.Append(El) }
    }
    Seen
}

// --- Host-Randomness Convenience Functions ---

Function Random_Int(Min: Number, Max: Number) -> Number : External("Random") {
    "Return a nondeterministic integer in inclusive range [Min, Max]"
    Must Min <= Max Else "Invalid_Range"
    Span := (Max - Min) + 1
    Min + (Host.Random() * Span).Floor()
}

Function Random_Choice(Items: List<Any>) -> Any : External("Random") {
    "Select a nondeterministic element from a non-empty List; stalls with Empty_List if empty"
    Must not Items.Is_Empty() Else "Empty_List"
    Idx := Random_Int(Min = 0, Max = Items.Length() - 1)
    Items.At(Idx)
}

Function Generate_UUID() -> Text : External("Random") {
    "Generate an RFC 4122 version-4 UUID string from Host randomness"
    Host.Invoke_Tool("Rand.UUID4", ())
}
Section 7.0: Precise English Surface (CNL Forms)These controlled English patterns compile deterministically into Computer_Basics calls without generating a Semantic_Proposal:Precise English FormCanonical v6 Compilation"Read text from file <Path>."File_Path.New(Raw_Path = "<Path>").Read_Text()"Write <Text> to file <Path>."File_Path.New(Raw_Path = "<Path>").Write_Text(Content = <Text>)"List entries in directory <Path>."File_Path.New(Raw_Path = "<Path>").List_Entries()"Parse JSON <Text>." / "Format <Val> as JSON."JSON_Parse(Source = <Text>) / JSON_Stringify(Value = <Val>)"Get current UTC time." / "Wait <N> milliseconds."Now_UTC() / Sleep_Ms(Milliseconds = <N>)"Send HTTP GET to <URL>."HTTP_Get(Target_URL = "<URL>")"Enqueue <Item> into <Q>." / "Dequeue from <Q>."<Q>.Enqueue(Item = <Item>) / <Q>.Dequeue()"Push <Item> onto <S>." / "Pop from <S>."<S>.Push(Item = <Item>) / <S>.Pop()"Sort <List>." / "Generate a UUID."Sort_List(Items = <List>) / Generate_UUID()