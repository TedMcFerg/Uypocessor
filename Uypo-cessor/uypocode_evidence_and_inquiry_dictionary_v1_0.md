# Uypocode Evidence and Inquiry Dictionary — Specification v1.0 (Uypocode v6.0)

Modernizes the legacy Epistemology draft into Uypocode v6.0. Every `Claim` must carry explicit provenance, warrant-backed `Evidence_Link` records, and testable `Falsifier` criteria. Unsupported leaps fail closed with an ordinary `Stall`, while genuine competing evidence is preserved as a `Contradiction_Set` backed by a `Productive_Stall` rather than smoothed over by an LLM.

---

## Runtime Bootstrap (`Host.Profile = Simulated`)

```text
# RUNTIME BOOTSTRAP (Host.Profile = Simulated)
You are running Uypocode v6.0 in Simulated Host Profile with `Dictionary Evidence_And_Inquiry` v1.0.0.
1. Initialize an inquiry workspace via `Ledger := Evidence_And_Inquiry.Default_Inquiry_Ledger()` and register every external or observed artifact as a `Read_Only` `Source_Artifact` BEFORE linking it to any `Claim`.
2. Enforce strict provenance and warrant discipline: NEVER fabricate a `Source_Artifact`, NEVER link a claim without a non-empty `Warrant` explaining *how* the source bears on the claim, and NEVER smooth over a missing premise.
3. Run `Claim.Audit_Chain()` before promoting any claim's status to `"Supported"` or relying on it downstream. If a claim lacks verified support, relies on an empty warrant, or has a triggered `Falsifier`, the audit MUST stall cleanly (`Unsupported_Leap` or `Falsifier_Triggered`).
4. When a `Claim` holds both verified `Support_Links` and verified `Challenge_Links` (or contradicts another supported claim), preserve the tension in a `Contradiction_Set` with a `Productive_Stall(Reason = "Unresolved_Contradiction", ...)` instead of arbitrarily picking a winner.
5. Respect `Boundary.Does_Not_Grant`: passing `.Audit_Chain()` establishes *internal evidential traceability*, never absolute empirical certainty.
```

---

## Section 0.0: Module Header, Exports & Epistemic Boundary

`Evidence_And_Inquiry` has zero dictionary dependencies (`Depends = []`) and zero mandatory Host capabilities (`Requires = []`), allowing it to run purely inside the Workspace or pair cleanly with `Memory_Store` and `Persistence_Bridge`.

```uypocode
Dictionary Evidence_And_Inquiry {
    "Provenance-strict epistemic inquiry system: claims, immutable source artifacts, warranted evidence links, falsifiers, contradiction sets, and chain auditing"
    Version  = "1.0.0"
    Language = "6.0"
    Mode     = Strict
    Depends  = []
    Requires = []
    Exports  = [
        // Core Epistemic Structures
        Source_Artifact, Falsifier, Evidence_Link,
        Claim, Contradiction_Set, Audit_Report,
        Inquiry_Ledger,

        // Pure Factories & Validators
        Default_Inquiry_Ledger, Valid_Inference_Types, Valid_Claim_Statuses,
        Assert_Valid_Inference
    ]

    Boundary {
        Models = "Traceable provenance chains, explicit warrants connecting sources to claims, falsifiability conditions, contradiction tracking, and fail-closed leap detection"
        Does_Not_Grant = [
            "Absolute_Empirical_Certainty",
            "Fabricated_Citations",
            "Silent_Premise_Skipping",
            "Autonomous_Truth_Declaration",
            "Unverified_Authority_Appeal"
        ]
    }
}
```

### Design Contracts
* **No Proof, No Promotion:** A `Claim` starts as `"Proposed"`. It cannot be treated as `"Supported"` without at least one verified `Evidence_Link` carrying a non-empty `Warrant` and passing `.Audit_Chain()`.
* **Immutable Sources & Links:** `Source_Artifact` and `Evidence_Link` are `: Read_Only`. Retracting or updating an interpretation appends a new link or challenge rather than rewriting prior audit history.
* **Explicit Falsifiability:** Every empirical or operational `Claim` should carry at least one `Falsifier`. A triggered `Falsifier` blocks `.Audit_Chain()` immediately.
* **Honest Contradictions:** Conflicting evidence is never averaged away into a bland summary; it is captured in a `Contradiction_Set` carrying a persistent `Productive_Stall`.

---

## Section 1.0: Core Epistemic Structures

```uypocode
Structure Source_Artifact : Read_Only {
    "Immutable provenance anchor representing an observation, document, measurement, or user statement"
    Artifact_ID  : Text
    Title        : Text
    Origin_Kind  : Text          // "Direct_Observation" | "Primary_Document" | "Measurement" | "User_Testimony" | "Secondary_Source"
    Location_Ref : Text?  = Null // File path, URL, tick ID, or archive reference
    Content_Hash : Text?  = Null // Optional SHA-256 integrity digest
    Reliability  : Number = 0.75 // Prior source reliability [0.0, 1.0]
    Notes        : Text   = ""
}

Structure Falsifier : Read_Only {
    "Explicit condition or observation that would refute a Claim"
    Falsifier_ID    : Text
    Condition       : Text
    Observable_Test : Text    = ""
    Triggered       : Boolean = False
    Triggered_By    : Text?   = Null // Artifact_ID that triggered falsification
}

Structure Evidence_Link : Read_Only {
    "Immutable warranted connection between a Source_Artifact and a Claim"
    Link_ID        : Text
    Claim_ID       : Text
    Source_ID      : Text
    Polarity       : Text          // "Supports" | "Challenges"
    Inference_Type : Text          // "Direct_Observation" | "Deductive" | "Inductive" | "Abductive" | "Analogy"
    Strength       : Number = 0.70 // Evidential weight [0.0, 1.0]
    Warrant        : Text          // Mandatory explicit reasoning bridging Source -> Claim
    Verified       : Boolean = False
}

Structure Claim : Extensible {
    "Auditable proposition whose epistemic standing depends on warranted Evidence_Links and Falsifiers"
    Claim_ID        : Text
    Statement       : Text
    Status          : Text                = "Proposed" // "Proposed" | "Supported" | "Contested" | "Refuted" | "Suspended"
    Confidence      : Number              = 0.50       // [0.0, 1.0]
    Requires_Proof  : Boolean             = True
    Support_Links   : List<Evidence_Link> = []
    Challenge_Links : List<Evidence_Link> = []
    Falsifiers      : List<Falsifier>     = []
    Audit_Notes     : List<Text>          = []
}

Structure Contradiction_Set {
    "Explicit container for mutually incompatible Claims or competing support/challenge evidence"
    Set_ID           : Text
    Claim_IDs        : List<Text> = []
    Tension_Summary  : Text
    Resolution_State : Text       = "Open" // "Open" | "Reframed" | "Resolved_By_Falsifier"
    Marker           : Any        = Productive_Stall(
        Reason = "Unresolved_Contradiction",
        Yield  = "Preserved competing evidence for targeted inquiry rather than forcing premature consensus"
    )
}

Structure Audit_Report : Read_Only {
    "Deterministic audit output produced by Claim.Audit_Chain()"
    Claim_ID          : Text
    Passed            : Boolean
    Resulting_Status  : Text
    Support_Count     : Number     = 0
    Challenge_Count   : Number     = 0
    Verified_Supports : Number     = 0
    Triggered_Falsif  : Number     = 0
    Issues            : List<Text> = []
}
```

---

## Section 2.0: The Composable Container (`Inquiry_Ledger`)

```uypocode
Structure Inquiry_Ledger : Extensible {
    "Self-contained workspace ledger tracking Sources, Claims, Contradictions, and open epistemic leaps"
    Label          : Text                    = "Default_Inquiry"
    Sources        : List<Source_Artifact>   = []
    Claims         : List<Claim>             = []
    Contradictions : List<Contradiction_Set> = []
    Open_Leaps     : List<Productive_Stall>  = []
}
```

---

## Section 3.0: Pure Factories & Validators

```uypocode
Function Valid_Inference_Types() -> List<Text> {
    "Canonical inference modes permitted on an Evidence_Link"
    ["Direct_Observation", "Deductive", "Inductive", "Abductive", "Analogy"]
}

Function Valid_Claim_Statuses() -> List<Text> {
    "Canonical lifecycle states for a Claim"
    ["Proposed", "Supported", "Contested", "Refuted", "Suspended"]
}

Function Assert_Valid_Inference(Kind: Text) -> Boolean {
    "Verify Kind is a recognized inference type; stalls with Invalid_Inference_Type otherwise"
    Must Valid_Inference_Types().Contains(Kind) Else "Invalid_Inference_Type"
    True
}

Function Default_Inquiry_Ledger() -> Inquiry_Ledger {
    "Instantiate a clean Inquiry_Ledger"
    Inquiry_Ledger.New()
}
```

---

## Section 4.0: Core Inquiry Operations

### 4.1 Supporting a Claim (`.Support()`)

```uypocode
Relation Claim.Support(
    Link_ID        : Text,
    Source         : Source_Artifact,
    Warrant        : Text,
    Inference_Type : Text    = "Direct_Observation",
    Strength       : Number  = 0.75,
    Verified       : Boolean = True
) -> Evidence_Link : Write {
    "Attach a warranted supporting Evidence_Link from a Source_Artifact; stalls on missing Warrant or invalid Strength"
    Contract = [
        "Warrant MUST be non-empty; bare citations without reasoning stall with Missing_Warrant",
        "Strength MUST be within [0.0, 1.0]",
        "Never overwrites prior Challenge_Links"
    ]
    Assert_Valid_Inference(Kind = Inference_Type)
    Must Warrant.Length() > 0 Else "Missing_Warrant"
    Must Strength >= 0.0 and Strength <= 1.0 Else "Strength_Out_Of_Range"

    Link := Evidence_Link.New(
        Link_ID        = Link_ID,
        Claim_ID       = Self.Claim_ID,
        Source_ID      = Source.Artifact_ID,
        Polarity       = "Supports",
        Inference_Type = Inference_Type,
        Strength       = Strength,
        Warrant        = Warrant,
        Verified       = Verified
    )
    Self.Support_Links = Self.Support_Links.Append(Link)

    If Self.Challenge_Links.Length() > 0 {
        Self.Status = "Contested"
    }
    Link
}
```

### 4.2 Challenging a Claim (`.Challenge()`)

```uypocode
Relation Claim.Challenge(
    Link_ID        : Text,
    Source         : Source_Artifact,
    Warrant        : Text,
    Inference_Type : Text    = "Direct_Observation",
    Strength       : Number  = 0.75,
    Verified       : Boolean = True
) -> Evidence_Link : Write {
    "Attach a warranted counter-evidence link; transitions supported claims to 'Contested' instead of silently dropping prior support"
    Contract = [
        "Warrant MUST be non-empty; unreasoned objections stall with Missing_Warrant",
        "Strength MUST be within [0.0, 1.0]"
    ]
    Assert_Valid_Inference(Kind = Inference_Type)
    Must Warrant.Length() > 0 Else "Missing_Warrant"
    Must Strength >= 0.0 and Strength <= 1.0 Else "Strength_Out_Of_Range"

    Link := Evidence_Link.New(
        Link_ID        = Link_ID,
        Claim_ID       = Self.Claim_ID,
        Source_ID      = Source.Artifact_ID,
        Polarity       = "Challenges",
        Inference_Type = Inference_Type,
        Strength       = Strength,
        Warrant        = Warrant,
        Verified       = Verified
    )
    Self.Challenge_Links = Self.Challenge_Links.Append(Link)
    Self.Status = "Contested"
    Link
}

Relation Claim.Add_Falsifier(Item: Falsifier) -> Claim : Write {
    "Attach an explicit Falsifier condition to Self; marks Claim 'Refuted' immediately if Item.Triggered is True"
    Self.Falsifiers = Self.Falsifiers.Append(Item)
    If Item.Triggered {
        Self.Status = "Refuted"
    }
    Self
}
```

### 4.3 Auditing the Evidence Chain (`.Audit_Chain()`)

```uypocode
Relation Claim.Audit_Chain(Require_Falsifier: Boolean = False) -> Audit_Report : Write {
    "Audit provenance, warrants, falsifiers, and contradictions; stalls on Unsupported_Leap or Falsifier_Triggered"
    Contract = [
        "Stalls with Falsifier_Triggered if any attached Falsifier has Triggered == True",
        "Stalls with Unsupported_Leap if Requires_Proof is True and Verified_Supports == 0",
        "Stalls with Missing_Warrant if any link carries an empty Warrant",
        "Marks Claim 'Contested' when both verified support and verified challenges exist"
    ]
    Verified_Sup := 0
    Verified_Chl := 0
    Trig_Falsif  := 0
    Issues       := []

    Self.Falsifiers.Each(F) {
        If F.Triggered {
            Trig_Falsif = Trig_Falsif + 1
            Issues = Issues.Append("Falsifier triggered: " + F.Falsifier_ID)
        }
    }

    Self.Support_Links.Each(L) {
        Must L.Warrant.Length() > 0 Else "Missing_Warrant"
        If L.Verified { Verified_Sup = Verified_Sup + 1 }
    }

    Self.Challenge_Links.Each(L) {
        Must L.Warrant.Length() > 0 Else "Missing_Warrant"
        If L.Verified { Verified_Chl = Verified_Chl + 1 }
    }

    If Trig_Falsif > 0 {
        Self.Status = "Refuted"
        Must False Else "Falsifier_Triggered"
    }

    If Require_Falsifier and Self.Falsifiers.Length() == 0 {
        Self.Status = "Suspended"
        Must False Else "Missing_Falsifier"
    }

    If Self.Requires_Proof and Verified_Sup == 0 {
        Self.Status = "Suspended"
        Must False Else "Unsupported_Leap"
    }

    If Verified_Chl > 0 {
        Self.Status = "Contested"
        Issues = Issues.Append("Active verified challenge links require Contradiction_Set resolution")
    } Else {
        Self.Status = "Supported"
    }

    Audit_Report.New(
        Claim_ID          = Self.Claim_ID,
        Passed            = Verified_Chl == 0,
        Resulting_Status  = Self.Status,
        Support_Count     = Self.Support_Links.Length(),
        Challenge_Count   = Self.Challenge_Links.Length(),
        Verified_Supports = Verified_Sup,
        Triggered_Falsif  = Trig_Falsif,
        Issues            = Issues
    )
}
```

### 4.4 Ledger Registration & Contradiction Recording

```uypocode
Relation Inquiry_Ledger.Register_Source(Item: Source_Artifact) -> Source_Artifact : Write {
    "Append an immutable Source_Artifact to the ledger"
    Self.Sources = Self.Sources.Append(Item)
    Item
}

Relation Inquiry_Ledger.Register_Claim(Item: Claim) -> Claim : Write {
    "Append a Claim to the ledger"
    Self.Claims = Self.Claims.Append(Item)
    Item
}

Relation Inquiry_Ledger.Record_Contradiction(
    Set_ID          : Text,
    Claim_IDs       : List<Text>,
    Tension_Summary : Text
) -> Contradiction_Set : Write {
    "Record an explicit Contradiction_Set backed by a persistent Productive_Stall"
    Must Claim_IDs.Length() >= 2 Else "Need_At_Least_Two_Claims"
    Must Tension_Summary.Length() > 0 Else "Empty_Tension_Summary"

    C_Set := Contradiction_Set.New(
        Set_ID          = Set_ID,
        Claim_IDs       = Claim_IDs,
        Tension_Summary = Tension_Summary
    )
    Self.Contradictions = Self.Contradictions.Append(C_Set)
    C_Set
}
```

---

## Section 5.0: Precise English Surface (CNL Forms)

These controlled English patterns compile deterministically into `Evidence_And_Inquiry` operations without generating a `Semantic_Proposal`:

| Precise English Form | Canonical v6 Compilation |
| :--- | :--- |
| *"Create a default inquiry ledger `<Name>`."* | `<Name> := Evidence_And_Inquiry.Default_Inquiry_Ledger()` |
| *"Define source `<ID>` titled `<Title>` of kind `<Kind>`."* | `Source_Artifact.New(Artifact_ID = "<ID>", Title = "<Title>", Origin_Kind = "<Kind>")` |
| *"Propose claim `<ID>` stating `<Statement>`."* | `Claim.New(Claim_ID = "<ID>", Statement = "<Statement>")` |
| *"Support `<Claim>` with `<Source>` because `<Warrant>`."* | `<Claim>.Support(Link_ID = "lnk-auto", Source = <Source>, Warrant = "<Warrant>")` |
| *"Challenge `<Claim>` with `<Source>` because `<Warrant>`."* | `<Claim>.Challenge(Link_ID = "lnk-auto", Source = <Source>, Warrant = "<Warrant>")` |
| *"Audit the evidence chain for `<Claim>`."* | `<Claim>.Audit_Chain()` |
| *"Record contradiction `<ID>` between `<A>` and `<B>`: `<Summary>`."* | `Ledger.Record_Contradiction(Set_ID = "<ID>", Claim_IDs = ["<A>", "<B>"], Tension_Summary = "<Summary>")` |