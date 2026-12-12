# Uypocode Workspace Debug Dump (Tick 20)

## Registered Structures
- **Chamber** (`Session`, mode=`Strict`, extensible=True, read_only=False): `{"Open_Boundary": {"default": null, "required": false, "type": "Any"}, "Tension": {"default": 0, "required": false, "type": "Number"}, "Title": {"required": true, "type": "Text"}}`

## Live Bindings & Instances
- **Before** = `{"__uypo__": "SnapshotRef", "instance_id": "inst-0702459a", "label": "First_Contact", "snapshot_id": "snap-747996c2"}`
- **Root_Room** -> `Chamber` (`inst-0702459a`, sha=`bd0b47f4364874bc`): `{"Open_Boundary": {"Reason": "Map_Vs_Territory", "Yield": "Unresolved_Threshold", "__uypo__": "Productive_Stall"}, "Tension": 5, "Title": "Beneath_The_Tree"}`

## Epistemic Records (Proposals, Stalls, Productive Stalls)
- `stl-64d0b3f7` [Stall / Active]: `{"__uypo__": "Stall", "detail": "Unexpected token Token('$END', '') at line 1, column 25.", "expected": ["COMMA", "LBRACE", "LPAR"], "reason": "Syntax_Error", "resume_hint": "Check Uypocode v6 syntax (braces, `:=` vs `=`, or valid keyword placement).", "snippet": "Structure Table : legs, top\n                        ^", "span": [1, 25, 1, 25]}`
- `stl-6541d2d1` [Stall / Active]: `{"__uypo__": "Stall", "detail": "Unexpected token Token('COLON', ':') at line 1, column 23.", "expected": ["COMMA", "LBRACE", "LPAR"], "reason": "Syntax_Error", "resume_hint": "Check Uypocode v6 syntax (braces, `:=` vs `=`, or valid keyword placement).", "snippet": "Structure Table : legs:4, top:flat\n                      ^", "span": [1, 23, 1, 23]}`
- `stl-59b8eb18` [Stall / Active]: `{"__uypo__": "Stall", "detail": "Unexpected token Token('EQ', '=') at line 1, column 23.", "expected": ["COMMA", "LBRACE", "LPAR"], "reason": "Syntax_Error", "resume_hint": "Check Uypocode v6 syntax (braces, `:=` vs `=`, or valid keyword placement).", "snippet": "Structure Table : legs=4, top=flat\n                      ^", "span": [1, 23, 1, 23]}`
- `stl-edf06cb7` [Stall / Active]: `{"__uypo__": "Stall", "detail": "Unexpected token Token('NUMBER', '4') at line 1, column 19.", "expected": ["IDENT"], "reason": "Syntax_Error", "resume_hint": "Check Uypocode v6 syntax (braces, `:=` vs `=`, or valid keyword placement).", "snippet": "Structure Table : 4 legs, flat top\n                  ^", "span": [1, 19, 1, 19]}`
- `stl-a5bfafd4` [Stall / Active]: `{"__uypo__": "Stall", "detail": "Cannot divide by zero.", "reason": "Division_By_Zero", "source": "Processor"}`
- `stl-3609175e` [Stall / Active]: `{"__uypo__": "Stall", "detail": "No terminal matches '╥' in the current parser context, at line 1 col 19", "expected": [], "reason": "Syntax_Error", "resume_hint": "Check Uypocode v6 syntax (braces, `:=` vs `=`, or valid keyword placement).", "snippet": "Structure Table : ╥\n                  ^", "span": [1, 19, 1, 19]}`
- `pstl-8f5b7133` [Productive_Stall / Persistent]: `{"Reason": "Map_Vs_Territory", "Yield": "Unresolved_Threshold", "__uypo__": "Productive_Stall"}`
- `pstl-3ec178c2` [Productive_Stall / Persistent]: `{"Reason": "Map_Vs_Territory", "Yield": "Unresolved_Threshold", "__uypo__": "Productive_Stall"}`

## Recent FIFO Queue
- #1 [Done] (Canonical -> deterministic_local): `Structure Chamber : Extensible {`
- #2 [Done] (Precise_English -> deterministic_local): `Root_Room := Chamber.New(Title = "Beneath_The_Tree", Tension = 2)`
- #3 [Done] (Canonical -> deterministic_local): `Before := Root_Room.Snapshot(Label = "First_Contact")`
- #4 [Done] (Precise_English -> deterministic_local): `Root_Room.Tension = 5`
- #5 [Done] (Canonical -> deterministic_local): `Root_Room.Open_Boundary = Productive_Stall(Reason = "Map_Vs_Territory", Yield = "Unresolved_Threshold")`
- #6 [Done] (Canonical -> deterministic_local): `Root_Room.Diff(Before)`
- #7 [Stalled] (Canonical -> deterministic_local): `(10 / 0)`
- #8 [Pending] (Precise_English -> deterministic_local): `Root_Room := Chamber.New(Title = "Beneath_The_Tree", Tension = 2)`

## Recent Execution Log
- log#1 (tick 1, q#1) **ENQUEUED** [deterministic_local]: `{"source": "Structure Chamber : Extensible {\n    Title: Text\n    Tension: Number = 0\n    Open_Boundary: Any = Null\n}", "surface": "Canonical"}`
- log#2 (tick 2, q#1) **COMMITTED** [Python_Strict]: `{"result": {"registered_structure": "Chamber"}}`
- log#3 (tick 3, q#2) **ENQUEUED** [deterministic_local]: `{"source": "Root_Room := Chamber.New(Title = \"Beneath_The_Tree\", Tension = 2)", "surface": "Precise_English"}`
- log#4 (tick 4, q#2) **COMMITTED** [Python_Strict]: `{"result": {"bound": "Root_Room", "value": {"__uypo__": "InstanceRef", "instance_id": "inst-0702459a", "structure_name": "Chamber"}}}`
- log#5 (tick 5, q#3) **ENQUEUED** [deterministic_local]: `{"source": "Before := Root_Room.Snapshot(Label = \"First_Contact\")", "surface": "Canonical"}`
- log#6 (tick 6, q#3) **COMMITTED** [Python_Strict]: `{"result": {"bound": "Before", "value": {"__uypo__": "SnapshotRef", "instance_id": "inst-0702459a", "label": "First_Contact", "snapshot_id": "snap-747996c2"}}}`
- log#7 (tick 7, q#4) **ENQUEUED** [deterministic_local]: `{"source": "Root_Room.Tension = 5", "surface": "Precise_English"}`
- log#8 (tick 8, q#4) **COMMITTED** [Python_Strict]: `{"result": {"field": "Tension", "instance_id": "inst-0702459a", "value": 5}}`
- log#9 (tick 9, q#5) **ENQUEUED** [deterministic_local]: `{"source": "Root_Room.Open_Boundary = Productive_Stall(Reason = \"Map_Vs_Territory\", Yield = \"Unresolved_Threshold\")", "surface": "Canonical"}`
- log#10 (tick 10, q#5) **COMMITTED** [Python_Strict]: `{"result": {"field": "Open_Boundary", "instance_id": "inst-0702459a", "value": {"Reason": "Map_Vs_Territory", "Yield": "Unresolved_Threshold", "__uypo__": "Productive_Stall"}}}`
- log#11 (tick 11, q#6) **ENQUEUED** [deterministic_local]: `{"source": "Root_Room.Diff(Before)", "surface": "Canonical"}`
- log#12 (tick 12, q#6) **COMMITTED** [Python_Strict]: `{"result": {"Open_Boundary": {"From": null, "To": {"Reason": "Map_Vs_Territory", "Yield": "Unresolved_Threshold", "__uypo__": "Productive_Stall"}}, "Tension": {"From": 2, "To": 5}}}`
- log#13 (tick 13, q#7) **ENQUEUED** [deterministic_local]: `{"source": "(10 / 0)", "surface": "Canonical"}`
- log#14 (tick 14, q#7) **STALL** [Python_Strict]: `{"__uypo__": "Stall", "detail": "Cannot divide by zero.", "reason": "Division_By_Zero", "record_id": "stl-a5bfafd4", "source": "Processor"}`
- log#15 (tick 15, q#None) **PARSE_STALL** [Parser]: `{"__uypo__": "Stall", "detail": "No terminal matches '╥' in the current parser context, at line 1 col 19", "expected": [], "reason": "Syntax_Error", "record_id": "stl-3609175e", "resume_hint": "Check Uypocode v6 syntax (braces, `:=` vs `=`, or valid keyword placement).", "snippet": "Structure Table : ╥\n                  ^", "span": [1, 19, 1, 19]}`
- log#16 (tick 16, q#None) **PARSE_STALL** [Parser]: `{"__uypo__": "Stall", "detail": "Unexpected token Token('NUMBER', '4') at line 1, column 19.", "expected": ["IDENT"], "reason": "Syntax_Error", "record_id": "stl-edf06cb7", "resume_hint": "Check Uypocode v6 syntax (braces, `:=` vs `=`, or valid keyword placement).", "snippet": "Structure Table : 4 legs, flat top\n                  ^", "span": [1, 19, 1, 19]}`
- log#17 (tick 17, q#None) **PARSE_STALL** [Parser]: `{"__uypo__": "Stall", "detail": "Unexpected token Token('EQ', '=') at line 1, column 23.", "expected": ["COMMA", "LBRACE", "LPAR"], "reason": "Syntax_Error", "record_id": "stl-59b8eb18", "resume_hint": "Check Uypocode v6 syntax (braces, `:=` vs `=`, or valid keyword placement).", "snippet": "Structure Table : legs=4, top=flat\n                      ^", "span": [1, 23, 1, 23]}`
- log#18 (tick 18, q#None) **PARSE_STALL** [Parser]: `{"__uypo__": "Stall", "detail": "Unexpected token Token('COLON', ':') at line 1, column 23.", "expected": ["COMMA", "LBRACE", "LPAR"], "reason": "Syntax_Error", "record_id": "stl-6541d2d1", "resume_hint": "Check Uypocode v6 syntax (braces, `:=` vs `=`, or valid keyword placement).", "snippet": "Structure Table : legs:4, top:flat\n                      ^", "span": [1, 23, 1, 23]}`
- log#19 (tick 19, q#None) **PARSE_STALL** [Parser]: `{"__uypo__": "Stall", "detail": "Unexpected token Token('$END', '') at line 1, column 25.", "expected": ["COMMA", "LBRACE", "LPAR"], "reason": "Syntax_Error", "record_id": "stl-64d0b3f7", "resume_hint": "Check Uypocode v6 syntax (braces, `:=` vs `=`, or valid keyword placement).", "snippet": "Structure Table : legs, top\n                        ^", "span": [1, 25, 1, 25]}`
- log#20 (tick 20, q#8) **ENQUEUED** [deterministic_local]: `{"source": "Root_Room := Chamber.New(Title = \"Beneath_The_Tree\", Tension = 2)", "surface": "Precise_English"}`
