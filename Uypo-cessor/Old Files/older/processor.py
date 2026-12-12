"""processor.py — Running FIFO Uypocode v6 Processor backed by SQLite + optional Ollama."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.table import Table

from uypo_parser import (
    ASTNode,
    AssignStmt,
    BinaryOp,
    BindStmt,
    BoolLiteral,
    CallExpr,
    DictionaryDecl,
    ExecutionRoute,
    ExprStmt,
    FieldAccess,
    FunctionDecl,
    ListLiteral,
    ModuleNode,
    NullLiteral,
    NumberLiteral,
    OllamaSemanticProvider,
    ParseDiagnostic,
    ParseResult,
    RecordLiteral,
    RelationDecl,
    Span,
    StringLiteral,
    StructureDecl,
    UnaryOp,
    UypoParser,
    VarRef,
    classify_route,
    project_for_llm,
    render_canonical,
)
from workspace_db import WorkspaceDB

console = Console()


def _stall(reason: str, detail: str, source: str = "Processor") -> dict[str, Any]:
    return {"__uypo__": "Stall", "reason": reason, "source": source, "detail": detail}


def _is_stall(val: Any) -> bool:
    return isinstance(val, dict) and val.get("__uypo__") == "Stall"


class UypoProcessor:
    def __init__(
        self,
        db_path: str = "workspace.db",
        ollama_model: str | None = None,
        ollama_url: str = "http://localhost:11434",
    ) -> None:
        self.db = WorkspaceDB(db_path)
        self.parser = UypoParser()
        self.provider = (
            OllamaSemanticProvider(model=ollama_model, base_url=ollama_url)
            if ollama_model
            else None
        )

    # -------------------------------------------------------------------------
    # Stage 1: Parse & Enqueue (FIFO Ingestion)
    # -------------------------------------------------------------------------

    def ingest(self, source: str) -> list[int]:
        text = source.strip()
        if not text:
            return []

        res = self.parser.parse(text, surface="auto")

        # Valid Canonical or Precise English -> enqueue each item in strict FIFO order
        if res.ok and res.ast is not None:
            seqs: list[int] = []
            for item in res.ast.items:
                canon = render_canonical(item)
                single_mod = ModuleNode(items=(item,))
                single_res = ParseResult(
                    ok=True,
                    surface=res.surface,
                    ast=single_mod,
                    canonical_source=canon,
                )
                decision = classify_route(single_res)
                seq = self.db.enqueue(
                    surface="Precise_English" if res.surface == "cnl" else "Canonical",
                    route=decision.route.value,
                    raw_source=canon,
                    canonical_source=canon,
                    ast_dict=item.to_dict(),
                )
                seqs.append(seq)
            return seqs

        # Parse failed: if an Ollama Semantic_Provider is attached, enqueue for Guided LLM repair
        if self.provider is not None:
            diag_dicts = [d.to_stall_dict() for d in res.diagnostics]
            seq = self.db.enqueue(
                surface="Natural_Prose",
                route=ExecutionRoute.LLM_SEMANTIC.value,
                raw_source=text,
                canonical_source=None,
                ast_dict={"diagnostics": diag_dicts},
            )
            return [seq]

        # Strict mode with no Semantic_Provider: fail closed immediately
        diag = res.diagnostics[0].to_stall_dict()
        rec_id = self.db.add_epistemic("Stall", "Active", diag)
        self.db.log(self.db.next_tick(), None, "Parser", "PARSE_STALL", {"record_id": rec_id, **diag})
        self.db.conn.commit()
        console.print(f"[red]Stall ({rec_id}):[/red] {diag['reason']} — {diag['detail']}")
        return []

    # -------------------------------------------------------------------------
    # Stage 2: FIFO Worker Step (Strict Python Fast-Path vs. Ollama LLM Path)
    # -------------------------------------------------------------------------

    def step_once(self) -> dict[str, Any] | None:
        row = self.db.claim_next_pending()
        if row is None:
            return None

        seq = int(row["seq"])
        route = row["route"]
        tick = self.db.next_tick()

        if route == ExecutionRoute.DETERMINISTIC_LOCAL.value and row["canonical_source"]:
            parsed = self.parser.parse_canonical(row["canonical_source"])
            if not parsed.ok or parsed.ast is None or not parsed.ast.items:
                err = _stall("Reparse_Failed", "Queued canonical source failed Lark re-parse.")
                self.db.finish_queue_item(seq, "Stalled", err)
                self.db.log(tick, seq, "Python_Strict", "STALL", err)
                self.db.conn.commit()
                return {"seq": seq, "status": "Stalled", "result": err}

            result = self._eval_item(parsed.ast.items[0], seq)
            if _is_stall(result):
                rec_id = self.db.add_epistemic("Stall", "Active", result, source_seq=seq)
                self.db.finish_queue_item(seq, "Stalled", result)
                self.db.log(tick, seq, "Python_Strict", "STALL", {"record_id": rec_id, **result})
                self.db.conn.commit()
                return {"seq": seq, "status": "Stalled", "result": result}

            self.db.finish_queue_item(seq, "Done", result)
            self.db.log(tick, seq, "Python_Strict", "COMMITTED", {"result": result})
            self.db.conn.commit()
            return {"seq": seq, "status": "Done", "result": result}

        # Slow Path: LLM Semantic Provider (Guided / Open / Natural Prose)
        return self._run_llm_worker(row, tick)

    def drain(self) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        while True:
            out = self.step_once()
            if out is None:
                break
            results.append(out)
        return results

    def _run_llm_worker(self, row: Any, tick: int) -> dict[str, Any]:
        seq = int(row["seq"])
        if self.provider is None:
            err = _stall(
                "Missing_Capability",
                "Item requires Semantic_Provider. Restart with --ollama-model <model>.",
                source="LLM_Worker",
            )
            self.db.add_epistemic("Stall", "Active", err, source_seq=seq)
            self.db.finish_queue_item(seq, "Stalled", err)
            self.db.log(tick, seq, "LLM_Semantic", "STALL", err)
            self.db.conn.commit()
            return {"seq": seq, "status": "Stalled", "result": err}

        # Build compact AST + live workspace slice so we never dump the entire DB into the prompt
        loaded_mods: list[ModuleNode] = []
        for src in self.db.all_registry_sources():
            r = self.parser.parse_canonical(src)
            if r.ok and r.ast is not None:
                loaded_mods.append(r.ast)

        reg_slice = project_for_llm(loaded_mods, max_chars=2000) if loaded_mods else ""
        ws_slice = self.db.build_workspace_slice(max_chars=1200)
        combined_slice = "\n\n".join(part for part in (reg_slice, ws_slice) if part)

        diag = ParseDiagnostic(
            code="Guided_Translation",
            message="Translate or resolve into valid Canonical Uypocode v6 using active workspace symbols.",
            span=Span(1, 1, 1, len(row["raw_source"])),
        )

        try:
            candidate_code = self.provider.propose_canonical(row["raw_source"], diag, combined_slice)
        except Exception as exc:
            err = _stall("Semantic_Provider_Failed", str(exc), source=self.provider.name)
            self.db.add_epistemic("Stall", "Active", err, source_seq=seq)
            self.db.finish_queue_item(seq, "Stalled", err)
            self.db.log(tick, seq, "LLM_Semantic", "STALL", err)
            self.db.conn.commit()
            return {"seq": seq, "status": "Stalled", "result": err}

        # Mandatory Lark loopback verification before boxing as Semantic_Proposal
        verified = self.parser.parse_canonical(candidate_code)
        if not verified.ok or verified.ast is None:
            err = _stall(
                "Proposal_Syntax_Rejected",
                f"LLM output failed Lark verification: {candidate_code[:160]}",
                source=self.provider.name,
            )
            self.db.add_epistemic("Stall", "Active", err, source_seq=seq)
            self.db.finish_queue_item(seq, "Stalled", err)
            self.db.log(tick, seq, "LLM_Semantic", "PROPOSAL_REJECTED", err)
            self.db.conn.commit()
            return {"seq": seq, "status": "Stalled", "result": err}

        canonical_proposal = render_canonical(verified.ast)
        proposal_payload = {
            "__uypo__": "Semantic_Proposal",
            "source_text": row["raw_source"],
            "proposed_canonical": canonical_proposal,
            "provider": self.provider.name,
        }
        prop_id = self.db.add_epistemic("Semantic_Proposal", "Pending", proposal_payload, source_seq=seq)
        self.db.finish_queue_item(seq, "Waiting_Proposal", proposal_payload, proposal_id=prop_id)
        self.db.log(tick, seq, "LLM_Semantic", "PROPOSAL_CREATED", {"proposal_id": prop_id, **proposal_payload})
        self.db.conn.commit()
        return {"seq": seq, "status": "Waiting_Proposal", "proposal_id": prop_id, "result": proposal_payload}

    # -------------------------------------------------------------------------
    # Proposal Gate (Feedback back into FIFO Queue)
    # -------------------------------------------------------------------------

    def accept_proposal(self, proposal_id: str) -> int | None:
        rec = self.db.get_epistemic(proposal_id)
        if rec is None or rec["kind"] != "Semantic_Proposal" or rec["status"] != "Pending":
            console.print(f"[red]No pending proposal found with ID '{proposal_id}'.[/red]")
            return None

        payload = json.loads(rec["payload_json"])
        canon = payload["proposed_canonical"]
        parsed = self.parser.parse_canonical(canon)
        if not parsed.ok or parsed.ast is None:
            console.print("[red]Stored proposal failed Lark re-verification.[/red]")
            return None

        self.db.update_epistemic_status(proposal_id, "Accepted")
        if rec["source_seq"] is not None:
            self.db.finish_queue_item(int(rec["source_seq"]), "Done", {"accepted_proposal": proposal_id})

        # Feed accepted code back through the FIFO queue so it hits the exact same commit gate
        last_seq = None
        for item in parsed.ast.items:
            item_canon = render_canonical(item)
            last_seq = self.db.enqueue(
                surface="LLM_Feedback",
                route=ExecutionRoute.DETERMINISTIC_LOCAL.value,
                raw_source=item_canon,
                canonical_source=item_canon,
                ast_dict=item.to_dict(),
            )
        return last_seq

    def reject_proposal(self, proposal_id: str) -> None:
        rec = self.db.get_epistemic(proposal_id)
        if rec is None or rec["status"] != "Pending":
            console.print(f"[red]No pending proposal found with ID '{proposal_id}'.[/red]")
            return
        self.db.update_epistemic_status(proposal_id, "Rejected")
        if rec["source_seq"] is not None:
            self.db.finish_queue_item(int(rec["source_seq"]), "Rejected", {"rejected_proposal": proposal_id})
        self.db.log(self.db.next_tick(), rec["source_seq"], "Commit_Gate", "PROPOSAL_REJECTED", {"proposal_id": proposal_id})
        self.db.conn.commit()
        console.print(f"[yellow]Rejected {proposal_id}. Workspace untouched.[/yellow]")

    # -------------------------------------------------------------------------
    # Stage 3: Minimal Deterministic Python Evaluator (Strict Fast-Path)
    # -------------------------------------------------------------------------

    def _eval_item(self, node: ASTNode, seq: int) -> Any:
        if isinstance(node, DictionaryDecl):
            version = "0.0.0-draft"
            mode = "Strict"
            for k, v in node.properties:
                if k == "Version" and isinstance(v, StringLiteral):
                    version = v.value
                elif k == "Mode" and isinstance(v, VarRef):
                    mode = v.name
            self.db.save_module(node.name, version, render_canonical(node), node.to_dict())
            for decl in node.declarations:
                if isinstance(decl, StructureDecl):
                    self._register_structure(decl, module_name=node.name, default_mode=mode)
            return {"registered_dictionary": f"{node.name}@{version}"}

        if isinstance(node, StructureDecl):
            self.db.save_module(f"Session.{node.name}", "0.0.0-draft", render_canonical(node), node.to_dict())
            self._register_structure(node, module_name="Session", default_mode="Strict")
            return {"registered_structure": node.name}

        if isinstance(node, (RelationDecl, FunctionDecl)):
            key = f"{'.'.join(node.subject_path)}.{node.name}" if isinstance(node, RelationDecl) else node.name
            self.db.save_module(f"Session.{key}", "0.0.0-draft", render_canonical(node), node.to_dict())
            return {"registered_callable": key}

        if isinstance(node, BindStmt):
            val = self._eval_expr(node.value, seq)
            if _is_stall(val):
                return val
            self.db.set_binding(node.name, val)
            return {"bound": node.name, "value": val}

        if isinstance(node, AssignStmt):
            val = self._eval_expr(node.value, seq)
            if _is_stall(val):
                return val
            if isinstance(node.target, VarRef):
                exists, _ = self.db.get_binding(node.target.name)
                if not exists:
                    return _stall("Unknown_Binding", f"Binding '{node.target.name}' does not exist.")
                self.db.set_binding(node.target.name, val)
                return {"assigned": node.target.name, "value": val}
            if isinstance(node.target, FieldAccess):
                target_val = self._eval_expr(node.target.target, seq)
                if _is_stall(target_val):
                    return target_val
                return self._write_instance_field(target_val, node.target.attr, val, seq)
            return _stall("Invalid_Assign_Target", "Unsupported assignment target.")

        if isinstance(node, ExprStmt):
            return self._eval_expr(node.expr, seq)

        return {"note": f"Stored {type(node).__name__}"}

    def _register_structure(self, decl: StructureDecl, module_name: str, default_mode: str) -> None:
        mod_names = {m.name for m in decl.modifiers}
        mode = "Open" if "Open" in mod_names else ("Guided" if "Guided" in mod_names else default_mode)
        fields: dict[str, Any] = {}
        for f in decl.fields:
            spec: dict[str, Any] = {
                "type": render_canonical(f.type_expr) if f.type_expr else "Any",
                "required": f.default is None,
            }
            if f.default is not None:
                spec["default"] = self._eval_expr(f.default, seq=0)
            fields[f.name] = spec

        self.db.save_structure(
            name=decl.name,
            module_name=module_name,
            parent_name=decl.extends,
            mode=mode,
            extensible="Extensible" in mod_names,
            read_only="Read_Only" in mod_names,
            abstract="Abstract" in mod_names,
            fields=fields,
        )

    def _write_instance_field(self, ref: Any, field_name: str, value: Any, seq: int) -> Any:
        if not (isinstance(ref, dict) and ref.get("__uypo__") == "InstanceRef"):
            return _stall("Type_Mismatch", f"Cannot set field '{field_name}' on non-Instance.")

        row = self.db.get_instance(ref["instance_id"])
        if row is None:
            return _stall("Deleted_Instance", f"Instance '{ref['instance_id']}' not found.")
        if row["read_only"]:
            return _stall("Read_Only_Violation", f"Instance '{ref['instance_id']}' is Read_Only.")

        struct = self.db.get_structure(row["structure_name"])
        schema = json.loads(struct["fields_json"]) if struct else {}
        fields = json.loads(row["payload_json"])

        if field_name not in schema and not bool(row["extensible"]):
            return _stall("Unknown_Field", f"Field '{field_name}' is not declared on closed Structure '{row['structure_name']}'.")

        fields[field_name] = value
        self.db.update_instance_fields(ref["instance_id"], fields)
        if isinstance(value, dict) and value.get("__uypo__") == "Productive_Stall":
            self.db.add_epistemic("Productive_Stall", "Persistent", value, source_seq=seq)
        return {"instance_id": ref["instance_id"], "field": field_name, "value": value}

    def _eval_expr(self, node: ASTNode, seq: int) -> Any:
        if isinstance(node, NumberLiteral):
            return node.value
        if isinstance(node, StringLiteral):
            return node.value
        if isinstance(node, BoolLiteral):
            return node.value
        if isinstance(node, NullLiteral):
            return None
        if isinstance(node, ListLiteral):
            vals = [self._eval_expr(e, seq) for e in node.elements]
            for v in vals:
                if _is_stall(v):
                    return v
            return vals
        if isinstance(node, RecordLiteral):
            rec: dict[str, Any] = {}
            for f in node.fields:
                v = self._eval_expr(f.value, seq)
                if _is_stall(v):
                    return v
                rec[f.name] = v
            return rec
        if isinstance(node, VarRef):
            exists, val = self.db.get_binding(node.name)
            if exists:
                return val
            if self.db.get_structure(node.name) is not None:
                return {"__uypo__": "StructureRef", "name": node.name}
            return _stall("Unknown_Binding", f"Identifier '{node.name}' is not bound.")
        if isinstance(node, UnaryOp):
            operand = self._eval_expr(node.operand, seq)
            if _is_stall(operand):
                return operand
            if node.op == "-" and isinstance(operand, (int, float)) and not isinstance(operand, bool):
                return -operand
            if node.op == "not" and isinstance(operand, bool):
                return not operand
            return _stall("Type_Mismatch", f"Invalid unary '{node.op}' on {type(operand).__name__}.")
        if isinstance(node, BinaryOp):
            left = self._eval_expr(node.left, seq)
            if _is_stall(left):
                return left
            right = self._eval_expr(node.right, seq)
            if _is_stall(right):
                return right
            return self._eval_binop(node.op, left, right)
        if isinstance(node, FieldAccess):
            target = self._eval_expr(node.target, seq)
            if _is_stall(target):
                return target
            if isinstance(target, dict) and target.get("__uypo__") == "InstanceRef":
                row = self.db.get_instance(target["instance_id"])
                if row is None:
                    return _stall("Deleted_Instance", "Instance was deleted.")
                fields = json.loads(row["payload_json"])
                if node.attr in fields:
                    return fields[node.attr]
                return _stall("Unknown_Member", f"No field '{node.attr}' on {row['structure_name']}.")
            if isinstance(target, dict) and node.attr in target:
                return target[node.attr]
            return _stall("Unknown_Member", f"Cannot access '.{node.attr}'.")
        if isinstance(node, CallExpr):
            return self._eval_call(node, seq)
        return _stall("Unsupported_Expr", f"Evaluator does not yet execute {type(node).__name__}.")

    def _eval_binop(self, op: str, left: Any, right: Any) -> Any:
        if op == "==":
            return left == right
        if op == "!=":
            return left != right
        if op in ("and", "or"):
            if not (isinstance(left, bool) and isinstance(right, bool)):
                return _stall("Type_Mismatch", f"'{op}' requires Boolean operands.")
            return (left and right) if op == "and" else (left or right)
        if op == "+" and isinstance(left, str) and isinstance(right, str):
            return left + right
        if isinstance(left, (int, float)) and isinstance(right, (int, float)) and not isinstance(left, bool) and not isinstance(right, bool):
            if op == "+":
                return left + right
            if op == "-":
                return left - right
            if op == "*":
                return left * right
            if op in ("/", "%"):
                if right == 0:
                    return _stall("Division_By_Zero", "Cannot divide by zero.")
                return (left / right) if op == "/" else (left % right)
            if op == "<":
                return left < right
            if op == "<=":
                return left <= right
            if op == ">":
                return left > right
            if op == ">=":
                return left >= right
        return _stall("Type_Mismatch", f"Operator '{op}' invalid for {type(left).__name__} and {type(right).__name__}.")

    def _eval_call(self, node: CallExpr, seq: int) -> Any:
        # Built-in constructors: Productive_Stall(...)
        if isinstance(node.callee, VarRef) and node.callee.name == "Productive_Stall":
            kwargs = {}
            for a in node.args:
                v = self._eval_expr(a.value, seq)
                if _is_stall(v):
                    return v
                kwargs[a.name or "arg"] = v
            ps = {"__uypo__": "Productive_Stall", **kwargs}
            self.db.add_epistemic("Productive_Stall", "Persistent", ps, source_seq=seq)
            return ps

        # Method calls: Target.Method(...)
        if isinstance(node.callee, FieldAccess):
            method = node.callee.attr
            # Structure.New(...)
            if method == "New" and isinstance(node.callee.target, VarRef):
                return self._instantiate(node.callee.target.name, node.args, seq)

            target = self._eval_expr(node.callee.target, seq)
            if method == "Inspect":
                if isinstance(target, dict) and target.get("__uypo__") == "InstanceRef":
                    row = self.db.get_instance(target["instance_id"])
                    return {
                        "Kind": "Instance",
                        "Instance_ID": target["instance_id"],
                        "Structure": target["structure_name"],
                        "Fields": json.loads(row["payload_json"]) if row else {},
                    }
                return {"Kind": target.get("__uypo__", "Value") if isinstance(target, dict) else "Value", "Value": target}

            if _is_stall(target):
                return target

            if method == "Snapshot" and isinstance(target, dict) and target.get("__uypo__") == "InstanceRef":
                row = self.db.get_instance(target["instance_id"])
                if row is None:
                    return _stall("Deleted_Instance", "Cannot snapshot deleted instance.")
                label = ""
                for a in node.args:
                    if a.name == "Label" or a.name is None:
                        label = str(self._eval_expr(a.value, seq))
                snap_id = self.db.save_snapshot(
                    target["instance_id"], row["structure_name"], label, json.loads(row["payload_json"])
                )
                return {"__uypo__": "SnapshotRef", "snapshot_id": snap_id, "instance_id": target["instance_id"], "label": label}

            if method == "Diff" and isinstance(target, dict) and target.get("__uypo__") == "InstanceRef" and node.args:
                snap_ref = self._eval_expr(node.args[0].value, seq)
                row = self.db.get_instance(target["instance_id"])
                snap_row = self.db.get_snapshot(snap_ref["snapshot_id"]) if isinstance(snap_ref, dict) else None
                if row is None or snap_row is None:
                    return _stall("Snapshot_Mismatch", "Could not resolve Instance or Snapshot for Diff.")
                curr = json.loads(row["payload_json"])
                prev = json.loads(snap_row["payload_json"])
                return {k: {"From": prev.get(k), "To": curr.get(k)} for k in sorted(set(curr) | set(prev)) if curr.get(k) != prev.get(k)}

            if method == "Restore" and isinstance(target, dict) and target.get("__uypo__") == "InstanceRef" and node.args:
                snap_ref = self._eval_expr(node.args[0].value, seq)
                snap_row = self.db.get_snapshot(snap_ref["snapshot_id"]) if isinstance(snap_ref, dict) else None
                if snap_row is None or snap_row["instance_id"] != target["instance_id"]:
                    return _stall("Snapshot_Mismatch", "Snapshot does not match target Instance_ID.")
                self.db.update_instance_fields(target["instance_id"], json.loads(snap_row["payload_json"]))
                return target

        return _stall("Unknown_Callable", f"Unsupported call: {render_canonical(node)}")

    def _instantiate(self, struct_name: str, args: tuple[Any, ...], seq: int) -> Any:
        row = self.db.get_structure(struct_name)
        if row is None:
            return _stall("Unknown_Structure", f"Structure '{struct_name}' is not registered.")
        if row["abstract"]:
            return _stall("Abstract_Structure", f"Cannot instantiate abstract Structure '{struct_name}'.")

        schema = json.loads(row["fields_json"])
        fields = {k: v["default"] for k, v in schema.items() if "default" in v}

        for a in args:
            if not a.name:
                return _stall("Syntax_Error", f"{struct_name}.New(...) requires named arguments.")
            val = self._eval_expr(a.value, seq)
            if _is_stall(val):
                return val
            if a.name not in schema and not bool(row["extensible"]):
                return _stall("Unknown_Field", f"Undeclared field '{a.name}' on '{struct_name}'.")
            fields[a.name] = val

        for fname, spec in schema.items():
            if spec.get("required") and fname not in fields:
                return _stall("Missing_Field", f"Required field '{fname}' missing for '{struct_name}'.")

        inst_id = self.db.create_instance(
            struct_name, row["mode"], bool(row["extensible"]), bool(row["read_only"]), fields
        )
        return {"__uypo__": "InstanceRef", "instance_id": inst_id, "structure_name": struct_name}


# =============================================================================
# Interactive CLI & Debug Inspector
# =============================================================================

def _print_queue(db: WorkspaceDB) -> None:
    t = Table(title="FIFO Instruction Queue (newest top)")
    for col in ("Seq", "Status", "Surface", "Route", "Source"):
        t.add_column(col)
    for r in db.list_queue(20):
        t.add_row(str(r["seq"]), r["status"], r["surface"], r["route"], r["raw_source"].splitlines()[0][:60])
    console.print(t)


def _print_logs(db: WorkspaceDB) -> None:
    t = Table(title="Append-Only Execution Log")
    for col in ("Log#", "Tick", "Q#", "Route", "Event", "Detail"):
        t.add_column(col)
    for r in reversed(db.recent_logs(20)):
        t.add_row(str(r["log_seq"]), str(r["tick"]), str(r["queue_seq"] or "-"), r["route"], r["event_kind"], r["detail_json"][:75])
    console.print(t)


def _print_proposals(db: WorkspaceDB) -> None:
    rows = db.list_epistemic(kind="Semantic_Proposal", status="Pending")
    if not rows:
        console.print("[dim]No pending proposals.[/dim]")
        return
    for r in rows:
        p = json.loads(r["payload_json"])
        console.print(f"[cyan]{r['record_id']}[/cyan] (from q#{r['source_seq']}): {p['source_text']!r}")
        console.print(f"  -> [bold]{p['proposed_canonical']}[/bold]")


def run_repl(proc: UypoProcessor, manual_step: bool = False) -> None:
    console.print(
        f"[bold green]Uypocode FIFO Processor[/bold green] | db=[cyan]{proc.db.db_path}[/cyan] "
        f"| ollama=[cyan]{proc.provider.model if proc.provider else 'OFF (Strict)'}[/cyan]"
    )
    console.print("[dim]Type Uypocode/Precise English, or :load <file>, :step, :run, :queue, :logs, :state, :proposals, :accept <id>, :reject <id>, :dump [out.md], :quit[/dim]")

    buf: list[str] = []
    brace_depth = 0

    while True:
        prompt = "... " if buf else "uypo> "
        try:
            line = input(prompt)
        except (EOFError, KeyboardInterrupt):
            break

        stripped = line.strip()
        if not buf and stripped.startswith(":"):
            parts = stripped.split(maxsplit=1)
            cmd, arg = parts[0].lower(), (parts[1].strip() if len(parts) > 1 else "")

            if cmd in (":q", ":quit", ":exit"):
                break
            elif cmd == ":load":
                text = Path(arg).read_text(encoding="utf-8")
                seqs = proc.ingest(text)
                console.print(f"[green]Enqueued {len(seqs)} FIFO item(s): {seqs}[/green]")
                if not manual_step:
                    for out in proc.drain():
                        console.print(out)
            elif cmd == ":step":
                out = proc.step_once()
                console.print(out if out is not None else "[dim]Queue empty.[/dim]")
            elif cmd == ":run":
                for out in proc.drain():
                    console.print(out)
            elif cmd == ":queue":
                _print_queue(proc.db)
            elif cmd == ":logs":
                _print_logs(proc.db)
            elif cmd == ":state":
                console.print(proc.db.build_workspace_slice(max_chars=4000))
            elif cmd == ":proposals":
                _print_proposals(proc.db)
            elif cmd == ":accept":
                seq = proc.accept_proposal(arg)
                if seq is not None and not manual_step:
                    for out in proc.drain():
                        console.print(out)
            elif cmd == ":reject":
                proc.reject_proposal(arg)
            elif cmd == ":dump":
                md = proc.db.render_markdown_dump()
                out_path = Path(arg or "workspace_dump.md")
                out_path.write_text(md, encoding="utf-8")
                console.print(f"[green]Rendered debug snapshot to {out_path}[/green]")
            else:
                console.print(f"[yellow]Unknown command: {cmd}[/yellow]")
            continue

        buf.append(line)
        brace_depth += line.count("{") - line.count("}")
        if brace_depth > 0:
            continue

        block = "\n".join(buf)
        buf.clear()
        brace_depth = 0

        seqs = proc.ingest(block)
        if seqs and not manual_step:
            for out in proc.drain():
                console.print(out)


def main() -> None:
    ap = argparse.ArgumentParser(description="Running SQLite + FIFO Uypocode v6 Processor")
    ap.add_argument("--db", default="workspace.db", help="SQLite workspace database file")
    ap.add_argument("--ollama-model", default=None, help="Optional Ollama model for Guided LLM worker (e.g. qwen2.5-coder:7b)")
    ap.add_argument("--ollama-url", default="http://localhost:11434", help="Ollama base URL")
    ap.add_argument("--manual", action="store_true", help="Enqueue only; advance FIFO manually with :step or :run")
    args = ap.parse_args()

    proc = UypoProcessor(db_path=args.db, ollama_model=args.ollama_model, ollama_url=args.ollama_url)
    run_repl(proc, manual_step=args.manual)


if __name__ == "__main__":
    main()