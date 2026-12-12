# Uypocode Test Harness Dictionary — Specification v1.0 (Uypocode v6.0)

Provides deterministic, self-hosted regression testing for any Uypocode v6.0 dictionary or processor build. Author both happy-path value checks and mandatory fail-closed `Stall` verifications directly in Uypocode so parser, evaluator, and dictionary edits can be audited reproducibly.

## Runtime Bootstrap (`Host.Profile = Simulated`)

```text
# RUNTIME BOOTSTRAP (Host.Profile = Simulated)
You are running Uypocode v6.0 in Simulated Host Profile with `Dictionary Test_Harness` v1.0.0.
1. Initialize a regression suite via `Suite := Test_Harness.Default_Test_Suite(Name = "<Suite_Name>")`.
2. Isolate every `Test_Case` using `Fixture` snapshots or fresh instances so one failing or mutating case NEVER leaks state into subsequent cases.
3. Use `.Assert_Eq()` for exact value equality checks and `.Expect_Stall()` to verify mandatory fail-closed ordinary `Stall` diagnostics (checking `Expected_Reason` against `Caught.Reason`).
4. Remember v6 epistemic immunity: `Try / On_Stall` catches ONLY ordinary `Stall` values. If a test targets a `Productive_Stall`, inspect it via `.Inspect()` rather than expecting `On_Stall` to trigger.
5. NEVER fabricate passing `Case_Result` records or skip executing a `Logic` body; under `Host.Profile = Simulated`, report the suite outcome honestly as Simulated.
```

## Section 0.0: Module Header, Exports & Epistemic Boundary

`Test_Harness` has zero dictionary dependencies (`Depends = []`) and zero mandatory Host capabilities (`Requires = []`), so it runs purely inside the Uypocode Workspace on any conforming runtime.

```uypocode
Dictionary Test_Harness {
    "Deterministic self-hosted regression testing framework for Uypocode v6.0: fixtures, test cases, assertions, expected fail-closed stalls, and suite reporting"
    Version  = "1.0.0"
    Language = "6.0"
    Mode     = Strict
    Depends  = []
    Requires = []
    Exports  = [
        // Core Test Structures
        Fixture, Assertion, Expected_Stall,
        Test_Case, Case_Result, Suite_Report,
        Test_Suite,

        // Pure Factories & Helpers
        Default_Test_Suite, Assert_Eq, Assert_True,
        Expect_Stall, Expect_Productive_Stall
    ]

    Boundary {
        Models = "Deterministic in-Workspace test suites, isolated fixtures, value-equality assertions, ordinary Stall verification, Productive_Stall inspection, and structured pass/fail reporting"
        Does_Not_Grant = [
            "Exhaustive_Formal_Verification",
            "Host_Process_Spawning",
            "Implicit_External_Mocking",
            "Silent_Failure_Suppression",
            "Cross_Process_CI_Execution"
        ]
    }
}
```

### Design Contracts

* **Fail-Closed Verification:** Testing in Uypocode is incomplete if it only checks happy paths. `.Expect_Stall()` verifies that invalid inputs, missing fields, read-only mutations, or boundary violations actually stall with the exact expected `Reason`.
* **No Silent Swallowing:** Caught stalls inside `.Expect_Stall()` are recorded in `Case_Result` with their actual `Reason` and `Source` so unexpected stall reasons fail the test loudly.
* **Productive Stall Distinction:** Because `Productive_Stall` is immune to `Try / On_Stall`, `Expect_Productive_Stall` uses `.Inspect()` to verify `Kind == "Productive_Stall"` and `Reason == Expected_Reason` without resolving the boundary.
* **Deterministic Ordering:** `Test_Suite.Run_Suite()` executes cases strictly in registration order and returns an immutable `Suite_Report`.

## Section 1.0: Core Testing Structures

```uypocode
Structure Fixture : Extensible {
    "Reusable setup state or factory Logic shared across Test_Cases"
    Fixture_ID  : Text
    Description : Text   = ""
    Setup_Logic : Logic? = Null
    Initial_Map : Record = ()
}

Structure Assertion : Read_Only {
    "Immutable outcome of a single value or predicate check"
    Label    : Text
    Passed   : Boolean
    Expected : Any
    Actual   : Any
    Message  : Text = ""
}

Structure Expected_Stall : Read_Only {
    "Specification and verification result for a mandatory fail-closed ordinary Stall"
    Label           : Text
    Expected_Reason : Text
    Expected_Source : Text?   = Null
    Matched         : Boolean = False
    Actual_Reason   : Text?   = Null
    Actual_Source   : Text?   = Null
    Detail          : Text    = ""
}

Structure Test_Case : Read_Only {
    "Single named test unit holding executable Logic and optional Fixture reference"
    Case_ID     : Text
    Title       : Text
    Body        : Logic
    Fixture_ID  : Text?      = Null
    Tags        : List<Text> = []
    Expect_Fail : Boolean    = False
}

Structure Case_Result : Read_Only {
    "Immutable execution outcome for one Test_Case"
    Case_ID         : Text
    Title           : Text
    Status          : Text                 // "Passed" | "Failed" | "Unexpected_Stall"
    Assertions      : List<Assertion>      = []
    Stall_Checks    : List<Expected_Stall> = []
    Error_Detail    : Text                 = ""
    Returned_Value  : Any                  = Null
}

Structure Suite_Report : Read_Only {
    "Immutable aggregate regression report produced by Test_Suite.Run_Suite()"
    Suite_Name   : Text
    Total_Cases  : Number            = 0
    Passed_Count : Number            = 0
    Failed_Count : Number            = 0
    Stall_Errors : Number            = 0
    All_Passed   : Boolean           = False
    Results      : List<Case_Result> = []
}
```

## Section 2.0: The Composable Container (`Test_Suite`)

```uypocode
Structure Test_Suite : Extensible {
    "Ordered collection of Fixtures and Test_Cases executed deterministically"
    Name            : Text
    Description     : Text              = ""
    Fixtures        : List<Fixture>     = []
    Cases           : List<Test_Case>   = []
    Stop_On_Failure : Boolean           = False
    Last_Report     : Suite_Report?     = Null
}
```

## Section 3.0: Pure Factories & Standalone Assertion Functions

```uypocode
Function Default_Test_Suite(Name: Text, Description: Text = "") -> Test_Suite {
    "Instantiate a clean Test_Suite"
    Must Name.Length() > 0 Else "Empty_Suite_Name"
    Test_Suite.New(Name = Name, Description = Description)
}

Function Assert_Eq(Actual: Any, Expected: Any, Label: Text = "Assert_Eq") -> Assertion {
    "Compare Actual == Expected using strict Uypocode value/handle equality"
    Matched := Actual == Expected
    Msg := If Matched { "OK" } Else { "Expected value did not match actual value" }
    Assertion.New(
        Label    = Label,
        Passed   = Matched,
        Expected = Expected,
        Actual   = Actual,
        Message  = Msg
    )
}

Function Assert_True(Condition: Boolean, Label: Text = "Assert_True") -> Assertion {
    "Verify Condition evaluates to strict Boolean True"
    Msg := If Condition { "OK" } Else { "Condition evaluated to False" }
    Assertion.New(
        Label    = Label,
        Passed   = Condition,
        Expected = True,
        Actual   = Condition,
        Message  = Msg
    )
}

Function Expect_Stall(
    Target          : Logic,
    Expected_Reason : Text,
    Expected_Source : Text? = Null,
    Label           : Text  = "Expect_Stall"
) -> Expected_Stall : Read, Write {
    "Execute Target Logic and verify it yields an ordinary Stall matching Expected_Reason (and optional Expected_Source)"
    Contract = [
        "Fails if Target completes without stalling",
        "Fails if Target stalls with a different Reason than Expected_Reason",
        "Does NOT catch Productive_Stall (which is immune to Try / On_Stall)"
    ]
    Must Expected_Reason.Length() > 0 Else "Empty_Expected_Reason"

    Try {
        Val := Target.Run()
        Info := Val.Inspect()
        Expected_Stall.New(
            Label           = Label,
            Expected_Reason = Expected_Reason,
            Expected_Source = Expected_Source,
            Matched         = False,
            Actual_Reason   = Null,
            Actual_Source   = Null,
            Detail          = "Expected ordinary Stall '" + Expected_Reason + "', but block completed with Kind=" + Info.Get("Kind")
        )
    } On_Stall {
        Reason_OK := It.Reason == Expected_Reason
        Source_OK := If Expected_Source == Null { True } Else { It.Source == Expected_Source }
        OK := Reason_OK and Source_OK
        Note := If OK {
            "Matched expected Stall"
        } Else {
            "Stalled with Reason='" + It.Reason + "' Source='" + It.Source + "'"
        }
        Expected_Stall.New(
            Label           = Label,
            Expected_Reason = Expected_Reason,
            Expected_Source = Expected_Source,
            Matched         = OK,
            Actual_Reason   = It.Reason,
            Actual_Source   = It.Source,
            Detail          = Note
        )
    }
}

Function Expect_Productive_Stall(
    Value           : Any,
    Expected_Reason : Text,
    Label           : Text = "Expect_Productive_Stall"
) -> Assertion {
    "Verify Value is a persistent Productive_Stall with the expected Reason without resolving it"
    Info := Value.Inspect()
    Is_Prod := Info.Get("Kind") == "Productive_Stall"
    Actual_Reason := If Is_Prod { Info.Get("Reason") } Else { Null }
    Matched := Is_Prod and Actual_Reason == Expected_Reason
    Msg := If Matched {
        "Matched Productive_Stall"
    } Else {
        "Expected Productive_Stall('" + Expected_Reason + "'), got Kind=" + Info.Get("Kind")
    }
    Assertion.New(
        Label    = Label,
        Passed   = Matched,
        Expected = Expected_Reason,
        Actual   = Actual_Reason,
        Message  = Msg
    )
}
```

## Section 4.0: Suite Registration & Execution Relations

```uypocode
Relation Test_Suite.Add_Fixture(Item: Fixture) -> Test_Suite : Write {
    "Register a reusable Fixture on the suite"
    Self.Fixtures = Self.Fixtures.Append(Item)
    Self
}

Relation Test_Suite.Add_Case(Item: Test_Case) -> Test_Suite : Write {
    "Append a Test_Case to the suite in deterministic execution order"
    Self.Cases = Self.Cases.Append(Item)
    Self
}

Relation Test_Suite.Assert_Eq(Actual: Any, Expected: Any, Label: Text = "Assert_Eq") -> Assertion {
    "Convenience relation delegating to Test_Harness.Assert_Eq"
    Assert_Eq(Actual = Actual, Expected = Expected, Label = Label)
}

Relation Test_Suite.Expect_Stall(
    Target          : Logic,
    Expected_Reason : Text,
    Expected_Source : Text? = Null,
    Label           : Text  = "Expect_Stall"
) -> Expected_Stall : Read, Write {
    "Convenience relation delegating to Test_Harness.Expect_Stall"
    Expect_Stall(
        Target          = Target,
        Expected_Reason = Expected_Reason,
        Expected_Source = Expected_Source,
        Label           = Label
    )
}

Relation Test_Suite.Run_Suite() -> Suite_Report : Read, Write {
    "Execute every registered Test_Case in order, isolate unexpected stalls, and return an immutable Suite_Report"
    Contract = [
        "Every Test_Case runs in deterministic registration order",
        "An unexpected ordinary Stall inside a Test_Case records Status='Unexpected_Stall' instead of crashing the suite",
        "A Case returning Assertion passes iff Assertion.Passed == True; a Case returning Expected_Stall passes iff Expected_Stall.Matched == True"
    ]
    Results      := []
    Passed_Count := 0
    Failed_Count := 0
    Stall_Errors := 0
    Halted       := False

    Self.Cases.Each(Case) {
        If not Halted {
            Outcome := Try {
                Val := Case.Body.Run()
                Info := Val.Inspect()
                Kind := Info.Get("Type")

                If Kind == "Assertion" {
                    Status := If Val.Passed { "Passed" } Else { "Failed" }
                    Case_Result.New(
                        Case_ID        = Case.Case_ID,
                        Title          = Case.Title,
                        Status         = Status,
                        Assertions     = [Val],
                        Error_Detail   = If Val.Passed { "" } Else { Val.Message },
                        Returned_Value = Val
                    )
                } Else If Kind == "Expected_Stall" {
                    Status := If Val.Matched { "Passed" } Else { "Failed" }
                    Case_Result.New(
                        Case_ID        = Case.Case_ID,
                        Title          = Case.Title,
                        Status         = Status,
                        Stall_Checks   = [Val],
                        Error_Detail   = If Val.Matched { "" } Else { Val.Detail },
                        Returned_Value = Val
                    )
                } Else {
                    Case_Result.New(
                        Case_ID        = Case.Case_ID,
                        Title          = Case.Title,
                        Status         = "Passed",
                        Returned_Value = Val
                    )
                }
            } On_Stall {
                Case_Result.New(
                    Case_ID      = Case.Case_ID,
                    Title        = Case.Title,
                    Status       = "Unexpected_Stall",
                    Error_Detail = "Unhandled Stall(" + It.Reason + ") at " + It.Source + ": " + It.Detail
                )
            }

            Results = Results.Append(Outcome)
            If Outcome.Status == "Passed" {
                Passed_Count = Passed_Count + 1
            } Else If Outcome.Status == "Unexpected_Stall" {
                Stall_Errors = Stall_Errors + 1
                Failed_Count = Failed_Count + 1
                If Self.Stop_On_Failure { Halted = True }
            } Else {
                Failed_Count = Failed_Count + 1
                If Self.Stop_On_Failure { Halted = True }
            }
        }
    }

    Report := Suite_Report.New(
        Suite_Name   = Self.Name,
        Total_Cases  = Results.Length(),
        Passed_Count = Passed_Count,
        Failed_Count = Failed_Count,
        Stall_Errors = Stall_Errors,
        All_Passed   = Failed_Count == 0 and Results.Length() > 0,
        Results      = Results
    )
    Self.Last_Report = Report
    Report
}
```

## Section 5.0: Precise English Surface (CNL Forms)

These controlled English patterns compile deterministically into `Test_Harness` operations without generating a `Semantic_Proposal`:

| Precise English Form | Canonical v6 Compilation |
| :--- | :--- |
| *"Create test suite `<Name>`."* | `Suite := Test_Harness.Default_Test_Suite(Name = "<Name>")` |
| *"Assert that `<Actual>` equals `<Expected>`."* | `Test_Harness.Assert_Eq(Actual = <Actual>, Expected = <Expected>)` |
| *"Assert that `<Condition>` is true."* | `Test_Harness.Assert_True(Condition = <Condition>)` |
| *"Expect `<Block>` to stall with `<Reason>`."* | `Test_Harness.Expect_Stall(Target = <Block>, Expected_Reason = "<Reason>")` |
| *"Expect `<Value>` to be a productive stall with `<Reason>`."* | `Test_Harness.Expect_Productive_Stall(Value = <Value>, Expected_Reason = "<Reason>")` |
| *"Run test suite `<Suite>`."* | `<Suite>.Run_Suite()` |