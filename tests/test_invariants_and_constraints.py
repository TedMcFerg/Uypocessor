"""Comprehensive tests for Uypocode's general-purpose Invariant & Constraint System.

Covers:
- Invariant_Dictionary.uypo and Constraint_Dictionary.uypo loading & pure semantics
- Six domain demonstrations:
    1. Farm Haven resource conservation
    2. Labyrinth traveler exit safety (including the one-way corridor trap!)
    3. Greenhouse reservoir capacity (invariants + preconditions + postconditions)
    4. Financial ledger balancing
    5. Task scheduling with deadlines (solver + temporal invariants + monotonic clock)
    6. Inventory allocation under uncertain demand (Approx intervals + Must_Hold/May_Hold + solver)
- Pluggable solver backend & invariant-preserving action synthesis
- Adversarial tests:
    - Alternative operations (direct field tampering bypassing official relations)
    - Generated / dynamically added relations & invariant tampering attempts
    - Nested transactions & early Return escape attempts
    - Indirect object references (aliases, lists, records, closures)
    - Persistence across SQLite Processor restart
"""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from uypocessor.constraint_solver import (
    ActionSpec,
    ConstraintProblemSpec,
    DomainVar,
    LinearConstraint,
    ObjectiveSpec,
    SolverResult,
    UncertainBoundConstraint,
    list_solver_backends,
    register_solver_backend,
    solve_action_plan,
    solve_constraints,
)
from uypocessor.evaluator import UypoStall
from uypocessor.processor import Processor

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = REPO_ROOT.parent
GREENHOUSE_PROJECT = REPO_ROOT / "examples/greenhouse"
UYPORTAL_DICT_ROOT = WORKSPACE_ROOT / "Uyportal/uyportal/dictionaries/uyportal"


class InvariantAndConstraintSystemTests(unittest.TestCase):
    def _open(self, project: Path | None = None, *, db: str | Path = ":memory:", dictionary_paths=(), **kwargs) -> Processor:
        kwargs.setdefault("reviewer_identity", lambda *_: "reviewer-alice")
        return self.enterContext(
            Processor(project, db=db, dictionary_paths=dictionary_paths, language="7.0", mode="Open", **kwargs)
        )

    # ------------------------------------------------------------------
    # Dictionary & Pure Semantics Verification
    # ------------------------------------------------------------------

    def test_invariant_and_constraint_dictionaries_load_and_run(self):
        p = self._open()
        res = p.execute("""
            Import Invariant_Dictionary@"1.0.0" as Inv
            Import Constraint_Dictionary@"1.0.0" as Con
            R := Inv.Define_Conservation("Boards", Scope_Type = "Systems.Stock", Field_Name = "Level", Mode = "Exact", Target = 46)
            Unc_Must := Inv.Evaluate_Uncertain_Bound(15, 15, ">=", 10, 16, Mode = "Must_Hold")
            Unc_May  := Inv.Evaluate_Uncertain_Bound(15, 15, ">=", 10, 16, Mode = "May_Hold")
            Ord_Ok   := Inv.Verify_Temporal_Order(4, 5, Min_Gap = 1)
            Dl_Ok    := Inv.Verify_Deadline(2, 3, 5)
            Exts     := Inv.Language_Extensions()
            Caps     := Con.Solver_Capabilities()
            (
                Rule_Mode = R.Mode,
                Must_Sat  = Unc_Must.Satisfied,
                Must_Stat = Unc_Must.Status,
                May_Sat   = Unc_May.Satisfied,
                Ord_Ok    = Ord_Ok,
                Dl_Ok     = Dl_Ok,
                Ext_Count = Exts.Proposed_Extensions.Length(),
                Backend   = Caps.Default_Backend
            )
        """)
        self.assertTrue(res.ok, res.stall)
        self.assertEqual(res.value["Rule_Mode"], "Exact")
        self.assertEqual(res.value["Must_Sat"], False)
        self.assertEqual(res.value["Must_Stat"], "Uncertain_Possible")
        self.assertEqual(res.value["May_Sat"], True)
        self.assertEqual(res.value["Ord_Ok"], True)
        self.assertEqual(res.value["Dl_Ok"], True)
        self.assertGreaterEqual(res.value["Ext_Count"], 4)
        self.assertEqual(res.value["Backend"], "deterministic")

    # ------------------------------------------------------------------
    # Demo 1: Farm Haven Resource Conservation
    # ------------------------------------------------------------------

    def test_demo_1_farm_haven_resource_conservation(self):
        p = self._open()
        boot = p.execute("""
            Import Systems@"0.1.0"
            Barn  := Systems.Default_Stock("Barn", "boards", Level = 46)
            Fence := Systems.Default_Stock("Pasture fence", "boards", Level = 0)
            Workspace.Add_Conservation(
                Name = "Farm_Board_Conservation",
                Scope = "Systems.Stock",
                Field = "Level",
                Mode = "Preserve",
                Expected = "Total boards across Barn and Fence must remain conserved"
            )
            Workspace.Add_Invariant(
                Name = "Stock_Non_Negative",
                Scope = "Systems.Stock",
                Check = { Self.Level >= 0 },
                Expected = "Stock level must never be negative"
            )
            (Barn = Barn.Level, Fence = Fence.Level)
        """)
        self.assertTrue(boot.ok, boot.stall)
        self.assertEqual(boot.value, {"Barn": 46, "Fence": 0})

        # Valid conservation-preserving transfer succeeds
        tx_ok = p.execute("""
            Transaction {
                Systems.Transfer(Barn, Fence, 44)
            }
            (Barn = Barn.Level, Fence = Fence.Level)
        """)
        self.assertTrue(tx_ok.ok, tx_ok.stall)
        self.assertEqual(tx_ok.value, {"Barn": 2, "Fence": 44})

        # Alternative operation creating boards out of thin air fails & rolls back
        bad_create = p.execute("Barn.Level = Barn.Level + 50")
        self.assertFalse(bad_create.ok)
        self.assertEqual(bad_create.stall["reason"], "Invariant_Violation")
        viol = bad_create.stall["violation"]
        self.assertEqual(viol["rule"], "Farm_Board_Conservation")
        self.assertEqual(viol["kind"], "Conservation")
        self.assertEqual(viol["observed"]["total"], 96.0)
        self.assertEqual(viol["observed"]["expected_target"], 46.0)
        self.assertEqual(len(viol["relevant_objects"]), 2)
        # Preceding valid state preserved
        self.assertEqual(p.execute("(Barn = Barn.Level, Fence = Fence.Level)").value, {"Barn": 2, "Fence": 44})

    # ------------------------------------------------------------------
    # Demo 2: Labyrinth Traveler Exit Safety (One-Way Corridor Trap!)
    # ------------------------------------------------------------------

    def test_demo_2_labyrinth_traveler_exit_safety_blocks_one_way_trap(self):
        self.assertTrue(UYPORTAL_DICT_ROOT.is_dir(), f"Missing Uyportal dictionaries at {UYPORTAL_DICT_ROOT}")
        p = self._open(dictionary_paths=(UYPORTAL_DICT_ROOT,))
        setup = p.execute("""
            Import Labyrinth@"1.0.0"
            World := Labyrinth.Default_Labyrinth()
            World.Register_Traveler("alice", "Alice", Role = "Visitor")

            // Add a dead-end Pit chamber reachable ONLY via a one-way corridor from R1_Commons
            Pit := Labyrinth.Room.New(
                Room_ID = "R_Pit",
                Title = "The One-Way Pit",
                Zone_Type = "Draft",
                Allowed_Mode = "Guided",
                Writable = True,
                Grammar = Labyrinth.Material_Grammar.New(
                    Medium = "Obsidian",
                    Lighting = "Dim",
                    Acoustics = "Hollow",
                    Thermal_Tone = "Cold"
                )
            )
            Trap_Corridor := Labyrinth.Corridor.New(
                Corridor_ID = "C_OneWay_Trap",
                From_Room = "R1_Commons",
                To_Room = "R_Pit",
                Gate_Kind = "Always_Open",
                Bidirectional = False
            )
            World.Rooms = World.Rooms.Append(Pit)
            World.Corridors = World.Corridors.Append(Trap_Corridor)

            // Declare ONE global relational invariant: every traveler must retain an exit path to R0_Threshold
            Workspace.Add_Relational(
                Name = "Labyrinth_Exit_Safety",
                Scopes = ["Labyrinth.Labyrinth_State", "Labyrinth.Traveler"],
                Check = {
                    Check_Res := Labyrinth.Verify_All_Travelers_Exit_Safe(World)
                    Check_Res == True
                },
                Expected = "Every traveler in World must retain an unsealed path back to R0_Threshold"
            )
            "ready"
        """)
        self.assertTrue(setup.ok, setup.stall)

        # Safe traversal from R0_Threshold -> R1_Commons succeeds
        safe_move = p.execute('World.Traverse("alice", "C_Porch_Commons")')
        self.assertTrue(safe_move.ok, safe_move.stall)
        self.assertEqual(safe_move.value["To_Room"], "R1_Commons")
        tick_before = p.execute("World.Tick").value

        # Entering the one-way trap corridor via Traverse (which itself forgot to check exit safety!)
        # is AUTOMATICALLY blocked & rolled back by the global relational invariant!
        trap_move = p.execute('World.Traverse("alice", "C_OneWay_Trap")')
        self.assertFalse(trap_move.ok)
        self.assertEqual(trap_move.stall["reason"], "Invariant_Violation")
        viol = trap_move.stall["violation"]
        self.assertEqual(viol["rule"], "Labyrinth_Exit_Safety")
        self.assertEqual(viol["kind"], "Relational")
        self.assertTrue(any(o["structure"] == "Labyrinth.Traveler" for o in viol["relevant_objects"]))

        # Even direct field tampering via indirect list reference is caught & rolled back!
        direct_trap = p.execute('World.Travelers[0].Current_Room_ID = "R_Pit"')
        self.assertFalse(direct_trap.ok)
        self.assertEqual(direct_trap.stall["reason"], "Invariant_Violation")

        # Verify complete rollback: Alice is still in R1_Commons, Pit is empty, World.Tick unchanged
        after = p.execute("""
            T := World.Find_Traveler("alice")
            Pit_R := World.Find_Room("R_Pit")
            (Room = T.Current_Room_ID, Pit_Occupants = Pit_R.Occupants.Length(), Tick = World.Tick)
        """)
        self.assertTrue(after.ok, after.stall)
        self.assertEqual(after.value, {"Room": "R1_Commons", "Pit_Occupants": 0, "Tick": tick_before})

    # ------------------------------------------------------------------
    # Demo 3: Greenhouse Reservoir Capacity (Invariants + Pre/Postconditions)
    # ------------------------------------------------------------------

    def test_demo_3_greenhouse_reservoir_capacity_and_contracts(self):
        p = self._open(GREENHOUSE_PROJECT)
        setup = p.execute("""
            Workspace.Add_Invariant(
                Name = "Reservoir_Capacity_Bounds",
                Scope = "Irrigation.Reservoir",
                Check = { Self.Liters >= 0 and Self.Liters <= 100 },
                Expected = "Reservoir Liters must remain within [0, 100]"
            )
            Workspace.Add_Precondition(
                Name = "Max_Beds_Per_Run",
                Operation = "Irrigation.Reservoir.Water",
                Check = { Beds <= 15 },
                Expected = "Single watering run must target at most 15 beds"
            )
            Workspace.Add_Postcondition(
                Name = "Exact_Water_Deduction",
                Operation = "Irrigation.Reservoir.Water",
                Check = {
                    (Self.Liters == Before.Liters - Garden.Required(Beds, Per_Bed)) and (Self.Runs == Before.Runs + 1)
                },
                Expected = "Water must deduct exact Required liters and increment Runs by 1"
            )
            Tank.Liters
        """)
        self.assertTrue(setup.ok, setup.stall)
        self.assertEqual(setup.value, 40)

        # Valid watering run satisfies pre, post, and capacity invariant
        ok_water = p.execute("Tank.Water(4, 3)")
        self.assertTrue(ok_water.ok, ok_water.stall)
        self.assertEqual(ok_water.value, 28)

        # Precondition violation (> 15 beds) blocks execution before any mutation
        pre_fail = p.execute("Tank.Water(16, 1)")
        self.assertFalse(pre_fail.ok)
        self.assertEqual(pre_fail.stall["reason"], "Precondition_Violation")
        self.assertEqual(pre_fail.stall["violation"]["rule"], "Max_Beds_Per_Run")
        self.assertEqual(p.execute("Tank.Liters").value, 28)

        # Capacity overflow (150 > 100) rejected & rolled back
        overfill = p.execute("Tank.Liters = 150")
        self.assertFalse(overfill.ok)
        self.assertEqual(overfill.stall["reason"], "Invariant_Violation")
        self.assertEqual(overfill.stall["violation"]["rule"], "Reservoir_Capacity_Bounds")
        self.assertEqual(p.execute("Tank.Liters").value, 28)

        # Negative capacity rejected & rolled back
        underflow = p.execute("Tank.Liters = -5")
        self.assertFalse(underflow.ok)
        self.assertEqual(p.execute("Tank.Liters").value, 28)

    # ------------------------------------------------------------------
    # Demo 4: Financial Ledger Balancing
    # ------------------------------------------------------------------

    def test_demo_4_financial_ledger_balancing(self):
        p = self._open()
        setup = p.execute("""
            Import Ledger_And_Exchange@"1.0.0" as Ledger
            Book := Ledger.Default_Ledger("Treasury", "USD")
            Treasury := Book.Open_Account("TREASURY", "Bank", Allow_Overdraft = True)
            Alice    := Book.Open_Account("ALICE", "Alice", Allow_Overdraft = False)
            Bob      := Book.Open_Account("BOB", "Bob", Allow_Overdraft = False)

            Workspace.Add_Conservation(
                Name = "Zero_Sum_Double_Entry",
                Scope = "Ledger_And_Exchange.Account",
                Field = "Balance",
                Mode = "Exact",
                Target = 0,
                Expected = "Sum of all account balances must always equal 0"
            )
            Workspace.Add_Invariant(
                Name = "No_Unauthorized_Overdraft",
                Scope = "Ledger_And_Exchange.Account",
                Check = { Self.Allow_Overdraft or (Self.Balance - Self.Held) >= 0 },
                Expected = "Non-overdraft accounts must maintain Balance - Held >= 0"
            )
            "ready"
        """)
        self.assertTrue(setup.ok, setup.stall)

        # Valid balanced posting succeeds
        post_ok = p.execute("""
            Book.Post_Balanced("Seed Alice", [Ledger.Leg("TREASURY", -250), Ledger.Leg("ALICE", 250)])
            Book.Post_Balanced("Pay Bob", [Ledger.Leg("ALICE", -100), Ledger.Leg("BOB", 100)])
            (Treasury = Treasury.Balance, Alice = Alice.Balance, Bob = Bob.Balance)
        """)
        self.assertTrue(post_ok.ok, post_ok.stall)
        self.assertEqual(post_ok.value, {"Treasury": -250, "Alice": 150, "Bob": 100})

        # Unbalanced direct credit tampering is rejected & rolled back
        tamper = p.execute("Alice.Balance = Alice.Balance + 500")
        self.assertFalse(tamper.ok)
        self.assertEqual(tamper.stall["reason"], "Invariant_Violation")
        self.assertEqual(tamper.stall["violation"]["rule"], "Zero_Sum_Double_Entry")
        self.assertEqual(tamper.stall["violation"]["observed"]["total"], 500.0)
        self.assertEqual(p.execute("Alice.Balance").value, 150)

        # Balanced transfer that would overdraft Alice (-200) is rejected by No_Unauthorized_Overdraft
        overdraft = p.execute("""
            Transaction {
                Alice.Balance = Alice.Balance - 200
                Bob.Balance = Bob.Balance + 200
            }
        """)
        self.assertFalse(overdraft.ok)
        self.assertEqual(overdraft.stall["reason"], "Invariant_Violation")
        self.assertEqual(overdraft.stall["violation"]["rule"], "No_Unauthorized_Overdraft")
        self.assertEqual(p.execute("(Alice = Alice.Balance, Bob = Bob.Balance)").value, {"Alice": 150, "Bob": 100})

    # ------------------------------------------------------------------
    # Demo 5: Task Scheduling With Deadlines & Temporal Invariants
    # ------------------------------------------------------------------

    def test_demo_5_task_scheduling_with_deadlines_and_solver(self):
        p = self._open()
        # Solve optimal non-overlapping DAG schedule directly from Uypocode via Workspace.Solve_Constraints
        solved = p.execute("""
            Import Constraint_Dictionary@"1.0.0" as Con
            Import Time_And_Schedules@"1.0.0" as Time

            Structure Task {
                Task_ID  : Text
                Start    : Number
                Duration : Number
                End      : Number
                Deadline : Number
                Crew     : Text = "Main"
            }

            Prob := Con.Create_Problem(
                "Build_Schedule",
                Variables = [
                    Con.Int_Var("Design", 0, 10),
                    Con.Int_Var("Build",  0, 12),
                    Con.Int_Var("Test",   0, 14),
                    Con.Int_Var("Deploy", 0, 15)
                ],
                Temporal_Constraints = [
                    Con.Temporal_Before("Design_Before_Build", "Design", 3, "Build"),
                    Con.Temporal_Before("Build_Before_Test",   "Build",  4, "Test"),
                    Con.Temporal_Before("Test_Before_Deploy",  "Test",   2, "Deploy"),
                    Con.Temporal_No_Overlap("No_Overlap_DB",   "Design", 3, "Build", 4),
                    Con.Temporal_Deadline("Design_DL", "Design", 3, 5),
                    Con.Temporal_Deadline("Build_DL",  "Build",  4, 8),
                    Con.Temporal_Deadline("Test_DL",   "Test",   2, 10),
                    Con.Temporal_Deadline("Deploy_DL", "Deploy", 1, 11)
                ],
                Objective_Sense = "Minimize",
                Objective_Terms = [(Var = "Deploy", Coeff = 1)]
            )
            Sol := Workspace.Solve_Constraints(Prob)
            Must Sol.Status == "Optimal" Else "Unsolvable_Schedule"

            A := Sol.Assignment
            T_Design := Task.New(Task_ID = "Design", Start = A.Design, Duration = 3, End = A.Design + 3, Deadline = 5)
            T_Build  := Task.New(Task_ID = "Build",  Start = A.Build,  Duration = 4, End = A.Build  + 4, Deadline = 8)
            T_Test   := Task.New(Task_ID = "Test",   Start = A.Test,   Duration = 2, End = A.Test   + 2, Deadline = 10)
            T_Deploy := Task.New(Task_ID = "Deploy", Start = A.Deploy, Duration = 1, End = A.Deploy + 1, Deadline = 11)
            Clk      := Time.Default_Clock("Project_Clock", Start_At = 0)

            Workspace.Add_Temporal(
                Name = "Schedule_Temporal_Rules",
                Scope = "Task",
                ID_Field = "Task_ID",
                Start_Field = "Start",
                Duration_Field = "Duration",
                End_Field = "End",
                Deadline_Field = "Deadline",
                Resource_Field = "Crew",
                Precedence = [["Design", "Build"], ["Build", "Test"], ["Test", "Deploy"]],
                No_Overlap = True,
                Expected = "Tasks must satisfy precedence, non-overlap, exact duration, and deadlines"
            )
            Workspace.Add_Temporal(
                Name = "Monotonic_Project_Clock",
                Scope = "Time_And_Schedules.Clock",
                Clock_Field = "Now",
                Expected = "Logical clock must never move backward"
            )
            (Status = Sol.Status, Assignment = A)
        """)
        self.assertTrue(solved.ok, solved.stall)
        self.assertEqual(solved.value["Status"], "Optimal")
        self.assertEqual(solved.value["Assignment"], {"Design": 0, "Build": 3, "Test": 7, "Deploy": 9})

        # Pushing Deploy past deadline (Start=11 -> End=12 > Deadline=11) fails & rolls back
        miss_dl = p.execute("Transaction { T_Deploy.Start = 11\n T_Deploy.End = 12 }")
        self.assertFalse(miss_dl.ok)
        self.assertEqual(miss_dl.stall["reason"], "Invariant_Violation")
        self.assertIn("deadline", miss_dl.stall["detail"].lower())
        self.assertEqual(p.execute("T_Deploy.Start").value, 9)

        # Inverting precedence (starting Build at 2 while Design ends at 3) fails & rolls back
        bad_order = p.execute("Transaction { T_Build.Start = 2\n T_Build.End = 6 }")
        self.assertFalse(bad_order.ok)
        self.assertEqual(bad_order.stall["reason"], "Invariant_Violation")
        self.assertEqual(p.execute("T_Build.Start").value, 3)

        # Advancing clock succeeds; moving clock backward fails & rolls back
        self.assertTrue(p.execute("Clk.Now = 5").ok)
        rewind = p.execute("Clk.Now = 3")
        self.assertFalse(rewind.ok)
        self.assertEqual(rewind.stall["violation"]["rule"], "Monotonic_Project_Clock")
        self.assertEqual(p.execute("Clk.Now").value, 5)

    # ------------------------------------------------------------------
    # Demo 6: Inventory Allocation Under Uncertain Demand
    # ------------------------------------------------------------------

    def test_demo_6_inventory_allocation_under_uncertain_demand(self):
        p = self._open()
        setup = p.execute("""
            Import Constraint_Dictionary@"1.0.0" as Con

            Structure Region_Plan {
                Region    : Text
                Allocated : Number
                Demand    : Any     // v6.1 Approx interval
                Critical  : Boolean = True
            }

            // Demands: North = 10..16 (Must_Hold), South = 8..12 (Must_Hold), East = 5..9 (May_Hold)
            // Warehouse stock capacity = 40 units. Minimize total allocation while satisfying constraints!
            Prob := Con.Create_Problem(
                "Robust_Inventory_Allocation",
                Variables = [
                    Con.Int_Var("North", 0, 40),
                    Con.Int_Var("South", 0, 40),
                    Con.Int_Var("East",  0, 40)
                ],
                Constraints = [
                    Con.Linear_Constraint("Warehouse_Capacity", [
                        (Var = "North", Coeff = 1),
                        (Var = "South", Coeff = 1),
                        (Var = "East",  Coeff = 1)
                    ], "<=", 40)
                ],
                Uncertain_Constraints = [
                    Con.Uncertain_Bound_Constraint("North_Robust", "North", ">=", 10, 16, Mode = "Must_Hold"),
                    Con.Uncertain_Bound_Constraint("South_Robust", "South", ">=", 8,  12, Mode = "Must_Hold"),
                    Con.Uncertain_Bound_Constraint("East_Flex",    "East",  ">=", 5,  9,  Mode = "May_Hold")
                ],
                Objective_Sense = "Minimize",
                Objective_Terms = [
                    (Var = "North", Coeff = 1),
                    (Var = "South", Coeff = 1),
                    (Var = "East",  Coeff = 1)
                ]
            )
            Sol := Workspace.Solve_Constraints(Prob)
            Must Sol.Status == "Optimal" Else "Infeasible_Allocation"
            A := Sol.Assignment

            North := Region_Plan.New(Region = "North", Allocated = A.North, Demand = 10..16, Critical = True)
            South := Region_Plan.New(Region = "South", Allocated = A.South, Demand = 8..12,  Critical = True)
            East  := Region_Plan.New(Region = "East",  Allocated = A.East,  Demand = 5..9,   Critical = False)

            // Enforce warehouse capacity + robust Must_Hold on North/South + May_Hold on East
            Workspace.Add_Conservation(
                Name = "Total_Warehouse_Limit",
                Scope = "Region_Plan",
                Field = "Allocated",
                Mode = "At_Most",
                Target = 40,
                Expected = "Total allocated units cannot exceed warehouse stock of 40"
            )
            Workspace.Add_Uncertain(
                Name = "North_Must_Cover_Worst_Case",
                Left = { North.Allocated },
                Operator = ">=",
                Right = { North.Demand },
                Mode = "Must_Hold",
                Expected = "North allocation must cover worst-case demand (10..16)"
            )
            Workspace.Add_Uncertain(
                Name = "East_May_Cover_Demand",
                Left = { East.Allocated },
                Operator = ">=",
                Right = { East.Demand },
                Mode = "May_Hold",
                Expected = "East allocation must at least meet optimistic demand (5..9)"
            )
            (Status = Sol.Status, Assignment = A, Objective = Sol.Objective_Value)
        """)
        self.assertTrue(setup.ok, setup.stall)
        self.assertEqual(setup.value["Status"], "Optimal")
        self.assertEqual(setup.value["Assignment"], {"North": 16, "South": 12, "East": 5})
        self.assertEqual(setup.value["Objective"], 33.0)

        # Lowering North to 14 (inside 10..16 -> Uncertain_Possible) fails Must_Hold & rolls back!
        under_north = p.execute("North.Allocated = 14")
        self.assertFalse(under_north.ok)
        self.assertEqual(under_north.stall["reason"], "Invariant_Violation")
        viol = under_north.stall["violation"]
        self.assertEqual(viol["rule"], "North_Must_Cover_Worst_Case")
        self.assertEqual(viol["kind"], "Uncertain")
        self.assertEqual(viol["uncertainty"]["status"], "Uncertain_Possible")
        self.assertEqual(p.execute("North.Allocated").value, 16)

        # East = 7 (inside 5..9) is allowed under May_Hold while total 16+12+7=35 <= 40
        self.assertTrue(p.execute("East.Allocated = 7").ok)
        # East = 4 (below 5..9 -> Necessarily_False) fails even May_Hold!
        under_east = p.execute("East.Allocated = 4")
        self.assertFalse(under_east.ok)
        self.assertEqual(under_east.stall["violation"]["uncertainty"]["status"], "Necessarily_False")
        self.assertEqual(p.execute("East.Allocated").value, 7)

    # ------------------------------------------------------------------
    # Pluggable Solver Backend & Action Synthesis
    # ------------------------------------------------------------------

    def test_pluggable_solver_backend_and_action_synthesis(self):
        class CustomEchoBackend:
            name = "custom_test_backend"

            def solve(self, problem: ConstraintProblemSpec) -> SolverResult:
                return SolverResult(
                    status="Satisfiable",
                    backend=self.name,
                    assignment={v.name: v.values[-1] for v in problem.variables},
                    nodes_explored=1,
                )

        register_solver_backend("custom_test_backend", CustomEchoBackend())
        self.assertIn("deterministic", list_solver_backends())
        self.assertIn("custom_test_backend", list_solver_backends())

        prob = ConstraintProblemSpec(
            name="Tiny",
            variables=(DomainVar.int_range("X", 1, 5),),
            constraints=(LinearConstraint("c1", {"X": 1}, ">=", 3),),
        )
        det = solve_constraints(prob, backend="deterministic")
        self.assertEqual(det.status, "Satisfiable")
        self.assertEqual(det.assignment, {"X": 3})

        ext = solve_constraints(prob, backend="custom_test_backend")
        self.assertEqual(ext.backend, "custom_test_backend")
        self.assertEqual(ext.assignment, {"X": 5})

        # Action synthesis: move traveler from R0 -> R1 -> R2 while avoiding unsafe R_Trap
        actions = [
            ActionSpec(
                name="enter_trap",
                precondition=lambda s: s["room"] == "R0",
                apply=lambda s: {**s, "room": "R_Trap", "has_exit": False},
            ),
            ActionSpec(
                name="walk_to_commons",
                precondition=lambda s: s["room"] == "R0",
                apply=lambda s: {**s, "room": "R1", "has_exit": True},
            ),
            ActionSpec(
                name="walk_to_gallery",
                precondition=lambda s: s["room"] == "R1",
                apply=lambda s: {**s, "room": "R2", "has_exit": True},
            ),
        ]
        plan = solve_action_plan(
            {"room": "R0", "has_exit": True},
            actions,
            goal=lambda s: s["room"] == "R2",
            invariants=(lambda s: s["has_exit"] is True,),
        )
        self.assertEqual(plan.status, "Satisfiable")
        self.assertEqual(plan.actions, ("walk_to_commons", "walk_to_gallery"))

    # ------------------------------------------------------------------
    # Adversarial Tests
    # ------------------------------------------------------------------

    def test_adversarial_nested_transactions_and_early_return_escape(self):
        p = self._open()
        self.assertTrue(p.execute("""
            Import Systems@"0.1.0"
            Barn  := Systems.Default_Stock("Barn", "boards", Level = 46)
            Fence := Systems.Default_Stock("Fence", "boards", Level = 0)
            Workspace.Add_Conservation(
                Name = "Boards_Conserved",
                Scope = "Systems.Stock",
                Field = "Level",
                Mode = "Preserve"
            )
            Function Try_Escape() -> Number : Write {
                Transaction {
                    Barn.Level = 999
                    Return 1
                }
                2
            }
            "ok"
        """).ok)

        # 1. Inner Transaction violates invariant inside outer Transaction; outer catches via Try -> clean state
        nested_caught = p.execute("""
            Transaction {
                Barn.Level = Barn.Level - 10
                Fence.Level = Fence.Level + 10
                Inner_Res := Try {
                    Transaction {
                        Barn.Level = 500
                    }
                } On_Stall {
                    "inner_blocked"
                }
                (Inner = Inner_Res, Barn = Barn.Level, Fence = Fence.Level)
            }
        """)
        self.assertTrue(nested_caught.ok, nested_caught.stall)
        self.assertEqual(nested_caught.value, {"Inner": "inner_blocked", "Barn": 36, "Fence": 10})

        # 2. Outer Transaction does a valid inner Transaction, then breaks conservation -> BOTH roll back!
        outer_fail = p.execute("""
            Transaction {
                Transaction {
                    Barn.Level = Barn.Level - 6
                    Fence.Level = Fence.Level + 6
                }
                Fence.Level = Fence.Level + 20
            }
        """)
        self.assertFalse(outer_fail.ok)
        self.assertEqual(outer_fail.stall["reason"], "Invariant_Violation")
        self.assertEqual(p.execute("(Barn = Barn.Level, Fence = Fence.Level)").value, {"Barn": 36, "Fence": 10})

        # 3. Attempting to bypass Transaction commit check via early `Return` inside a function fails & rolls back!
        escape_attempt = p.execute("Try_Escape()")
        self.assertFalse(escape_attempt.ok)
        self.assertEqual(escape_attempt.stall["reason"], "Invariant_Violation")
        self.assertEqual(p.execute("Barn.Level").value, 36)

    def test_adversarial_indirect_object_references(self):
        p = self._open()
        self.assertTrue(p.execute("""
            Import Systems@"0.1.0"
            Barn  := Systems.Default_Stock("Barn", "boards", Level = 46)
            Fence := Systems.Default_Stock("Fence", "boards", Level = 0)
            Workspace.Add_Conservation(
                Name = "Boards_Conserved",
                Scope = "Systems.Stock",
                Field = "Level",
                Mode = "Preserve"
            )
            Alias_Ref := Barn
            Bag       := [Barn, Fence]
            Box       := (Primary = Barn, Secondary = Fence)
            Sneaky    := { Barn.Level = 123 }
            "ok"
        """).ok)

        # Attack 1: Variable alias
        self.assertFalse(p.execute("Alias_Ref.Level = 999").ok)
        self.assertEqual(p.execute("Barn.Level").value, 46)

        # Attack 2: List element reference
        self.assertFalse(p.execute("Bag[0].Level = 0").ok)
        self.assertEqual(p.execute("Barn.Level").value, 46)

        # Attack 3: Record field reference
        self.assertFalse(p.execute("Box.Primary.Level = 10").ok)
        self.assertEqual(p.execute("Barn.Level").value, 46)

        # Attack 4: Captured Logic closure
        self.assertFalse(p.execute("Sneaky.Run()").ok)
        self.assertEqual(p.execute("Barn.Level").value, 46)

    def test_adversarial_generated_relations_and_invariant_tampering(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        db = tmp / "adv.db"
        p = self._open(GREENHOUSE_PROJECT, db=db)

        self.assertTrue(p.execute("""
            Workspace.Add_Invariant(
                Name = "Reservoir_Cap",
                Scope = "Irrigation.Reservoir",
                Check = { Self.Liters >= 0 and Self.Liters <= 100 },
                Expected = "0 <= Liters <= 100",
                Protected = True
            )
            Workspace.Lock_Invariants()
            "locked"
        """).ok)

        # 1. Attempting to remove or overwrite protected/locked invariant fails
        rm = p.execute('Workspace.Remove_Invariant("Reservoir_Cap")')
        self.assertFalse(rm.ok)
        self.assertEqual(rm.stall["reason"], "Invariant_Tampering_Forbidden")

        overwrite = p.execute("""
            Workspace.Add_Invariant(Name = "Reservoir_Cap", Scope = "Irrigation.Reservoir", Check = { True })
        """)
        self.assertFalse(overwrite.ok)
        self.assertEqual(overwrite.stall["reason"], "Invariant_Tampering_Forbidden")

        # 2. Dynamically defined alternative Write relation attempting to overflow capacity is blocked & rolled back
        self.assertTrue(p.execute("""
            Relation Irrigation.Reservoir.Sneaky_Overfill(Extra: Number) -> Number : Write {
                Self.Liters = Self.Liters + Extra
                Self.Liters
            }
        """).ok)
        overflow = p.execute("Tank.Sneaky_Overfill(500)")
        self.assertFalse(overflow.ok)
        self.assertEqual(overflow.stall["reason"], "Invariant_Violation")
        self.assertEqual(p.execute("Tank.Liters").value, 40)

        # 3. Valid v7 generated Read relation cannot bypass or remove invariants, and invariants survive DB restart!
        miss = p.execute("Tank.Can_Water(6, 3)")
        cand = p.generate_relation(
            miss,
            intent="Check whether reservoir has enough water",
            example="18 suffices",
            counterexample="17 falls short",
            source="""Relation Irrigation.Reservoir.Can_Water(Beds: Number, Per_Bed: Number) -> Boolean : Read {
                Self.Liters >= Garden.Required(Beds, Per_Bed)
            }""",
        )
        trial = p.validate_relation(
            cand,
            example={"fields": {"Liters": 18}, "args": [6, 3], "expected": True},
            counterexample={"fields": {"Liters": 17}, "args": [6, 3], "expected": False},
        )
        rev = p.review_relation(cand, trial, decision="Accept")
        self.assertTrue(p.install_relation(cand, trial, rev.review).ok)
        p.close()

        # Reopen after restart -> invariant AND lock persist via deterministic replay!
        p2 = self._open(GREENHOUSE_PROJECT, db=db)
        self.assertEqual(p2.execute("Tank.Can_Water(6, 3)").value, True)
        post_restart_attack = p2.execute("Tank.Sneaky_Overfill(500)")
        self.assertFalse(post_restart_attack.ok)
        self.assertEqual(post_restart_attack.stall["reason"], "Invariant_Violation")
        self.assertEqual(p2.execute("Tank.Liters").value, 40)


if __name__ == "__main__":
    unittest.main()
