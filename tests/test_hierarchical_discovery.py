"""Comprehensive unit, integration, and 100/1k/10k scale tests for hierarchical dictionary discovery."""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import tracemalloc
import unittest
from unittest.mock import patch

from uypocessor.__main__ import console
from uypocessor.dictionary_index import (
    CallableEmbeddingProvider,
    ContextBudgetManager,
    DictionaryIndex,
    DictionaryRecord,
    DiscoveryContext,
    ExportSignature,
    HashedNgramEmbeddingProvider,
    estimate_tokens,
)
from uypocessor.nl_router import build_budgeted_catalog_context, handle_open_input
from uypocessor.processor import Processor

DOMAINS = (
    ("hydrology", "water flow reservoir irrigation pressure watershed"),
    ("thermal", "heat furnace temperature insulation conduction radiator"),
    ("logistics", "route cargo warehouse dispatch freight manifest"),
    ("botany", "soil compost seedling photosynthesis canopy harvest"),
    ("acoustics", "resonance frequency waveform harmonic microphone echo"),
    ("finance", "ledger escrow invoice dividend balance audit"),
    ("optics", "lens refraction aperture photon spectrum prism"),
    ("robotics", "actuator servo kinematics trajectory torque lidar"),
    ("astronomy", "orbit ephemeris parallax nebula telescope transit"),
    ("metallurgy", "alloy temper forge crucible anneal hardness"),
)


def _make_synthetic_index(count: int, *, relations_per_dict: int = 10) -> tuple[DictionaryIndex, list[tuple[str, str, str]]]:
    """Generate a synthetic library of ``count`` dictionaries with ``count * relations_per_dict`` relations.

    Returns ``(index, ground_truth_probes)`` where each probe is
    ``(query, expected_dict_name, probe_kind)``.
    """
    idx = DictionaryIndex()
    probes: list[tuple[str, str, str]] = []
    probe_indices = {
        max(0, count // 10),
        max(0, count // 4),
        max(0, count // 2),
        max(0, (count * 3) // 4),
        max(0, count - 1),
    }

    for i in range(count):
        domain, domain_words = DOMAINS[i % len(DOMAINS)]
        name = f"{domain.capitalize()}_Module_{i:05d}"
        version = f"1.{i % 5}.0"
        struct_name = f"{domain.capitalize()}Unit{i:05d}"
        unique_fn = f"Compute_{domain}_metric_{i:05d}"
        rels = tuple(f"{struct_name}.Op_{r}_{i:05d}" for r in range(relations_per_dict))
        sigs = [
            ExportSignature(name=struct_name, kind="Structure", signature=f"Structure {struct_name} {{ Value: Number }}"),
            ExportSignature(
                name=unique_fn,
                kind="Function",
                signature=f"Function {unique_fn}(X: Number) -> Number : Pure",
                effects=("Pure",),
            ),
        ]
        # Keep first 3 relation signatures per dict in-memory + all relation names indexed
        for r in range(min(3, relations_per_dict)):
            sigs.append(
                ExportSignature(
                    name=f"Op_{r}_{i:05d}",
                    kind="Relation",
                    target_type=struct_name,
                    signature=f"Relation {struct_name}.Op_{r}_{i:05d}(Delta: Number) -> Number : Read",
                    effects=("Read",),
                )
            )
        deps = (f"{DOMAINS[(i - 1) % len(DOMAINS)][0].capitalize()}_Module_{i - 1:05d}@1.{(i - 1) % 5}.0",) if i > 0 and i % 7 == 0 else ()
        caps = ("Clock",) if i % 11 == 0 else ()
        rec = DictionaryRecord(
            name=name,
            version=version,
            description=f"{domain.capitalize()} specialist module #{i} covering {domain_words}.",
            domain=domain,
            category=domain,
            structures=(struct_name,),
            functions=(unique_fn,),
            relations=rels,
            exports=(struct_name, unique_fn),
            signatures=tuple(sigs),
            dependencies=deps,
            capabilities_required=caps,
            effects=("Pure", "Read"),
            keywords=(domain, f"mod{i:05d}", f"metric{i:05d}"),
            source_path="",
            sha256=f"{i:064x}",
        )
        idx.add_record(rec)

        if i in probe_indices:
            probes.append((f"use {name} to inspect status", name, "explicit"))
            probes.append((f"run {unique_fn} on current reading", name, "symbol"))
            probes.append((f"{domain} Op_0_{i:05d} analysis", name, "relation_lexical"))
            probes.append((f"{struct_name} {domain_words.split()[0]}", name, "workspace_type"))

    return idx, probes


class HierarchicalDiscoveryTests(unittest.TestCase):
    def test_machine_readable_index_levels_0_to_4_and_json_roundtrip(self):
        with Processor(db=":memory:", language="7.0", mode="Open") as p:
            idx = p.dictionary_index
            self.assertGreaterEqual(len(idx), 20)

            rec = idx.get("Systems")
            self.assertIsNotNone(rec)
            self.assertEqual(rec.name, "Systems")
            self.assertEqual(rec.version, "0.1.0")
            self.assertTrue(rec.description)
            self.assertIn("Stock", rec.structures)
            self.assertIn("Assess_Supply", rec.functions)
            self.assertIn("Stock.Project", rec.relations)
            self.assertTrue(rec.sha256)
            self.assertTrue(Path(rec.source_path).is_file())

            # Level 0: categories & capabilities
            l0 = idx.level0_overview()
            self.assertGreaterEqual(l0["total_indexed"], 20)
            cat_names = {c["category"] for c in l0["categories"]}
            self.assertTrue({"core", "cognitive", "modeling"} <= cat_names)

            # Level 1: summary
            l1 = idx.level1_summary(rec)
            self.assertEqual(l1["key"], "Systems@0.1.0")
            self.assertGreaterEqual(l1["export_count"], 1)

            # Level 2: relevant signatures
            l2 = idx.level2_signatures("Systems", query_tokens=["project", "stock"])
            self.assertIsNotNone(l2)
            self.assertTrue(any("Stock.Project" in s for s in l2["signatures"]))

            # Level 3: lazy AST definition bodies
            l3 = idx.level3_definitions("Systems", symbols=["Stock.Project"])
            self.assertTrue(l3["source_available"])
            self.assertTrue(any("Relation Stock.Project" in d for d in l3["definitions"]))

            # Level 4: lazy full source
            l4 = idx.level4_source("Systems")
            self.assertIn("Dictionary Systems", l4)

            # JSON persistence round-trip
            with TemporaryDirectory() as tmp:
                jpath = Path(tmp) / "index.json"
                idx.save_json(jpath)
                reloaded = DictionaryIndex.load_json(jpath)
                self.assertEqual(len(reloaded), len(idx))
                self.assertEqual(reloaded.get("Systems").sha256, rec.sha256)

    def test_multi_signal_relevance_ranking(self):
        with Processor(db=":memory:", language="7.0", mode="Open") as p:
            idx = p.dictionary_index

            # 1. Explicit dictionary mention always ranks #1
            hits = idx.rank(DiscoveryContext(query="Please check Recursion for convergence"), top_k=5)
            self.assertEqual(hits[0].record.name, "Recursion")
            self.assertIn("explicit", hits[0].breakdown)

            # 2. Lexical + symbol match ranks Computer_Basics #1 for Queue/Enqueue
            hits_q = idx.rank(DiscoveryContext(query="enqueue task into a fifo queue"), top_k=5)
            self.assertEqual(hits_q[0].record.name, "Computer_Basics")

            # 3. Workspace type affinity boosts Systems when Stock is active
            hits_t = idx.rank(DiscoveryContext(query="project flow change", workspace_types=("Stock",)), top_k=5)
            self.assertEqual(hits_t[0].record.name, "Systems")
            self.assertIn("workspace_types", hits_t[0].breakdown)

            # 4. Dependency affinity boosts modules depending on loaded module (Emotions -> Character_Suit)
            hits_dep = idx.rank(
                DiscoveryContext(query="persona voice identity", loaded_modules=("Emotions",), exclude_loaded=True),
                top_k=5,
            )
            self.assertEqual(hits_dep[0].record.name, "Character_Suit")
            self.assertIn("dependency", hits_dep[0].breakdown)

    def test_optional_embedding_provider_and_offline_fallback(self):
        idx = DictionaryIndex()
        idx.add_record(DictionaryRecord(
            name="Hydrology_Tools",
            version="1.0.0",
            description="Aquifer recharge and drainage modeling.",
            category="modeling",
            exports=("Aquifer",),
        ))
        idx.add_record(DictionaryRecord(
            name="Music_Theory",
            version="1.0.0",
            description="Chords, scales, and melodic intervals.",
            category="arts",
            exports=("Chord",),
        ))

        # 1. Custom embedding provider resolves a synonym query with ZERO lexical overlap ("melody" vs "songcraft")
        def fake_embed(texts):
            out = []
            for t in texts:
                low = t.lower()
                if any(w in low for w in ("chord", "music", "tune", "symphony")):
                    out.append([1.0, 0.0])
                else:
                    out.append([0.0, 1.0])
            return out

        idx.attach_embedding_provider(CallableEmbeddingProvider(fake_embed, name="mock_semantic"))
        idx.build_embeddings()
        hits = idx.rank(DiscoveryContext(query="compose a symphony tune"), top_k=2)
        self.assertEqual(hits[0].record.name, "Music_Theory")
        self.assertIn("semantic", hits[0].breakdown)

        # 2. Offline deterministic HashedNgramEmbeddingProvider works with zero network
        idx.attach_embedding_provider(HashedNgramEmbeddingProvider(dim=64))
        idx.build_embeddings()
        hits_off = idx.rank(DiscoveryContext(query="aquifer draining"), top_k=2)
        self.assertEqual(hits_off[0].record.name, "Hydrology_Tools")

        # 3. Failing embedding provider falls back cleanly to offline lexical ranking
        def broken_embed(texts):
            raise RuntimeError("embedding server down")

        idx.attach_embedding_provider(CallableEmbeddingProvider(broken_embed, name="broken"))
        hits_fb = idx.rank(DiscoveryContext(query="aquifer drainage"), top_k=2)
        self.assertEqual(hits_fb[0].record.name, "Hydrology_Tools")

    def test_context_budget_manager_no_truncation_and_4096_compliance(self):
        # Small real library (25 built-in dicts): ALL dicts appear cleanly, zero mid-line truncation
        with Processor(db=":memory:", language="7.0", mode="Open") as p:
            cslice = build_budgeted_catalog_context(p, "what does the workspace look like?", token_budget=900)
            self.assertTrue(cslice.level0_included)
            self.assertIn('Systems@"0.1.0"', cslice.rendered)
            self.assertIn('Computer_Basics@"1.0.0"', cslice.rendered)
            # Every dictionary line must be complete (no severed brackets)
            for line in cslice.rendered.splitlines():
                if line.strip().startswith("- "):
                    self.assertEqual(line.count("["), line.count("]"), line)

        # Large synthetic library (1,000 dicts) inside strict 600-token dictionary slice of a 4,096-token window
        idx_1k, _ = _make_synthetic_index(1000, relations_per_dict=10)
        mgr = ContextBudgetManager(idx_1k)
        cslice_1k = mgr.pack(
            DiscoveryContext(query="Compute_hydrology_metric_00500 reservoir pressure"),
            token_budget=600,
        )
        self.assertTrue(cslice_1k.level0_included)
        self.assertLessEqual(cslice_1k.estimated_tokens, 640)
        self.assertIn("Hydrology_Module_00500", cslice_1k.rendered)
        self.assertGreater(cslice_1k.omitted_count, 900)
        self.assertIn("more dictionaries indexed", cslice_1k.rendered)
        self.assertEqual(len(cslice_1k.categories_covered), len(DOMAINS))

    def test_dynamic_loading_provenance_and_permission_separation(self):
        with TemporaryDirectory() as tmp:
            Path(tmp, "safe_math.uypo").write_text(
                """Dictionary Safe_Math {
    "Pure in-memory numerical helpers."
    Version = "1.0.0"
    Language = "6.1"
    Mode = Strict
    Depends = []
    Requires = []
    Exports = [Double_Value]

    Function Double_Value(X: Number) -> Number : Pure {
        X * 2
    }
}
""",
                encoding="utf-8",
            )
            Path(tmp, "net_fetcher.uypo").write_text(
                """Dictionary Net_Fetcher {
    "Network-backed external feed reader."
    Version = "1.0.0"
    Language = "6.1"
    Mode = Strict
    Depends = []
    Requires = ["Network"]
    Exports = [Fetch_Feed]

    Function Fetch_Feed(Url: Text) -> Text : Read {
        Url
    }
}
""",
                encoding="utf-8",
            )

            with Processor(db=":memory:", dictionary_paths=[tmp], language="7.0", mode="Open") as p:
                # 1. Discovery finds Net_Fetcher WITHOUT granting Network or importing it
                disc_net = p.discover_for_operation("Fetch_Feed", auto_load=True)
                self.assertEqual(disc_net["candidates"][0]["name"], "Net_Fetcher")
                self.assertFalse(disc_net["loaded"])
                self.assertEqual(disc_net["load_result"].stall["reason"], "Permission_Required")
                self.assertNotIn("Net_Fetcher", p.workspace.modules)
                self.assertNotIn("Network", p.workspace.host.granted_capabilities)

                # 2. Safe in-memory dictionary loads dynamically when permitted
                disc_safe = p.discover_for_operation("Double_Value", auto_load=True)
                self.assertTrue(disc_safe["loaded"])
                self.assertIn("Safe_Math", p.workspace.modules)
                self.assertEqual(p.execute("Safe_Math.Double_Value(21)").value, 42)

                # 3. :why-loaded provenance reports dynamic load reason accurately
                why = p.why_loaded("Safe_Math")
                self.assertTrue(why["loaded"])
                self.assertEqual(why["version"], "1.0.0")
                self.assertTrue(any("dynamic_operation:Double_Value" in ev["reason"] for ev in why["reasons"]))

    def test_missing_relation_resolver_discovers_unloaded_dictionary_first(self):
        with TemporaryDirectory() as tmp:
            Path(tmp, "tank_analytics.uypo").write_text(
                """Dictionary Tank_Analytics {
    "Diagnostic analytics for storage tanks."
    Version = "1.0.0"
    Language = "6.1"
    Mode = Strict
    Depends = []
    Requires = []
    Exports = [Estimate_Days_Left]

    Function Estimate_Days_Left(Level: Number, Daily_Use: Number) -> Number : Pure {
        Level / Daily_Use
    }
}
""",
                encoding="utf-8",
            )
            with Processor(db=":memory:", dictionary_paths=[tmp], language="7.0", mode="Open") as p:
                self.assertTrue(p.execute("Structure Tank { Level: Number }\nT := Tank.New(Level = 50)").ok)
                # Call missing relation before Tank_Analytics is loaded
                miss = p.execute("T.Estimate_Days_Left(5)")
                self.assertFalse(miss.ok)
                self.assertIsNotNone(miss.discovery)
                self.assertTrue(miss.discovery.dictionary_candidates)
                cand = miss.discovery.dictionary_candidates[0]
                self.assertEqual(cand.name, "Tank_Analytics")
                self.assertEqual(cand.symbol, "Estimate_Days_Left")
                self.assertIn('Import Tank_Analytics@"1.0.0"', cand.import_statement)
                # Strict invariant: discovery NEVER imported Tank_Analytics or mutated workspace
                self.assertNotIn("Tank_Analytics", p.workspace.modules)

    def test_cli_inspection_commands(self):
        with Processor(db=":memory:", language="7.0", mode="Open") as p:
            self.assertTrue(p.execute('Import Systems@"0.1.0" as S\nBin := S.Default_Stock("Bin", "parts", 5)').ok)
            commands = [
                ":catalog",
                ":catalog modeling",
                ":search queue fifo",
                ":describe Systems",
                ":describe Systems Stock.Project",
                ":why-loaded Systems",
                ":why-loaded Computer_Basics",
                ":dependencies Character_Suit",
                ":context stock flow",
                ":quit",
            ]
            out = io.StringIO()
            with patch("builtins.input", side_effect=commands), redirect_stdout(out):
                rc = console(p, model=None)
            self.assertEqual(rc, 0)
            text = out.getvalue()
            self.assertIn("Dictionary Catalog", text)
            self.assertIn("Category 'modeling'", text)
            self.assertIn("Computer_Basics@1.0.0", text)
            self.assertIn("Systems@0.1.0", text)
            self.assertIn("Relation Stock.Project", text)
            self.assertIn("Systems@0.1.0: loaded", text)
            self.assertIn("Computer_Basics: not loaded", text)
            self.assertIn("Emotions@1.0.0 -> Character_Suit@1.0.0", text)
            self.assertIn("Workspace Context", text)

    def test_scale_benchmarks_100_1000_10000_dictionaries(self):
        """Benchmark synthetic libraries of 100, 1,000, and 10,000 dictionaries (up to 100k+ relations)."""
        results = []
        for size in (100, 1_000, 10_000):
            tracemalloc.start()
            t0 = time.perf_counter()
            idx, probes = _make_synthetic_index(size, relations_per_dict=10)
            build_ms = (time.perf_counter() - t0) * 1000.0
            cur_mem, peak_mem = tracemalloc.get_traced_memory()
            tracemalloc.stop()

            mgr = ContextBudgetManager(idx)
            top1_hits = 0
            top5_hits = 0
            query_times_ms = []
            max_prompt_tokens = 0
            budget = 700  # Fits comfortably inside a 4,096-token LLM context window

            for query, expected_name, kind in probes:
                ws_types = (query.split()[0],) if kind == "workspace_type" else ()
                ctx = DiscoveryContext(query=query, workspace_types=ws_types)
                qt0 = time.perf_counter()
                ranked = idx.rank(ctx, top_k=5)
                cslice = mgr.pack(ctx, token_budget=budget)
                query_times_ms.append((time.perf_counter() - qt0) * 1000.0)

                names = [m.record.name for m in ranked]
                if names and names[0] == expected_name:
                    top1_hits += 1
                if expected_name in names:
                    top5_hits += 1
                max_prompt_tokens = max(max_prompt_tokens, cslice.estimated_tokens)

                # Invariants at every scale
                self.assertTrue(cslice.level0_included)
                self.assertLessEqual(cslice.estimated_tokens, budget + 45)
                self.assertIn(expected_name, cslice.rendered)

            acc_top1 = top1_hits / len(probes)
            acc_top5 = top5_hits / len(probes)
            avg_q_ms = sum(query_times_ms) / len(query_times_ms)
            metrics = {
                "dictionaries": size,
                "relations": size * 10,
                "build_ms": round(build_ms, 1),
                "avg_query_and_pack_ms": round(avg_q_ms, 2),
                "top1_accuracy": round(acc_top1, 3),
                "top5_accuracy": round(acc_top5, 3),
                "max_context_tokens": max_prompt_tokens,
                "token_budget": budget,
                "net_mem_mb": round(cur_mem / (1024 * 1024), 2),
                "peak_mem_mb": round(peak_mem / (1024 * 1024), 2),
            }
            results.append(metrics)

            # Accuracy & latency assertions
            self.assertGreaterEqual(acc_top1, 0.95, metrics)
            self.assertEqual(acc_top5, 1.0, metrics)
            self.assertLess(avg_q_ms, 100.0, metrics)

        # Print clean summary for test logs
        print("\n=== Hierarchical Dictionary Scale Benchmarks ===")
        for m in results:
            print(
                f"  {m['dictionaries']:>6} dicts ({m['relations']:>7} rels) | "
                f"build={m['build_ms']:>7.1f}ms | query+pack={m['avg_query_and_pack_ms']:>5.2f}ms | "
                f"top1={m['top1_accuracy']*100:.0f}% top5={m['top5_accuracy']*100:.0f}% | "
                f"ctx<={m['max_context_tokens']}/{m['token_budget']} tok | "
                f"mem={m['net_mem_mb']:.1f}MB (peak {m['peak_mem_mb']:.1f}MB)"
            )


if __name__ == "__main__":
    unittest.main()
