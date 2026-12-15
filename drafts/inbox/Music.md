Import Emotions@"1.0.0"

Dictionary Music {
    "Offline audio-to-emotion interpretation bridge uniting Python MIR extraction with relational Uypocode Emotions"
    Version  = "1.0.0"
    Language = "6.0"
    Mode     = Strict
    Depends  = [Emotions@"1.0.0"]
    Requires = []
    Exports  = [
        // Layer 1 & 2: Offline Python MIR Contracts
        Audio_Source, Frame_Features, Stem_Profile, Lyric_Span, Audio_Analysis_Bundle,

        // Layer 3: Musical Macro-Structure & Expectancy
        Expectancy_State, Section_Event, Musical_Work, Listening_Profile,
        Section_Interpretation, Work_Interpretation,

        // Composable Interpreter
        Music_Interpreter,

        // Pure Psychoacoustic & Factory Helpers
        Default_Musical_Concerns, Default_Music_Interpreter,
        Estimate_Acoustic_Affect, Compute_Tension_Index, Compute_Unexpectedness,
        Classify_Vocal_Texture
    ]

    Boundary {
        Models = "Offline vectorized MIR feature ingestion, macroscale musical segmentation, expectancy-driven tension/release modeling, cross-channel acoustic-vs-lyrical friction, and OCC emotional appraisal via Emotions@1.0.0"
        Does_Not_Grant = [
            "Biological_Hearing",
            "Somatic_Sub_Bass_Resonance",
            "Phenomenal_Musical_Qualia",
            "Real_Time_Low_Latency_DSP",
            "Sample_By_Sample_Pure_Python_DSP",
            "Autonomous_Aesthetic_Consciousness"
        ]
    }
}

Structure Audio_Source : Read_Only {
    "Metadata provenance for an offline audio file loaded via soundfile / PyAV"
    Title        : Text
    Artist       : Text   = "Unknown"
    File_Path    : Text   = ""
    Format       : Text   = "WAV"       // "WAV" | "FLAC" | "OGG" | "MP3"
    Sample_Rate  : Number = 44100       // Hz
    Duration_Sec : Number = 0.0
    Channels     : Number = 2
}

Structure Frame_Features : Read_Only {
    "Aggregated vectorized MIR statistics over a time window (librosa / SciPy output)"
    Start_Sec           : Number
    End_Sec             : Number
    Tempo_BPM           : Number = 120.0 // Estimated local tempo (librosa.beat)
    RMS_Energy          : Number = 0.5   // Normalized loudness energy [0.0, 1.0]
    Dynamic_Range       : Number = 0.5   // Contrast between quiet and peak frames [0.0, 1.0]
    Spectral_Centroid   : Number = 0.5   // Normalized brightness (dark -> bright) [0.0, 1.0]
    Spectral_Flux       : Number = 0.3   // Rate of spectral change / turbulence [0.0, 1.0]
    Spectral_Flatness   : Number = 0.2   // Tonal (0.0) vs. noisy/distorted (1.0) [0.0, 1.0]
    Onset_Density       : Number = 0.4   // Rhythmic busyness / attacks per beat [0.0, 1.0]
    Beat_Stability      : Number = 0.7   // Pulse regularity / groove lock [0.0, 1.0]
    Mode_Valence_Hint   : Number = 0.0   // Major (+1.0) vs. minor/modal (-1.0) chroma proxy [-1.0, 1.0]
    Harmonic_Dissonance : Number = 0.2   // Roughness / tonal instability from chroma/CQT [0.0, 1.0]
    Percussive_Ratio    : Number = 0.4   // HPSS percussive share vs. harmonic [0.0, 1.0]
    Low_End_Weight      : Number = 0.5   // Sub-bass + bass band energy share [0.0, 1.0]
}

Structure Stem_Profile : Read_Only {
    "Relative energy distribution from offline neural source separation (e.g., torchaudio / Demucs)"
    Vocals_Energy : Number = 0.0         // [0.0, 1.0]
    Drums_Energy  : Number = 0.0         // [0.0, 1.0]
    Bass_Energy   : Number = 0.0         // [0.0, 1.0]
    Other_Energy  : Number = 0.0         // Guitars, keys, synths, strings [0.0, 1.0]
    Vocal_Roughness : Number = 0.0       // Spectral flatness / distortion on isolated vocal stem [0.0, 1.0]
    Vocal_Pitch_Var : Number = 0.3       // Pitch contour expressivity (f0 variance) [0.0, 1.0]
}

Structure Lyric_Span : Read_Only {
    "Time-aligned lyrical segment from Whisper transcription or supplied lyric sheet"
    Start_Sec         : Number
    End_Sec           : Number
    Text_Content      : Text
    Delivery_Tag      : Text   = "Clean" // "Spoken" | "Whispered" | "Clean" | "Rapped" | "Harsh" | "Layered"
    Semantic_Valence  : Number = 0.0     // [-1.0, 1.0] populated by Guided pass or annotation
    Semantic_Gravity  : Number = 0.5     // Emotional weight / seriousness [0.0, 1.0]
    Agency_Stance     : Text   = "Neutral" // "Defiant" | "Vulnerable" | "Detached" | "Playful" | "Accusatory" | "Neutral"
    Annotated         : Boolean = False  // False until lyrics have been semantically evaluated
}

Structure Audio_Analysis_Bundle : Read_Only {
    "Complete offline handoff packet produced by the Python MIR backend"
    Source         : Audio_Source
    Global_BPM     : Number
    Key_Estimate   : Text               // e.g., "D_Minor", "F_Major", "Atonal"
    Windows        : List<Frame_Features>
    Stems          : List<Stem_Profile> = [] // Optional 1:1 aligned with Windows
    Lyrics         : List<Lyric_Span>   = []
    Extractor_Note : Text               = "Python offline MIR bundle (soundfile + librosa)"
}

Structure Expectancy_State {
    "Running musical prediction model tracking harmonic/rhythmic inertia across sections (ITPRA proxy)"
    Expected_Energy    : Number = 0.4   // Rolling expectation of loudness [0.0, 1.0]
    Expected_Tempo     : Number = 120.0 // Rolling tempo baseline (BPM)
    Expected_Tension   : Number = 0.3   // Accumulated unresolved tension [0.0, 1.0]
    Expected_Valence   : Number = 0.0   // Expected tonal climate [-1.0, 1.0]
    Unresolved_Debt    : Number = 0.0   // Tension carried forward awaiting cadence/drop [0.0, 1.0]
}

Structure Section_Event : Read_Only {
    "Coarse-grained structural unit of a song (Intro, Verse, Chorus, Bridge, Breakdown, Drop, Outro)"
    Section_Index   : Number
    Label           : Text              // e.g., "Intro", "Verse_1", "Chorus_1", "Breakdown", "Outro"
    Features        : Frame_Features
    Stems           : Stem_Profile? = Null
    Lyrics          : Lyric_Span?   = Null
    Tension_Index   : Number        = 0.0 // [0.0, 1.0]
    Unexpectedness  : Number        = 0.0 // Prediction error against Expectancy_State [0.0, 1.0]
    Resolution_Delta: Number        = 0.0 // Positive = tension released; Negative = tension escalated [-1.0, 1.0]
    Vocal_Texture   : Text          = "Instrumental"
}

Structure Listening_Profile : Read_Only {
    "Configures how an AI listener weights structural, timbral, and lyrical cues"
    Name                : Text   = "Balanced_Analytical"
    Acoustic_Weight     : Number = 0.55 // Relative salience of sound structure [0.0, 1.0]
    Lyric_Weight        : Number = 0.45 // Relative salience of lyrical semantics [0.0, 1.0]
    Friction_Threshold  : Number = 0.30 // Min opposing magnitude to flag acoustic-vs-lyric irony
    Novelty_Appetite    : Number = 0.65 // Shifts attitude toward high-unexpectedness passages [0.0, 1.0]
}

Structure Section_Interpretation : Read_Only {
    "Emotional and structural output for one musical section"
    Section           : Section_Event
    Acoustic_Affect   : Emotions.Core_Affect
    Episodes          : List<Emotions.Emotion_Episode>
    Tensions          : List<Any>       // Productive_Stall list (Ambivalence, Cross_Channel_Friction)
    Dominant_Posture  : Emotions.Action_Readiness?
    Mood_After        : Any             // Snapshot of Emotions.Mood after this section
}

Structure Work_Interpretation : Read_Only {
    "Full temporal emotional arc across an entire track"
    Source              : Audio_Source
    Section_Results     : List<Section_Interpretation>
    Overall_Mood_Arc    : List<Record>  // [(Section, Valence, Arousal), ...]
    Persistent_Tensions : List<Any>     // Unresolved Productive_Stalls across the work
    Dominant_Final_Mood : Any
    Epistemic_Boundary  : Any = Productive_Stall(
        Reason = "Perceived_Vs_Felt",
        Yield  = "Distinguishes acoustic/lyrical emotional structure from biological felt experience",
        Notes  = "Signals were parsed offline via MIR + OCC appraisal without claiming auditory qualia"
    )
}

Structure Music_Interpreter : Extensible {
    "Stateful AI music-listening module composing Emotions.Affective_Core with musical expectancy"
    Name        : Text                = "Default_Music_AI"
    Profile     : Listening_Profile
    Affect      : Emotions.Affective_Core
    Expectancy  : Expectancy_State
    History     : List<Work_Interpretation> = []
}

Function Clamp_Val(Val: Number, Lo: Number, Hi: Number) -> Number {
    "Restrict Val to inclusive range [Lo, Hi]"
    If Val < Lo { Lo }
    Else If Val > Hi { Hi }
    Else { Val }
}

Function Default_Musical_Concerns() -> List<Emotions.Concern> {
    "Baseline Goal, Standard, and Attitude concerns that give musical structure emotional weight"
    [
        // Goals -> evaluate Event_Targets (expectancy, tension, drops, cadences)
        Emotions.Concern.New(
            Name        = "Harmonic_And_Structural_Resolution",
            Kind        = "Goal",
            Importance  = 0.80,
            Polarity    = "Desired",
            Description = "Desire for accumulated musical tension to resolve meaningfully"
        ),
        Emotions.Concern.New(
            Name        = "Rhythmic_Coherence",
            Kind        = "Goal",
            Importance  = 0.65,
            Polarity    = "Desired",
            Description = "Entrainment with steady or deliberately structured groove"
        ),
        // Standards -> evaluate Action_Targets (compositional & vocal craft/honesty)
        Emotions.Concern.New(
            Name        = "Artistic_Craft_And_Honesty",
            Kind        = "Standard",
            Importance  = 0.75,
            Polarity    = "Desired",
            Description = "Valuation of deliberate arrangement, restraint, and structural coherence"
        ),
        // Attitudes -> evaluate Entity_Targets (timbre, sonic atmosphere, lyrical object)
        Emotions.Concern.New(
            Name        = "Sonic_Texture_Affinity",
            Kind        = "Attitude",
            Importance  = 0.70,
            Polarity    = "Desired",
            Description = "Aesthetic orientation toward timbre, harmonic color, and vocal grain"
        )
    ]
}

Function Default_Music_Interpreter(Name: Text = "Entity_Listener") -> Music_Interpreter {
    "Create a ready-to-run AI music interpreter backed by Emotions@1.0.0"
    Core := Emotions.Default_Affective_Core()
    Default_Musical_Concerns().Each(C) {
        Core.Register_Concern(C)
    }

    Music_Interpreter.New(
        Name       = Name,
        Profile    = Listening_Profile.New(),
        Affect     = Core,
        Expectancy = Expectancy_State.New()
    )
}

Function Compute_Tension_Index(Feat: Frame_Features) -> Number {
    "Estimate structural musical tension [0.0, 1.0] from dissonance, spectral flux, noise, and instability"
    Raw := (Feat.Harmonic_Dissonance * 0.40)
         + (Feat.Spectral_Flux * 0.25)
         + (Feat.Spectral_Flatness * 0.20)
         + ((1.0 - Feat.Beat_Stability) * 0.15)
    Clamp_Val(Raw, 0.0, 1.0)
}

Function Compute_Unexpectedness(Feat: Frame_Features, Exp: Expectancy_State) -> Number {
    "Measure prediction error [0.0, 1.0] against rolling musical expectancy"
    Energy_Jump  := (Feat.RMS_Energy - Exp.Expected_Energy).Abs()
    Tempo_Jump   := Clamp_Val((Feat.Tempo_BPM - Exp.Expected_Tempo).Abs() / 60.0, 0.0, 1.0)
    Tension_Jump := (Compute_Tension_Index(Feat) - Exp.Expected_Tension).Abs()
    Clamp_Val((Energy_Jump * 0.45) + (Tempo_Jump * 0.25) + (Tension_Jump * 0.30), 0.0, 1.0)
}

Function Estimate_Acoustic_Affect(Feat: Frame_Features, Stems: Stem_Profile? = Null) -> Emotions.Core_Affect {
    "Map offline MIR features to a low-dimensional Core_Affect prior (Valence x Arousal)"
    Contract = [
        "Arousal derives primarily from RMS energy, normalized tempo, onset density, and spectral flux",
        "Valence derives from mode proxy, brightness, groove lock, and inverse dissonance/roughness",
        "Acoustic valence is a structural prior, never a final claim over lyrical meaning"
    ]

    Tempo_Norm := Clamp_Val((Feat.Tempo_BPM - 60.0) / 120.0, 0.0, 1.0)
    Arousal := Clamp_Val(
        (Feat.RMS_Energy * 0.35)
        + (Tempo_Norm * 0.25)
        + (Feat.Onset_Density * 0.20)
        + (Feat.Spectral_Flux * 0.10)
        + (Feat.Spectral_Centroid * 0.10),
        0.0, 1.0
    )

    Vocal_Grit := If Stems != Null { Stems.Vocal_Roughness } Else { 0.0 }

    Valence := Clamp_Val(
        (Feat.Mode_Valence_Hint * 0.45)
        + ((Feat.Spectral_Centroid - 0.5) * 0.35)
        + ((Feat.Beat_Stability - 0.5) * 0.25)
        - (Feat.Harmonic_Dissonance * 0.35)
        - (Feat.Spectral_Flatness * 0.20)
        - (Vocal_Grit * 0.15),
        -1.0, 1.0
    )

    Emotions.Core_Affect.New(
        Valence     = Valence,
        Arousal     = Arousal,
        Source_Hint = "MIR_Acoustic_Prior"
    )
}

Function Classify_Vocal_Texture(Stems: Stem_Profile?, Lyric: Lyric_Span?) -> Text {
    "Classify vocal delivery texture from isolated stem roughness/energy and lyric metadata"
    If Stems == Null and Lyric == Null { Return "Instrumental" }
    If Lyric != Null and Lyric.Delivery_Tag != "" { Return Lyric.Delivery_Tag }
    If Stems != Null {
        If Stems.Vocals_Energy < 0.08 { Return "Instrumental" }
        If Stems.Vocal_Roughness >= 0.65 { Return "Harsh" }
        If Stems.Vocals_Energy < 0.30 { Return "Whispered" }
        If Stems.Vocal_Pitch_Var < 0.15 { Return "Spoken" }
        Return "Clean"
    }
    "Instrumental"
}

// --- 4.1 Python MIR Host Boundary (Offline Only) ---

Relation Music_Interpreter.Ingest_Offline_Audio(
    File_Path      : Text,
    Include_Stems  : Boolean = True,
    Run_Whisper    : Boolean = True
) -> Audio_Analysis_Bundle : External("File_Read", "External_Tool") {
    "Invoke offline Python MIR backend (soundfile + librosa + optional Demucs/Whisper) to build an Audio_Analysis_Bundle"
    Contract = [
        "MUST execute offline vectorized DSP/MIR; MUST NOT schedule real-time low-latency audio callbacks",
        "MUST stall with Missing_Capability if Host lacks File_Read or External_Tool rather than inventing acoustic metrics",
        "Returned Frame_Features and Stem_Profile fields MUST be normalized to declared bounds"
    ]
    Must File_Path.Length() > 0 Else "Audio File_Path cannot be empty"
    // Delegated to Host Python extractor; returns populated Audio_Analysis_Bundle
}

// --- 4.2 Expectancy Update & Section Construction ---

Relation Music_Interpreter.Build_Section(
    Index  : Number,
    Label  : Text,
    Feat   : Frame_Features,
    Stems  : Stem_Profile? = Null,
    Lyric  : Lyric_Span?   = Null
) -> Section_Event : Write {
    "Coarse-grain one MIR window + optional stems/lyrics into a Section_Event and update rolling Expectancy_State"
    Tension := Compute_Tension_Index(Feat)
    Unexp   := Compute_Unexpectedness(Feat, Self.Expectancy)

    // Positive delta when prior accumulated tension drops; negative when tension climbs
    Res_Delta := Clamp_Val(Self.Expectancy.Expected_Tension - Tension, -1.0, 1.0)

    // Update rolling expectancy with smooth inertia
    Self.Expectancy.Expected_Energy  = (Self.Expectancy.Expected_Energy * 0.6) + (Feat.RMS_Energy * 0.4)
    Self.Expectancy.Expected_Tempo   = (Self.Expectancy.Expected_Tempo * 0.7) + (Feat.Tempo_BPM * 0.3)
    Self.Expectancy.Expected_Tension = (Self.Expectancy.Expected_Tension * 0.5) + (Tension * 0.5)

    If Res_Delta < 0.0 {
        Self.Expectancy.Unresolved_Debt = Clamp_Val(Self.Expectancy.Unresolved_Debt + (0.0 - Res_Delta) * 0.7, 0.0, 1.0)
    } Else {
        Self.Expectancy.Unresolved_Debt = Clamp_Val(Self.Expectancy.Unresolved_Debt - (Res_Delta * 0.8), 0.0, 1.0)
    }

    Section_Event.New(
        Section_Index    = Index,
        Label            = Label,
        Features         = Feat,
        Stems            = Stems,
        Lyrics           = Lyric,
        Tension_Index    = Tension,
        Unexpectedness   = Unexp,
        Resolution_Delta = Res_Delta,
        Vocal_Texture    = Classify_Vocal_Texture(Stems, Lyric)
    )
}

// --- 4.3 Mapping Music to OCC Targets (Emotions@1.0.0 Bridge) ---

Relation Music_Interpreter.Map_Section_To_Targets(Sec: Section_Event) -> Record : Read {
    "Translate one Section_Event into typed OCC targets: Musical Event, Compositional Action, Sonic Entity, and optional Lyric Event"
    Contract = [
        "Expectancy/tension dynamics map to Emotions.Event_Target (appraised against Goal concerns)",
        "Arrangement/delivery craft maps to Emotions.Action_Target (appraised against Standard concerns)",
        "Timbral atmosphere maps to Emotions.Entity_Target (appraised against Attitude concerns)",
        "Annotated lyrics map to a parallel Event_Target on the same section label to expose cross-channel irony"
    ]

    Ac_Aff := Estimate_Acoustic_Affect(Sec.Features, Sec.Stems)

    // 1. Structural Expectancy -> Event_Target (Prospect / Resolution / Threat)
    Event_Status := If Sec.Resolution_Delta >= 0.20 { "Confirmed" }
        Else If Sec.Resolution_Delta <= -0.25       { "Prospective" }
        Else If Sec.Tension_Index >= 0.70           { "Actual" }
        Else                                        { "Actual" }

    // High release feels desirable; escalating unresolved tension reads as prospective threat/dread
    Event_Desire := Clamp_Val(
        (Sec.Resolution_Delta * 0.65)
        + (Ac_Aff.Valence * 0.35)
        - (Sec.Tension_Index * 0.25),
        -1.0, 1.0
    )

    Acoustic_Event := Emotions.Event_Target.New(
        Label           = Sec.Label,
        Proximity       = 1.0,
        Unexpectedness  = Sec.Unexpectedness,
        Desirability    = Event_Desire,
        Likelihood      = Clamp_Val(0.5 + (0.5 * Sec.Features.Beat_Stability), 0.0, 1.0),
        Status          = Event_Status,
        Effort_Invested = Self.Expectancy.Unresolved_Debt,
        Affected_Party  = "Self"
    )

    // 2. Compositional & Vocal Craft -> Action_Target (Admiration / Reproach + Linked Compound)
    // Dynamic range, deliberate contrast, and controlled groove score craft positively
    Craft_Score := Clamp_Val(
        ((Sec.Features.Dynamic_Range - 0.35) * 0.7)
        + ((Sec.Features.Beat_Stability - 0.35) * 0.5)
        + (Sec.Unexpectedness * Self.Profile.Novelty_Appetite * 0.4),
        -1.0, 1.0
    )

    Craft_Action := Emotions.Action_Target.New(
        Label            = Sec.Label + "_Arrangement",
        Proximity        = 0.9,
        Unexpectedness   = Sec.Unexpectedness,
        Actor            = "Other",
        Praiseworthiness = Craft_Score,
        Intentionality   = 0.9,
        Linked_Event     = Acoustic_Event
    )

    // 3. Timbral & Harmonic Texture -> Entity_Target (Love / Interest / Disgust)
    Texture_Appeal := Clamp_Val(
        (Ac_Aff.Valence * 0.6)
        + ((1.0 - Sec.Features.Spectral_Flatness) * 0.25)
        + (Sec.Unexpectedness * (Self.Profile.Novelty_Appetite - 0.5) * 0.4),
        -1.0, 1.0
    )

    Timbre_Entity := Emotions.Entity_Target.New(
        Label          = Sec.Label + "_Timbre",
        Proximity      = 1.0,
        Unexpectedness = Sec.Unexpectedness,
        Appealingness  = Texture_Appeal,
        Familiarity    = Clamp_Val(1.0 - Sec.Unexpectedness, 0.0, 1.0)
    )

    // 4. Optional Lyrical Channel -> Parallel Event_Target sharing Sec.Label
    Lyric_Event := If Sec.Lyrics != Null and Sec.Lyrics.Annotated {
        Emotions.Event_Target.New(
            Label           = Sec.Label,
            Proximity       = 1.0,
            Unexpectedness  = Sec.Unexpectedness * 0.5,
            Desirability    = Sec.Lyrics.Semantic_Valence,
            Likelihood      = 1.0,
            Status          = "Actual",
            Effort_Invested = Sec.Lyrics.Semantic_Gravity,
            Affected_Party  = "Self"
        )
    } Else {
        Null
    }

    (
        Acoustic_Affect = Ac_Aff,
        Acoustic_Event  = Acoustic_Event,
        Craft_Action    = Craft_Action,
        Timbre_Entity   = Timbre_Entity,
        Lyric_Event     = Lyric_Event
    )
}

// --- 4.4 Cross-Channel Friction & Section Processing ---

Relation Music_Interpreter.Detect_Channel_Friction(
    Sec            : Section_Event,
    Acoustic_Aff   : Emotions.Core_Affect
) -> Any : Write {
    "Detect irony, restrained grief, or euphoric dread when sound and lyrics pull in opposite directions"
    Contract = [
        "Never average acoustic valence and lyrical valence into 0.0 neutrality",
        "Emit Productive_Stall(Cross_Channel_Friction) when channels diverge beyond Friction_Threshold"
    ]

    If Sec.Lyrics == Null or not Sec.Lyrics.Annotated { Return Null }

    Ac_Val  := Acoustic_Aff.Valence
    Lyr_Val := Sec.Lyrics.Semantic_Valence
    Lyr_Grv := Sec.Lyrics.Semantic_Gravity
    Thresh  := Self.Profile.Friction_Threshold

    // Case A: Opposite valence poles (e.g., bright/upbeat sound + dark/painful lyrics)
    Opposing_Valence := (Ac_Val * Lyr_Val) < 0.0
        and Ac_Val.Abs() >= Thresh
        and Lyr_Val.Abs() >= Thresh

    // Case B: Suppressed-Energy Friction (quiet/calm/hollow acoustics carrying severe lyrical gravity)
    Restrained_Weight := Acoustic_Aff.Arousal < 0.35
        and Lyr_Val <= (0.0 - Thresh)
        and Lyr_Grv >= 0.70

    If Opposing_Valence {
        Stall_Val := Productive_Stall(
            Reason = "Cross_Channel_Friction",
            Yield  = "Preserved acoustic-vs-lyrical irony (e.g., euphoric dread or bittersweetness) without flattening",
            Notes  = Sec.Label + ": acoustic valence " + Ac_Val.Round(2).To_Text()
                   + " opposes lyrical valence " + Lyr_Val.Round(2).To_Text()
                   + " (" + Sec.Vocal_Texture + " delivery)"
        )
        Self.Affect.Open_Tensions = Self.Affect.Open_Tensions.Append(Stall_Val)
        Return Stall_Val
    }

    If Restrained_Weight {
        Stall_Val := Productive_Stall(
            Reason = "Restrained_Gravity",
            Yield  = "Low-arousal calm masking severe emotional weight; do not misread quietness as peace",
            Notes  = Sec.Label + ": low acoustic arousal (" + Acoustic_Aff.Arousal.Round(2).To_Text()
                   + ") paired with high lyrical gravity (" + Lyr_Grv.Round(2).To_Text() + ")"
        )
        Self.Affect.Open_Tensions = Self.Affect.Open_Tensions.Append(Stall_Val)
        Return Stall_Val
    }

    Null
}

Relation Music_Interpreter.Interpret_Section(Sec: Section_Event) -> Section_Interpretation : Write {
    "Process one musical section through Emotions.Affective_Core, updating Mood and preserving tensions"
    Mapped := Self.Map_Section_To_Targets(Sec)

    // Register raw acoustic core affect before cognitive/structural appraisal
    Self.Affect.Sense_Affect(
        Valence = Mapped.Acoustic_Affect.Valence,
        Arousal = Mapped.Acoustic_Affect.Arousal,
        Hint    = "Audio:" + Sec.Label
    )

    All_Episodes := []
    All_Tensions := []

    // 1. Process craft action + linked structural event (enables OCC Compounds like Gratitude/Admiration/Anger)
    Res_Craft := Self.Affect.Process_Encounter(Mapped.Craft_Action)
    All_Episodes = All_Episodes.Concat(Res_Craft.Episodes)
    All_Tensions = All_Tensions.Concat(Res_Craft.Tensions)

    // 2. Process timbral texture entity
    Res_Timbre := Self.Affect.Process_Encounter(Mapped.Timbre_Entity)
    All_Episodes = All_Episodes.Concat(Res_Timbre.Episodes)
    All_Tensions = All_Tensions.Concat(Res_Timbre.Tensions)

    // 3. Process parallel lyrical event if annotated
    If Mapped.Lyric_Event != Null {
        Res_Lyric := Self.Affect.Process_Encounter(Mapped.Lyric_Event)
        All_Episodes = All_Episodes.Concat(Res_Lyric.Episodes)
        All_Tensions = All_Tensions.Concat(Res_Lyric.Tensions)
    }

    // 4. Preserve cross-channel friction (acoustic vs. lyrical divergence)
    Friction := Self.Detect_Channel_Friction(Sec, Mapped.Acoustic_Affect)
    If Friction != Null {
        All_Tensions = All_Tensions.Append(Friction)
    }

    Section_Interpretation.New(
        Section          = Sec,
        Acoustic_Affect  = Mapped.Acoustic_Affect,
        Episodes         = All_Episodes,
        Tensions         = All_Tensions,
        Dominant_Posture = Self.Affect.Dominant_Posture(),
        Mood_After       = Self.Affect.Baseline_Mood.Snapshot(Label = "After_" + Sec.Label)
    )
}

// --- 4.5 Full-Track Temporal Interpreter ---

Relation Music_Interpreter.Interpret_Work(
    Bundle         : Audio_Analysis_Bundle,
    Section_Labels : List<Text> = []
) -> Work_Interpretation : Write {
    "Run chronological section-by-section interpretation over an offline Audio_Analysis_Bundle"
    Contract = [
        "Advances Emotions.Affective_Core.Decay_Step() between sections to model temporal mood inertia",
        "Preserves every Ambivalence, Cross_Channel_Friction, and Restrained_Gravity Productive_Stall",
        "Appends completed Work_Interpretation to Self.History"
    ]

    Must not Bundle.Windows.Is_Empty() Else "Audio_Analysis_Bundle.Windows cannot be empty"

    Results       := []
    Mood_Arc      := []
    Work_Tensions := []

    Bundle.Windows.Each(Win, Idx) {
        Sec_Label := If Idx < Section_Labels.Length() {
            Section_Labels.At(Idx)
        } Else {
            "Section_" + Idx.To_Text()
        }

        Stem_Item := If Idx < Bundle.Stems.Length() { Bundle.Stems.At(Idx) } Else { Null }

        // Match first Lyric_Span overlapping this window
        Lyric_Item := Null
        Bundle.Lyrics.Each(Lyr) {
            If Lyr.Start_Sec < Win.End_Sec and Lyr.End_Sec > Win.Start_Sec {
                Lyric_Item = Lyr
                Break
            }
        }

        Sec := Self.Build_Section(Idx, Sec_Label, Win, Stem_Item, Lyric_Item)
        Out := Self.Interpret_Section(Sec)

        Results       = Results.Append(Out)
        Work_Tensions = Work_Tensions.Concat(Out.Tensions)
        Mood_Arc      = Mood_Arc.Append((
            Section = Sec_Label,
            Valence = Self.Affect.Baseline_Mood.Valence.Round(3),
            Arousal = Self.Affect.Baseline_Mood.Arousal.Round(3)
        ))

        // Discrete temporal decay between sections so earlier peaks linger without freezing state
        Self.Affect.Decay_Step()
    }

    Final_Work := Work_Interpretation.New(
        Source              = Bundle.Source,
        Section_Results     = Results,
        Overall_Mood_Arc    = Mood_Arc,
        Persistent_Tensions = Work_Tensions,
        Dominant_Final_Mood = Self.Affect.Baseline_Mood.Snapshot(Label = "Track_End")
    )

    Self.History = Self.History.Append(Final_Work)
    Final_Work
}

// --- 4.6 Optional Guided Semantic Lyric Annotator ---

Relation Music_Interpreter.Annotate_Lyrics(Span: Lyric_Span) -> Semantic_Proposal : Read, Guided {
    "In Guided mode, propose Semantic_Valence, Semantic_Gravity, and Agency_Stance for raw Whisper/sheet lyrics"
    Contract = [
        "Returns a boxed Semantic_Proposal awaiting explicit .Accept() before updating Annotated = True",
        "Must honor literal understatement and metaphor (e.g., quiet resignation still carries high Semantic_Gravity)"
    ]

    Semantic_Proposal(
        Source_Text = Span.Text_Content,
        Candidate   = -> Lyric_Span.New,
        Confidence  = "Pending_Evaluation",
        Rationale   = "Infer valence, emotional gravity, and agency stance from lyric text before OCC appraisal"
    )
}

Precise English Form,Canonical v6 Compilation
"""Import Music version 1.0.0.""","Import Music@""1.0.0"""
"""Create <Listener> as a default music interpreter named <Name>.""","<Listener> := Music.Default_Music_Interpreter(Name = ""<Name>"")"
"""Ingest offline audio <Path> using <Listener>.""","<Listener>.Ingest_Offline_Audio(File_Path = ""<Path>"")"
"""Interpret <Bundle> through <Listener> with sections <Labels>.""","<Listener>.Interpret_Work(Bundle = <Bundle>, Section_Labels = <Labels>)"
"""Estimate acoustic affect for <Features>.""",Music.Estimate_Acoustic_Affect(<Features>)
"""Compute tension for <Features>.""",Music.Compute_Tension_Index(<Features>)
"""Propose lyric annotations for <Span> using <Listener>.""",<Listener>.Annotate_Lyrics(<Span>)

Uypocode Field,Python Library & Vectorized Call (Offline)
Audio_Source,soundfile.info(path) + soundfile.read(path) (NumPy array)
Tempo_BPM / Beat_Stability,librosa.beat.beat_track() + onset autocorrelation peak consistency
RMS_Energy / Dynamic_Range,librosa.feature.rms() (mean & 95th–10th percentile spread)
Spectral_Centroid / Flatness / Flux,"librosa.feature.spectral_centroid(), spectral_flatness(), librosa.onset.onset_strength()"
Mode_Valence_Hint / Harmonic_Dissonance,librosa.feature.chroma_cqt() template correlation (major/minor) + tonal interval roughness
Percussive_Ratio / Low_End_Weight,librosa.effects.hpss() + sub-250 Hz STFT band energy ratio
Stem_Profile,"torchaudio / Demucs 4-stem separation (vocals, drums, bass, other) + vocal librosa.pyin() pitch variance"
Lyric_Span,Offline Whisper word/segment timestamps (or aligned lyric sheet)

