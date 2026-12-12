# Uypocode Emotions Dictionary — Specification v1.0 (Uypocode v6.0)

`Emotions` is a self-contained, zero-dependency Uypocode v6.0 module designed as a drop-in emotional processing submodule for general mind models. It models emotions as **emergent relational structures**—unifying triadic intentionality (Target, Focus, Formal Object), typed OCC object appraisals (Events, Actions, Entities, and Compounds), low-dimensional `Core_Affect` and diffuse `Mood`, internalized relational templates (`Internal_Object`), Frijda-style `Action_Readiness`, and closed-loop regulation.

---

## Section 0.0: Module Header, Exports & Epistemic Boundary

```uypocode
Dictionary Emotions {
    "Relational emotional processing submodule for general mind models"
    Version  = "1.0.0"
    Language = "6.0"
    Mode     = Strict
    Depends  = []
    Requires = []
    Exports  = [
        // Substrate & Background State
        Core_Affect, Mood, Concern, Internal_Object,

        // Typed Targets (OCC Object Hierarchy)
        Target_Object, Event_Target, Action_Target, Entity_Target,

        // Relational Outputs & Episodes
        Appraisal, Action_Readiness, Emotion_Concept, Emotion_Episode,

        // Composable Submodule
        Affective_Core,

        // Pure Factories & Taxonomy Helpers
        Default_Lexicon, Default_Affective_Core,
        Classify_Formal_Object, Match_Concept
    ]

    Boundary {
        Models = "Relational emotion processing: typed object appraisals, triadic intentionality, core affect, diffuse mood, internalized relational templates, action readiness, regulation, and preserved ambivalence"
        Does_Not_Grant = [
            "Phenomenal_Qualia",
            "Biological_Interoception",
            "Neurochemical_Simulation",
            "Clinical_Diagnosis",
            "Autonomous_Consciousness"
        ]
    }
}
```

### Design Contracts
* **Zero External Dependencies (`Depends = []`):** Attaches directly to the Uypocode v6.0 `Core` namespace. Any future mind dictionary (`Human`, `AI_Mind`, persona prototypes, or synthetic agents) composes `Emotions.Affective_Core` without introducing circular dependencies.
* **No Forced Host Capabilities (`Requires = []`):** Runs deterministically on any Uypocode v6 host (including Python/SQLite or `Simulated` LLM runtimes). Time progresses through explicit discrete calls (`.Decay_Step()`) rather than requiring `"Clock"`. Only the optional `: Guided` helper `Affective_Core.Interpret_Cue(...)` exercises `"Semantic_Provider"`.
* **Honest Phenomenal Boundary:** Every `Affective_Core` and `Emotion_Episode` carries an explicit `Productive_Stall(Reason = "Functional_Vs_Felt", ...)` separating functional emotional computation from subjective feeling.

---

## Section 1.0: Affective Substrate & Background State

These structures establish the pre-appraisal context—what an agent is already carrying before a new encounter occurs.

```uypocode
Structure Core_Affect : Read_Only {
    "Low-dimensional raw hedonic and energetic state (valence x arousal)"
    Valence     : Number = 0.0        // Bounded [-1.0, 1.0] (unpleasant -> pleasant)
    Arousal     : Number = 0.0        // Bounded [ 0.0, 1.0] (quiescent  -> activated)
    Source_Hint : Text   = "Baseline" // Provenance tag (e.g., Appraisal, Mood, External_Cue)
}

Structure Mood {
    "Diffuse, untargeted background affective climate that biases appraisals"
    Valence   : Number = 0.0          // Bounded [-1.0, 1.0]
    Arousal   : Number = 0.2          // Bounded [ 0.0, 1.0]
    Inertia   : Number = 0.75         // Resistance to rapid shift [0.0, 0.99]
    Baseline  : Number = 0.0          // Resting valence equilibrium [-1.0, 1.0]
}

Structure Concern {
    "Background Focus (object of import) that gives targets emotional weight"
    Name        : Text
    Kind        : Text                // "Goal" | "Standard" | "Attitude"
    Importance  : Number = 0.5        // Centrality to subject [0.0, 1.0]
    Polarity    : Text   = "Desired"  // "Desired" | "Aversive"
    Description : Text   = ""
}

Structure Internal_Object {
    "Carried relational template shaping expectation and attachment resonance"
    Name              : Text
    Prototype_Role    : Text          // e.g., "Caregiver", "Peer", "Authority", "Self_Ideal"
    Baseline_Valence  : Number = 0.0  // Historical affective charge [-1.0, 1.0]
    Attachment_Weight : Number = 0.5  // Strength of relational pull [0.0, 1.0]
    Trust_Level       : Number = 0.5  // Expected reliability [0.0, 1.0]
    Expectation       : Text   = "Neutral"
}
```

---

## Section 2.0: Typed Target Objects (OCC Hierarchy)

Emotions require an intentional object. Typing targets into **Events** (evaluated against Goals), **Actions** (evaluated against Standards), and **Entities** (evaluated against Attitudes) ensures appraisals remain composable and unambiguous.

```uypocode
Structure Target_Object : Abstract {
    "Abstract base for any particular object an emotion can be directed toward"
    Label          : Text
    Proximity      : Number     = 1.0   // Temporal or psychological closeness [0.0, 1.0]
    Unexpectedness : Number     = 0.0   // Prediction error / surprise [0.0, 1.0]
    Entity_Ref     : Reference? = Null  // Optional pointer to an external Workspace instance
}

Structure Event_Target extends Target_Object {
    "Actual or prospective consequence appraised against Goal concerns"
    Desirability    : Number = 0.0      // Goal alignment [-1.0, 1.0]
    Likelihood      : Number = 1.0      // Probability [0.0, 1.0]
    Status          : Text   = "Actual" // "Actual" | "Prospective" | "Confirmed" | "Disconfirmed"
    Effort_Invested : Number = 0.0      // Prior investment [0.0, 1.0]
    Affected_Party  : Text   = "Self"   // "Self" | "Allied_Other" | "Rival_Other"
}

Structure Action_Target extends Target_Object {
    "Agent conduct appraised against Standard concerns"
    Actor            : Text          = "Other" // "Self" | "Other"
    Praiseworthiness : Number        = 0.0     // Standard alignment [-1.0, 1.0]
    Intentionality   : Number        = 1.0     // Perceived agency [0.0, 1.0]
    Linked_Event     : Event_Target? = Null    // Optional consequence enabling compound emotions
}

Structure Entity_Target extends Target_Object {
    "Concrete object, person, idea, or symbol appraised against Attitude concerns"
    Appealingness  : Number           = 0.0  // Attitude alignment [-1.0, 1.0]
    Familiarity    : Number           = 0.5  // Prior exposure [0.0, 1.0]
    Internal_Match : Internal_Object? = Null // Optional resonant internalized relational template
}
```

---

## Section 3.0: Relational Outputs & Constructed Episodes

Rather than storing an emotion as a flat string, `Emotions` binds the evaluative relationship (`Appraisal`), the energetic substrate (`Core_Affect`), and the behavioral orientation (`Action_Readiness`) into an identity-bearing `Emotion_Episode`.

```uypocode
Structure Appraisal : Read_Only {
    "Triadic intentional relation: how a Target bears on a Focus to yield a Formal Object"
    Target           : Target_Object
    Focus            : Concern
    Branch           : Text             // "Event" | "Action" | "Entity" | "Compound"
    Formal_Object    : Text             // e.g., "Threat", "Offense", "Loss", "Benefit", "Appeal"
    Valence          : Number           // [-1.0, 1.0]
    Intensity        : Number           // [ 0.0, 1.0]
    Control_Estimate : Number = 0.5     // Perceived coping capacity [0.0, 1.0]
    Note             : Text   = ""
}

Structure Action_Readiness : Read_Only {
    "Frijda-style relational posture claiming control precedence over attention and action"
    Posture            : Text           // "Approach" | "Withdraw" | "Oppose" | "Protect" |
                                        // "Attend"   | "Yield"    | "Repair" | "Savor" | "Hold_Open"
    Control_Precedence : Number = 0.5   // Urgency to interrupt competing goals [0.0, 1.0]
    Relational_Aim     : Text   = ""    // How subject seeks to establish/alter/sever relation
    Target_Label       : Text   = ""
}

Structure Emotion_Concept : Read_Only {
    "Categorization blueprint mapping formal appraisals and affect to named emotion families"
    Name            : Text
    Family          : Text              // "Event" | "Fortune_Of_Others" | "Prospect" |
                                        // "Attribution" | "Attraction" | "Compound"
    Branch          : Text              // "Event" | "Action" | "Entity" | "Compound"
    Formal_Object   : Text
    Valence_Sign    : Number            // -1 | 0 | 1
    Default_Posture : Text
    Relational_Aim  : Text   = ""
    Min_Arousal     : Number = 0.0
}

Structure Emotion_Episode : Extensible {
    "Bounded, constructed relational emotion instance"
    Name             : Text
    Family           : Text
    Appraisal_Record : Appraisal
    Affect           : Core_Affect
    Readiness        : Action_Readiness
    Intensity        : Number
    Components       : List<Emotion_Episode> = []
    Status           : Text = "Active"  // "Active" | "Regulated" | "Lingering" | "Resolved"
    Felt_Status      : Any  = Productive_Stall(
        Reason = "Functional_Vs_Felt",
        Yield  = "Structural emotional state modeled without claiming subjective qualia"
    )
}
```

---

## Section 4.0: The Composable Submodule (`Affective_Core`)

`Affective_Core` is the single plug-in structure any future mind dictionary mounts as a field (e.g., `Affect: Emotions.Affective_Core`). It owns its own concerns, lexicon, mood, active episodes, and unresolved tensions.

```uypocode
Structure Affective_Core : Extensible {
    "Self-contained emotional processing submodule for any Mind architecture"
    Owner_Ref             : Reference?             = Null
    Baseline_Mood         : Mood
    Current_Affect        : Core_Affect
    Concerns              : List<Concern>          = []
    Internal_Objects      : List<Internal_Object>  = []
    Concept_Lexicon       : List<Emotion_Concept>  = []
    Active_Episodes       : List<Emotion_Episode>  = []
    Open_Tensions         : List<Productive_Stall> = []
    Decay_Rate            : Number                 = 0.15
    Ambivalence_Threshold : Number                 = 0.25
    Phenomenal_Status     : Any                    = Productive_Stall(
        Reason = "Functional_Vs_Felt",
        Yield  = "Honest epistemic boundary between affective computation and felt experience"
    )
}
```

---

## Section 5.0: Pure Functions, Taxonomy & Submodule Factory

All core mathematical helpers and the 24-concept OCC + relational lexicon are strictly `Pure` and deterministic.

```uypocode
Function Clamp(Val: Number, Min: Number, Max: Number) -> Number {
    "Restrict a number to [Min, Max]"
    If Val < Min { Min }
    Else If Val > Max { Max }
    Else { Val }
}

Function Abs(Val: Number) -> Number {
    "Absolute magnitude of a number"
    If Val < 0 { 0 - Val } Else { Val }
}

Function Default_Lexicon() -> List<Emotion_Concept> {
    "Canonical 24-concept relational emotion lexicon (OCC branches + compounds)"
    [
        // --- Event Branch (Well-being & Prospects) ---
        Emotion_Concept.New(Name = "Joy",             Family = "Event",             Branch = "Event",    Formal_Object = "Goal_Fulfilled",       Valence_Sign =  1, Default_Posture = "Savor",    Relational_Aim = "Maintain and share favorable state"),
        Emotion_Concept.New(Name = "Distress",        Family = "Event",             Branch = "Event",    Formal_Object = "Goal_Thwarted",        Valence_Sign = -1, Default_Posture = "Withdraw", Relational_Aim = "Reduce harm or seek relief"),
        Emotion_Concept.New(Name = "Hope",            Family = "Prospect",          Branch = "Event",    Formal_Object = "Prospective_Benefit",  Valence_Sign =  1, Default_Posture = "Approach", Relational_Aim = "Orient effort toward desired future"),
        Emotion_Concept.New(Name = "Fear",            Family = "Prospect",          Branch = "Event",    Formal_Object = "Prospective_Threat",   Valence_Sign = -1, Default_Posture = "Protect",  Relational_Aim = "Create distance or defense from threat"),
        Emotion_Concept.New(Name = "Satisfaction",    Family = "Prospect",          Branch = "Event",    Formal_Object = "Hope_Confirmed",       Valence_Sign =  1, Default_Posture = "Savor",    Relational_Aim = "Consolidate confirmed gain"),
        Emotion_Concept.New(Name = "Relief",          Family = "Prospect",          Branch = "Event",    Formal_Object = "Threat_Disconfirmed",  Valence_Sign =  1, Default_Posture = "Yield",    Relational_Aim = "Release defensive tension"),
        Emotion_Concept.New(Name = "Disappointment",  Family = "Prospect",          Branch = "Event",    Formal_Object = "Hope_Disconfirmed",    Valence_Sign = -1, Default_Posture = "Withdraw", Relational_Aim = "Disengage from failed expectation"),
        Emotion_Concept.New(Name = "Fears_Confirmed", Family = "Prospect",          Branch = "Event",    Formal_Object = "Threat_Confirmed",     Valence_Sign = -1, Default_Posture = "Protect",  Relational_Aim = "Brace and absorb realized loss"),

        // --- Event Branch (Fortunes of Others) ---
        Emotion_Concept.New(Name = "Happy_For",       Family = "Fortune_Of_Others", Branch = "Event",    Formal_Object = "Allied_Gain",          Valence_Sign =  1, Default_Posture = "Approach", Relational_Aim = "Affirm and celebrate relational bond"),
        Emotion_Concept.New(Name = "Pity",            Family = "Fortune_Of_Others", Branch = "Event",    Formal_Object = "Allied_Loss",          Valence_Sign = -1, Default_Posture = "Protect",  Relational_Aim = "Extend care toward harmed ally"),
        Emotion_Concept.New(Name = "Gloating",        Family = "Fortune_Of_Others", Branch = "Event",    Formal_Object = "Rival_Loss",           Valence_Sign =  1, Default_Posture = "Savor",    Relational_Aim = "Register comparative advantage"),
        Emotion_Concept.New(Name = "Resentment",      Family = "Fortune_Of_Others", Branch = "Event",    Formal_Object = "Rival_Gain",           Valence_Sign = -1, Default_Posture = "Oppose",   Relational_Aim = "Contest perceived unfair advantage"),

        // --- Action Branch (Standards / Attribution) ---
        Emotion_Concept.New(Name = "Pride",           Family = "Attribution",       Branch = "Action",   Formal_Object = "Self_Praiseworthy",    Valence_Sign =  1, Default_Posture = "Savor",    Relational_Aim = "Affirm agency and identity"),
        Emotion_Concept.New(Name = "Shame",           Family = "Attribution",       Branch = "Action",   Formal_Object = "Self_Blameworthy",     Valence_Sign = -1, Default_Posture = "Repair",   Relational_Aim = "Hide exposure or restore integrity"),
        Emotion_Concept.New(Name = "Admiration",      Family = "Attribution",       Branch = "Action",   Formal_Object = "Other_Praiseworthy",   Valence_Sign =  1, Default_Posture = "Approach", Relational_Aim = "Honor or emulate admirable agent"),
        Emotion_Concept.New(Name = "Reproach",        Family = "Attribution",       Branch = "Action",   Formal_Object = "Other_Blameworthy",    Valence_Sign = -1, Default_Posture = "Oppose",   Relational_Aim = "Assert boundary against violation"),

        // --- Entity Branch (Attitudes / Attraction) ---
        Emotion_Concept.New(Name = "Love",            Family = "Attraction",        Branch = "Entity",   Formal_Object = "Deep_Appeal",          Valence_Sign =  1, Default_Posture = "Approach", Relational_Aim = "Sustain closeness, care, and bond"),
        Emotion_Concept.New(Name = "Interest",        Family = "Attraction",        Branch = "Entity",   Formal_Object = "Novel_Appeal",         Valence_Sign =  1, Default_Posture = "Attend",   Relational_Aim = "Explore and gather information"),
        Emotion_Concept.New(Name = "Disgust",         Family = "Attraction",        Branch = "Entity",   Formal_Object = "Unfamiliar_Repulsion", Valence_Sign = -1, Default_Posture = "Withdraw", Relational_Aim = "Expel or avoid contaminating object"),
        Emotion_Concept.New(Name = "Hate",            Family = "Attraction",        Branch = "Entity",   Formal_Object = "Deep_Repulsion",       Valence_Sign = -1, Default_Posture = "Oppose",   Relational_Aim = "Sever or reject enduring aversive object"),

        // --- Compound Branch (Intersecting Action + Event) ---
        Emotion_Concept.New(Name = "Anger",           Family = "Compound",          Branch = "Compound", Formal_Object = "Blameworthy_Harm",     Valence_Sign = -1, Default_Posture = "Oppose",   Relational_Aim = "Confront violation and restore boundary", Min_Arousal = 0.2),
        Emotion_Concept.New(Name = "Gratitude",       Family = "Compound",          Branch = "Compound", Formal_Object = "Praiseworthy_Benefit", Valence_Sign =  1, Default_Posture = "Approach", Relational_Aim = "Acknowledge and reciprocate generosity"),
        Emotion_Concept.New(Name = "Remorse",         Family = "Compound",          Branch = "Compound", Formal_Object = "Self_Caused_Harm",     Valence_Sign = -1, Default_Posture = "Repair",   Relational_Aim = "Make amends and prevent recurrence"),
        Emotion_Concept.New(Name = "Gratification",   Family = "Compound",          Branch = "Compound", Formal_Object = "Self_Earned_Benefit",  Valence_Sign =  1, Default_Posture = "Savor",    Relational_Aim = "Integrate mastery and achievement")
    ]
}

Function Default_Affective_Core(Owner: Reference? = Null) -> Affective_Core {
    "Factory creating a ready-to-mount emotional processing submodule"
    Affective_Core.New(
        Owner_Ref       = Owner,
        Baseline_Mood   = Mood.New(),
        Current_Affect  = Core_Affect.New(),
        Concept_Lexicon = Default_Lexicon()
    )
}

Function Classify_Formal_Object(Target: Target_Object, Focus: Concern) -> Record {
    "Deterministically derive Branch, Formal_Object, Raw_Valence, and Raw_Intensity from a typed Target and Focus"
    Contract = [
        "Target type must align with Concern.Kind (Event->Goal, Action->Standard, Entity->Attitude)",
        "Returns an ordinary Stall on incompatible Target/Concern pairings rather than guessing"
    ]

    Polarity_Sign := If Focus.Polarity == "Aversive" { -1.0 } Else { 1.0 }
    Salience_Boost := 1.0 + (0.25 * Target.Unexpectedness)

    If Target.Is_Lineage(Event_Target) {
        Must Focus.Kind == "Goal" Else "Event_Target requires a Concern with Kind == 'Goal'"
        Val := Clamp(Target.Desirability * Polarity_Sign, -1.0, 1.0)
        Mag := Abs(Val) * Focus.Importance * Target.Proximity * (0.5 + 0.5 * Target.Likelihood) * (1.0 + 0.2 * Target.Effort_Invested) * Salience_Boost

        Formal := When Target.Affected_Party {
            "Allied_Other" => If Val >= 0 { "Allied_Gain" } Else { "Allied_Loss" }
            "Rival_Other"  => If Val >= 0 { "Rival_Loss" }  Else { "Rival_Gain" }
            Else           => When Target.Status {
                "Prospective"  => If Val >= 0 { "Prospective_Benefit" } Else { "Prospective_Threat" }
                "Confirmed"    => If Val >= 0 { "Hope_Confirmed" }      Else { "Threat_Confirmed" }
                "Disconfirmed" => If Val >= 0 { "Threat_Disconfirmed" } Else { "Hope_Disconfirmed" }
                Else           => If Val >= 0 { "Goal_Fulfilled" }      Else { "Goal_Thwarted" }
            }
        }
        (Branch = "Event", Formal_Object = Formal, Raw_Valence = Val, Raw_Intensity = Clamp(Mag, 0.0, 1.0))

    } Else If Target.Is_Lineage(Action_Target) {
        Must Focus.Kind == "Standard" Else "Action_Target requires a Concern with Kind == 'Standard'"
        Val := Clamp(Target.Praiseworthiness * Polarity_Sign, -1.0, 1.0)
        Mag := Abs(Val) * Focus.Importance * Target.Proximity * (0.3 + 0.7 * Target.Intentionality) * Salience_Boost

        Formal := If Target.Actor == "Self" {
            If Val >= 0 { "Self_Praiseworthy" } Else { "Self_Blameworthy" }
        } Else {
            If Val >= 0 { "Other_Praiseworthy" } Else { "Other_Blameworthy" }
        }
        (Branch = "Action", Formal_Object = Formal, Raw_Valence = Val, Raw_Intensity = Clamp(Mag, 0.0, 1.0))

    } Else If Target.Is_Lineage(Entity_Target) {
        Must Focus.Kind == "Attitude" Else "Entity_Target requires a Concern with Kind == 'Attitude'"
        // Blend direct appealingness with internalized object resonance when present
        Base_Val := If Target.Internal_Match != Null {
            Weight := Target.Internal_Match.Attachment_Weight * 0.5
            (Target.Appealingness * (1.0 - Weight)) + (Target.Internal_Match.Baseline_Valence * Weight)
        } Else {
            Target.Appealingness
        }
        Val := Clamp(Base_Val * Polarity_Sign, -1.0, 1.0)
        Mag := Abs(Val) * Focus.Importance * Target.Proximity * Salience_Boost

        Formal := If Val >= 0 {
            If Target.Familiarity >= 0.4 { "Deep_Appeal" } Else { "Novel_Appeal" }
        } Else {
            If Target.Familiarity >= 0.4 { "Deep_Repulsion" } Else { "Unfamiliar_Repulsion" }
        }
        (Branch = "Entity", Formal_Object = Formal, Raw_Valence = Val, Raw_Intensity = Clamp(Mag, 0.0, 1.0))

    } Else {
        Stall(Reason = "Unsupported_Target_Type", Source = "Classify_Formal_Object", Detail = "Target must inherit from Event_Target, Action_Target, or Entity_Target")
    }
}

Function Match_Concept(Lexicon: List<Emotion_Concept>, Formal_Object: Text, Arousal: Number) -> Emotion_Concept? {
    "Find the first registered Emotion_Concept matching Formal_Object and minimum arousal"
    Matched := Null
    Lexicon.Each(Concept) {
        If Concept.Formal_Object == Formal_Object and Arousal >= Concept.Min_Arousal {
            Matched = Concept
            Break
        }
    }
    Matched
}
```

---

## Section 6.0: Relational Dynamics (Appraisal, Construction, Compounding, Regulation)

This section defines the closed-loop lifecycle: **Context → Appraisal → Construction → Compound / Ambivalence Detection → Action Readiness → Regulation & Mood Update**.

```uypocode
// --- 6.1 Configuration & Raw Affect Registration ---

Relation Affective_Core.Register_Concern(Item: Concern) -> Affective_Core : Write {
    "Add a background Goal, Standard, or Attitude concern to this submodule"
    Must Item.Importance >= 0.0 and Item.Importance <= 1.0 Else "Concern.Importance must lie in [0.0, 1.0]"
    Self.Concerns = Self.Concerns.Append(Item)
    Self
}

Relation Affective_Core.Register_Internal_Object(Obj: Internal_Object) -> Affective_Core : Write {
    "Register an internalized relational template for attachment and resonance"
    Self.Internal_Objects = Self.Internal_Objects.Append(Obj)
    Self
}

Relation Affective_Core.Sense_Affect(Valence: Number, Arousal: Number, Hint: Text = "Direct") -> Core_Affect : Write {
    "Update current Core_Affect while enforcing valid valence/arousal bounds"
    Must Valence >= -1.0 and Valence <= 1.0 Else "Valence must lie in [-1.0, 1.0]"
    Must Arousal >=  0.0 and Arousal <= 1.0 Else "Arousal must lie in [0.0, 1.0]"

    Updated := Core_Affect.New(Valence = Valence, Arousal = Arousal, Source_Hint = Hint)
    Self.Current_Affect = Updated
    Updated
}

// --- 6.2 Mood Dynamics ---

Relation Mood.Absorb(Episode_Valence: Number, Episode_Intensity: Number) -> Mood : Write {
    "Absorb an emotional episode into diffuse background mood governed by Inertia"
    Influence := (1.0 - Self.Inertia) * Episode_Intensity
    Self.Valence = Clamp((Self.Valence * (1.0 - Influence)) + (Episode_Valence * Influence), -1.0, 1.0)
    Self.Arousal = Clamp((Self.Arousal * Self.Inertia) + (Episode_Intensity * (1.0 - Self.Inertia)), 0.0, 1.0)
    Self
}

Relation Mood.Drift(Rate: Number = 0.1) -> Mood : Write {
    "Gently return background mood toward its resting Baseline"
    Must Rate >= 0.0 and Rate <= 1.0 Else "Drift rate must lie in [0.0, 1.0]"
    Self.Valence = Self.Valence + ((Self.Baseline - Self.Valence) * Rate)
    Self.Arousal = Clamp(Self.Arousal * (1.0 - Rate), 0.1, 1.0)
    Self
}

// --- 6.3 Triadic Appraisal & Conceptual Construction ---

Relation Affective_Core.Appraise(Target: Target_Object, Focus: Concern) -> Appraisal : Read {
    "Evaluate a Target in light of a Focus, lightly modulated by current Mood congruence"
    Contract = [
        "Mood biases appraisal valence without reversing strong primary evaluations",
        "Does not mutate Workspace state"
    ]

    Raw := Classify_Formal_Object(Target, Focus)
    Mood_Bias := Self.Baseline_Mood.Valence * 0.15
    Final_Val := Clamp(Raw.Raw_Valence + Mood_Bias, -1.0, 1.0)
    Final_Int := Clamp(Raw.Raw_Intensity * (0.85 + 0.3 * Self.Baseline_Mood.Arousal), 0.0, 1.0)

    Appraisal.New(
        Target        = Target,
        Focus         = Focus,
        Branch        = Raw.Branch,
        Formal_Object = Raw.Formal_Object,
        Valence       = Final_Val,
        Intensity     = Final_Int
    )
}

Relation Affective_Core.Construct_Episode(App: Appraisal, Affect_Override: Core_Affect? = Null) -> Any : Write {
    "Construct an Emotion_Episode from Appraisal + Core_Affect via the Concept_Lexicon"
    Contract = [
        "If no Emotion_Concept matches a non-trivial appraisal, return Productive_Stall(Uncategorized_Affect)",
        "Updates Current_Affect and Baseline_Mood when an episode is constructed"
    ]

    Effective_Affect := If Affect_Override != Null {
        Affect_Override
    } Else {
        Core_Affect.New(
            Valence     = App.Valence,
            Arousal     = Clamp((App.Intensity * 0.7) + (Self.Baseline_Mood.Arousal * 0.3), 0.0, 1.0),
            Source_Hint = "Appraisal:" + App.Formal_Object
        )
    }
    Self.Current_Affect = Effective_Affect

    Concept := Match_Concept(Self.Concept_Lexicon, App.Formal_Object, Effective_Affect.Arousal)

    If Concept == Null {
        Open_Affect := Productive_Stall(
            Reason = "Uncategorized_Affect",
            Yield  = "Inquiry or new Emotion_Concept formation",
            Notes  = "Appraisal '" + App.Formal_Object + "' with arousal " + Effective_Affect.Arousal + " did not match Concept_Lexicon"
        )
        Self.Open_Tensions = Self.Open_Tensions.Append(Open_Affect)
        Return Open_Affect
    }

    Readiness := Action_Readiness.New(
        Posture            = Concept.Default_Posture,
        Control_Precedence = Clamp(App.Intensity * (0.6 + 0.4 * Effective_Affect.Arousal), 0.0, 1.0),
        Relational_Aim     = Concept.Relational_Aim,
        Target_Label       = App.Target.Label
    )

    Episode := Emotion_Episode.New(
        Name             = Concept.Name,
        Family           = Concept.Family,
        Appraisal_Record = App,
        Affect           = Effective_Affect,
        Readiness        = Readiness,
        Intensity        = App.Intensity
    )

    Self.Active_Episodes = Self.Active_Episodes.Append(Episode)
    Self.Baseline_Mood.Absorb(App.Valence, App.Intensity)
    Episode
}

// --- 6.4 Compound Composition & Ambivalence Preservation ---

Relation Emotion_Episode.Compound(Other: Emotion_Episode) -> Any {
    "Compose two intersecting emotion branches into a compound episode, or preserve Ambivalence as a Productive_Stall"
    Contract = [
        "Never cancel opposing valences toward the same target to zero; emit Productive_Stall(Ambivalence)",
        "Only compose explicitly defined branch intersections (Action + Event)"
    ]

    Same_Target := Self.Appraisal_Record.Target.Label == Other.Appraisal_Record.Target.Label
    Opposing    := (Self.Appraisal_Record.Valence * Other.Appraisal_Record.Valence) < 0

    // Explicit OCC Compound Pairings (Action + Event)
    Pair_Name := When Self.Name + "+" + Other.Name {
        "Reproach+Distress",  "Distress+Reproach"  => "Anger"
        "Admiration+Joy",     "Joy+Admiration"     => "Gratitude"
        "Shame+Distress",     "Distress+Shame"     => "Remorse"
        "Pride+Joy",          "Joy+Pride"          => "Gratification"
        Else                                       => Null
    }

    If Pair_Name != Null {
        Compound_Formal := When Pair_Name {
            "Anger"         => "Blameworthy_Harm"
            "Gratitude"     => "Praiseworthy_Benefit"
            "Remorse"       => "Self_Caused_Harm"
            Else            => "Self_Earned_Benefit"
        }
        Compound_Posture := When Pair_Name {
            "Anger"         => "Oppose"
            "Gratitude"     => "Approach"
            "Remorse"       => "Repair"
            Else            => "Savor"
        }
        Combined_Val := Clamp((Self.Appraisal_Record.Valence + Other.Appraisal_Record.Valence) / 2.0, -1.0, 1.0)
        Combined_Int := Clamp((Self.Intensity + Other.Intensity) * 0.65, 0.0, 1.0)
        Combined_Ar  := Clamp((Self.Affect.Arousal + Other.Affect.Arousal) * 0.6, 0.0, 1.0)

        Comp_App := Appraisal.New(
            Target        = Self.Appraisal_Record.Target,
            Focus         = Self.Appraisal_Record.Focus,
            Branch        = "Compound",
            Formal_Object = Compound_Formal,
            Valence       = Combined_Val,
            Intensity     = Combined_Int,
            Note          = "Compounded from " + Self.Name + " and " + Other.Name
        )
        Comp_Affect := Core_Affect.New(Valence = Combined_Val, Arousal = Combined_Ar, Source_Hint = "Compound:" + Pair_Name)
        Comp_Ready  := Action_Readiness.New(
            Posture            = Compound_Posture,
            Control_Precedence = Clamp(Combined_Int * 1.1, 0.0, 1.0),
            Relational_Aim     = "Act on intersecting standard and goal appraisal",
            Target_Label       = Self.Appraisal_Record.Target.Label
        )
        Return Emotion_Episode.New(
            Name             = Pair_Name,
            Family           = "Compound",
            Appraisal_Record = Comp_App,
            Affect           = Comp_Affect,
            Readiness        = Comp_Ready,
            Intensity        = Combined_Int,
            Components       = [Self, Other]
        )
    }

    If Same_Target and Opposing {
        Return Productive_Stall(
            Reason = "Ambivalence",
            Yield  = "Simultaneous opposing appraisals preserved without false cancellation",
            Notes  = Self.Name + " (" + Self.Appraisal_Record.Focus.Name + ") vs. " + Other.Name + " (" + Other.Appraisal_Record.Focus.Name + ") on " + Self.Appraisal_Record.Target.Label
        )
    }

    Stall(
        Reason = "Non_Composable_Episodes",
        Source = "Emotion_Episode.Compound",
        Detail = "No declared compound rule combines " + Self.Name + " with " + Other.Name
    )
}

// --- 6.5 Primary Submodule Entry Point ---

Relation Affective_Core.Process_Encounter(Target: Target_Object) -> Record : Write {
    "Run a full appraisal, construction, compounding, and ambivalence-check cycle for one Target"
    Contract = [
        "Evaluates Target against every compatible registered Concern",
        "Automatically evaluates Linked_Event on Action_Target and attempts Compound composition",
        "Preserves coexisting opposing appraisals as Productive_Stall(Ambivalence)"
    ]

    Needed_Kind := If Target.Is_Lineage(Event_Target) { "Goal" }
        Else If Target.Is_Lineage(Action_Target)      { "Standard" }
        Else                                          { "Attitude" }

    Created_Episodes := []
    New_Tensions     := []

    // 1. Primary branch appraisal across all compatible concerns
    Self.Concerns.Each(C) {
        If C.Kind == Needed_Kind {
            App := Self.Appraise(Target, C)
            If App.Intensity > 0.05 {
                Result := Self.Construct_Episode(App)
                If Result.Inspect().Kind == "Productive_Stall" {
                    New_Tensions = New_Tensions.Append(Result)
                } Else {
                    Created_Episodes = Created_Episodes.Append(Result)
                }
            }
        }
    }

    // 2. If Action_Target carries a Linked_Event, appraise Goal concerns and attempt Compounding
    If Target.Is_Lineage(Action_Target) and Target.Linked_Event != Null {
        Event_Episodes := []
        Self.Concerns.Each(C) {
            If C.Kind == "Goal" {
                Ev_App := Self.Appraise(Target.Linked_Event, C)
                If Ev_App.Intensity > 0.05 {
                    Ev_Res := Self.Construct_Episode(Ev_App)
                    If Ev_Res.Inspect().Kind == "Productive_Stall" {
                        New_Tensions = New_Tensions.Append(Ev_Res)
                    } Else {
                        Event_Episodes = Event_Episodes.Append(Ev_Res)
                        Created_Episodes = Created_Episodes.Append(Ev_Res)
                    }
                }
            }
        }

        // Compose compatible Action + Event pairs
        Created_Episodes.Each(A_Ep) {
            If A_Ep.Appraisal_Record.Branch == "Action" {
                Event_Episodes.Each(E_Ep) {
                    Comp := Try { A_Ep.Compound(E_Ep) } On_Stall { Null }
                    If Comp != Null {
                        If Comp.Inspect().Kind == "Productive_Stall" {
                            Self.Open_Tensions = Self.Open_Tensions.Append(Comp)
                            New_Tensions = New_Tensions.Append(Comp)
                        } Else {
                            Self.Active_Episodes = Self.Active_Episodes.Append(Comp)
                            Created_Episodes = Created_Episodes.Append(Comp)
                        }
                    }
                }
            }
        }
    }

    // 3. Detect Ambivalence among opposing episodes targeting the same Target
    Created_Episodes.Each(E1, I) {
        Created_Episodes.Each(E2, J) {
            If J > I and E1.Appraisal_Record.Target.Label == E2.Appraisal_Record.Target.Label {
                Opposing := (E1.Appraisal_Record.Valence * E2.Appraisal_Record.Valence) < 0
                Strong   := E1.Intensity >= Self.Ambivalence_Threshold and E2.Intensity >= Self.Ambivalence_Threshold
                If Opposing and Strong {
                    Tension := Productive_Stall(
                        Reason = "Ambivalence",
                        Yield  = "Coexisting opposing values on '" + E1.Appraisal_Record.Target.Label + "'",
                        Notes  = E1.Name + " (" + E1.Appraisal_Record.Focus.Name + ") coexists with " + E2.Name + " (" + E2.Appraisal_Record.Focus.Name + ")"
                    )
                    Self.Open_Tensions = Self.Open_Tensions.Append(Tension)
                    New_Tensions = New_Tensions.Append(Tension)
                }
            }
        }
    }

    (
        Episodes          = Created_Episodes,
        Tensions          = New_Tensions,
        Dominant_Posture  = Self.Dominant_Posture(),
        Mood_Snapshot     = Self.Baseline_Mood.Snapshot(Label = "Post_Encounter")
    )
}

// --- 6.6 Regulation, Orientation & Temporal Decay ---

Relation Affective_Core.Regulate(
    Episode      : Emotion_Episode,
    Strategy     : Text,
    New_Focus    : Concern? = Null,
    Scale_Factor : Number   = 0.6
) -> Record : Write {
    "Apply a closed-loop coping or regulation strategy to an active Emotion_Episode"
    Contract = [
        "Scale_Shift reduces control precedence without erasing the underlying Formal_Object",
        "Contain holds tension open without executing outward action readiness",
        "Reappraise re-evaluates the exact same Target through New_Focus"
    ]

    When Strategy {
        "Reappraise" => {
            Must New_Focus != Null Else "Strategy 'Reappraise' requires New_Focus"
            Episode.Status = "Regulated"
            Re_App := Self.Appraise(Episode.Appraisal_Record.Target, New_Focus)
            Updated := Self.Construct_Episode(Re_App)
            (Strategy = "Reappraise", Prior = Episode, Result = Updated)
        }
        "Scale_Shift" => {
            Must Scale_Factor > 0.0 and Scale_Factor <= 1.0 Else "Scale_Factor must lie in (0.0, 1.0]"
            Episode.Intensity = Clamp(Episode.Intensity * Scale_Factor, 0.0, 1.0)
            Episode.Readiness = Action_Readiness.New(
                Posture            = Episode.Readiness.Posture,
                Control_Precedence = Clamp(Episode.Readiness.Control_Precedence * Scale_Factor, 0.0, 1.0),
                Relational_Aim     = Episode.Readiness.Relational_Aim + " (contextualized by scale shift)",
                Target_Label       = Episode.Readiness.Target_Label
            )
            Episode.Status = "Regulated"
            (Strategy = "Scale_Shift", Prior = Episode, Result = Episode)
        }
        "Contain" => {
            Episode.Readiness = Action_Readiness.New(
                Posture            = "Hold_Open",
                Control_Precedence = Clamp(Episode.Readiness.Control_Precedence * 0.5, 0.0, 1.0),
                Relational_Aim     = "Hold emotional signal in awareness without premature action",
                Target_Label       = Episode.Readiness.Target_Label
            )
            Episode.Status = "Regulated"
            (Strategy = "Contain", Prior = Episode, Result = Episode)
        }
        "Express" => {
            Episode.Intensity = Clamp(Episode.Intensity * 0.4, 0.0, 1.0)
            Episode.Status    = If Episode.Intensity < 0.15 { "Resolved" } Else { "Lingering" }
            Self.Baseline_Mood.Drift(0.2)
            (Strategy = "Express", Prior = Episode, Result = Episode)
        }
        Else => Stall(
            Reason = "Unknown_Strategy",
            Source = "Affective_Core.Regulate",
            Detail = "Strategy must be one of: Reappraise, Scale_Shift, Contain, Express"
        )
    }
}

Relation Affective_Core.Dominant_Posture() -> Action_Readiness? : Read {
    "Return the Action_Readiness with the highest Control_Precedence among active/regulated episodes"
    Best := Null
    Self.Active_Episodes.Each(Ep) {
        If Ep.Status == "Active" or Ep.Status == "Regulated" {
            If Best == Null or Ep.Readiness.Control_Precedence > Best.Control_Precedence {
                Best = Ep.Readiness
            }
        }
    }
    Best
}

Relation Affective_Core.Decay_Step() -> Affective_Core : Write {
    "Advance emotional state by one discrete time step without requiring a host Clock"
    Self.Active_Episodes.Each(Ep) {
        If Ep.Status == "Active" or Ep.Status == "Regulated" {
            Ep.Intensity = Clamp(Ep.Intensity - Self.Decay_Rate, 0.0, 1.0)
            If Ep.Intensity < 0.10 {
                Ep.Status = "Resolved"
            } Else If Ep.Intensity < 0.25 {
                Ep.Status = "Lingering"
            }
        }
    }
    Self.Baseline_Mood.Drift(0.1)
    Self
}

// --- 6.7 Optional Guided Semantic Interface ---

Relation Affective_Core.Interpret_Cue(Cue_Text: Text) -> Semantic_Proposal : Read, Guided {
    "In Guided mode, propose a typed Target_Object and Concern mapping from natural-language cues without mutating state"
    Contract = [
        "Must return a boxed Semantic_Proposal awaiting explicit .Accept()",
        "Must respect Boundary.Does_Not_Grant (no clinical diagnosis or claimed felt qualia)"
    ]

    Semantic_Proposal(
        Source_Text = Cue_Text,
        Candidate   = -> Self.Process_Encounter,
        Confidence  = "Pending_Evaluation",
        Rationale   = "Interpret cue against registered Concerns and Target_Object subtypes before execution"
    )
}
```

---

## Section 7.0: Precise English Surface (v6 CNL Forms)

Conforming to Uypocode v6 Section 4.0, these controlled English forms compile deterministically into `Emotions` operations without generating a `Semantic_Proposal`:

| Precise English Form | Canonical v6 Compilation |
| :--- | :--- |
| *"Import Emotions version 1.0.0."* | `Import Emotions@"1.0.0"` |
| *"Create `<Core>` as a default affective core [owned by `<Mind>`]."* | `<Core> := Emotions.Default_Affective_Core([Owner = -> <Mind>])` |
| *"Register a `<Kind>` concern `<Name>` on `<Core>` with importance `<N>`."* | `<Core>.Register_Concern(Emotions.Concern.New(Name = "<Name>", Kind = "<Kind>", Importance = <N>))` |
| *"Process `<Target>` through `<Core>`."* | `<Core>.Process_Encounter(<Target>)` |
| *"Compound `<Ep1>` with `<Ep2>`."* | `<Ep1>.Compound(<Ep2>)` |
| *"Regulate `<Ep>` on `<Core>` using `<Strategy>` [with focus `<Focus>`]."* | `<Core>.Regulate(Episode = <Ep>, Strategy = "<Strategy>"[, New_Focus = <Focus>])` |
| *"Advance `<Core>` by one decay step."* | `<Core>.Decay_Step()` |
| *"What is the dominant posture of `<Core>`?"* | `<Core>.Dominant_Posture()` |

---

## Section 8.0: Submodule Integration & Worked Example

### 8.1 Mounting `Emotions` Inside Any General Mind Model
Because `Emotions` has zero dependencies, any future mind dictionary simply imports it and composes `Affective_Core` as a typed field:

```uypocode
Import Emotions@"1.0.0"

Structure General_Mind : Extensible {
    "Reusable mind prototype with a mounted emotional processing submodule"
    Name    : Text
    Affect  : Emotions.Affective_Core
    Beliefs : List<Text> = []
}

Relation General_Mind.Encounter(Target: Emotions.Target_Object) -> Record : Write {
    "Delegate emotional appraisal and readiness generation to the Affect submodule"
    Self.Affect.Process_Encounter(Target)
}
```

### 8.2 Worked Trace: Compound Emotion, Ambivalence & Reappraisal

```uypocode
Import Emotions@"1.0.0"

// 1. Initialize an independent emotional processing submodule
Core := Emotions.Default_Affective_Core()
Core.Register_Concern(Emotions.Concern.New(Name = "Fairness",  Kind = "Standard", Importance = 0.9))
Core.Register_Concern(Emotions.Concern.New(Name = "Safety",    Kind = "Goal",     Importance = 0.8))
Core.Register_Concern(Emotions.Concern.New(Name = "Autonomy",  Kind = "Goal",     Importance = 0.85))
Core.Register_Concern(Emotions.Concern.New(Name = "Belonging", Kind = "Goal",     Importance = 0.80))

// 2. Scenario A — Compound Emotion (Reproach + Distress -> Anger)
Broken_Promise_Impact := Emotions.Event_Target.New(
    Label        = "Canceled_Agreement",
    Desirability = -0.8,
    Status       = "Actual"
)
Broken_Promise := Emotions.Action_Target.New(
    Label            = "Canceled_Agreement",
    Actor            = "Other",
    Praiseworthiness = -0.9,
    Intentionality   = 1.0,
    Linked_Event     = Broken_Promise_Impact
)

Res_A := Core.Process_Encounter(Broken_Promise)
// -> Generates: Reproach (Action), Distress (Event), and Compound Anger (Posture = "Oppose")
// -> Mood shifts negative; Dominant_Posture() returns Oppose with elevated Control_Precedence

// 3. Scenario B — Ambivalence Preserved as Productive_Stall
// A sudden solo relocation fulfills Autonomy (+0.8) while thwarting Belonging (-0.7)
Solo_Move_A := Emotions.Event_Target.New(Label = "Solo_Relocation", Desirability =  0.8)
Solo_Move_B := Emotions.Event_Target.New(Label = "Solo_Relocation", Desirability = -0.7)

Ep_Joy  := Core.Construct_Episode(Core.Appraise(Solo_Move_A, Core.Concerns[2])) // Focus: Autonomy -> Joy
Ep_Loss := Core.Construct_Episode(Core.Appraise(Solo_Move_B, Core.Concerns[3])) // Focus: Belonging -> Distress
Tension := Ep_Joy.Compound(Ep_Loss)
// -> Returns Productive_Stall(Reason = "Ambivalence", ...)
// -> Neither Joy nor Distress is erased or averaged to 0.0

// 4. Scenario C — Closed-Loop Regulation via Scale_Shift + Snapshot Audit
Before_Reg := Core.Snapshot(Label = "Pre_Regulation")
Anger_Ep   := Res_A.Episodes[2]
Reg_Out    := Core.Regulate(Episode = Anger_Ep, Strategy = "Scale_Shift", Scale_Factor = 0.5)
// -> Anger_Ep.Intensity and Control_Precedence drop by 50%; Formal_Object ("Blameworthy_Harm") stays intact

Core.Decay_Step()
```

---

**End of Uypocode Emotions Dictionary v1.0**