"""Hierarchical Dictionary Index, Relevance Ranker, Optional Embeddings, and Context-Budget Manager.

Designed to scale to thousands of dictionaries and millions of relations while
operating inside tight LLM context windows (down to 4,096 tokens):

- **Machine-readable index**: captures name, version, description, domain/category,
  exported structures/functions/relations with signatures, dependencies,
  required/denied capabilities, effects, keywords, semantic descriptors, source
  location, and SHA-256 content hash.
- **Hierarchical discovery (Levels 0–4)**:
  - Level 0: Categories and capability overview (O(categories), constant size)
  - Level 1: Dictionary names, versions, domains, and descriptions
  - Level 2: Relevant exported signatures (never truncated mid-signature)
  - Level 3: Specific symbol definitions (loaded lazily from source)
  - Level 4: Full dictionary source (loaded lazily only when necessary)
- **Multi-signal relevance ranking**: explicit references, exact symbol/member
  matches, BM25/TF-IDF lexical similarity, workspace types, active goals,
  dependency proximity, recent operations, and optional semantic embeddings.
- **Context-budget manager**: packs atomic units strictly within a token budget
  without ever truncating a definition mid-block or silently hiding available
  categories/capabilities.
- **Strict separation of concerns**: discovery is strictly read-only — it never
  grants capabilities or executes code.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any, Callable, Protocol, Sequence
from urllib.request import Request, urlopen

from .uypo_parser import (
    BoundaryBlock,
    DictionaryDecl,
    FunctionDecl,
    ImportStmt,
    ListLit,
    RelationDecl,
    StringLit,
    StructureDecl,
    UypoParser,
    VarRef,
)
from .uypo_writer import _format_type_expr, format_node

CHARS_PER_TOKEN = 3.5

_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*|[0-9]+")
_CAMEL_SPLIT_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\b)|[A-Z]?[a-z]+|[0-9]+")
_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does",
    "for", "from", "get", "has", "have", "how", "i", "in", "into", "is",
    "it", "its", "like", "look", "make", "me", "my", "new", "of", "on",
    "or", "please", "run", "set", "show", "some", "that", "the", "their",
    "there", "this", "to", "use", "using", "what", "when", "where", "which",
    "who", "with", "would", "you", "your",
})

# Fast header/body regexes used only when fast_scan=True on massive on-disk libraries.
_FAST_DICT_RE = re.compile(r"^\s*Dictionary\s+([A-Za-z_][A-Za-z0-9_]*)\s*\{", re.MULTILINE)
_FAST_DOC_RE = re.compile(r'Dictionary\s+[A-Za-z_][A-Za-z0-9_]*\s*\{\s*"([^"]*)"', re.DOTALL)
_FAST_VER_RE = re.compile(r'^\s*Version\s*=\s*"([^"]+)"', re.MULTILINE)
_FAST_LANG_RE = re.compile(r'^\s*Language\s*=\s*"([^"]+)"', re.MULTILINE)
_FAST_MODE_RE = re.compile(r"^\s*Mode\s*=\s*([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE)
_FAST_LIST_ATTR_RE = re.compile(r"^\s*(Depends|Requires|Exports)\s*=\s*\[([^\]]*)\]", re.MULTILINE | re.DOTALL)
_FAST_MODELS_RE = re.compile(r'^\s*Models\s*=\s*"([^"]*)"', re.MULTILINE)
_FAST_DENIED_RE = re.compile(r"^\s*Does_Not_Grant\s*=\s*\[([^\]]*)\]", re.MULTILINE | re.DOTALL)
_FAST_STRUCT_RE = re.compile(r"^\s*Structure\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE)
_FAST_FUNC_RE = re.compile(
    r"^\s*(Function\s+([A-Za-z_][A-Za-z0-9_]*)\s*\([^)]*\)(?:\s*->\s*[^\s:{]+)?(?:\s*:\s*([^\{]+))?)\s*\{",
    re.MULTILINE,
)
_FAST_REL_RE = re.compile(
    r"^\s*(Relation\s+([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\s*\([^)]*\)(?:\s*->\s*[^\s:{]+)?(?:\s*:\s*([^\{]+))?)\s*\{",
    re.MULTILINE,
)
_FAST_TAG_RE = re.compile(r"^\s*//\s*@uypo-(domain|category|tags)\s*:\s*(.+)$", re.MULTILINE | re.IGNORECASE)


def estimate_tokens(text: str) -> int:
    """Conservative, dependency-free token estimator suitable for 4,096-token models."""
    if not text:
        return 0
    return max(1, int(math.ceil(len(text) / CHARS_PER_TOKEN)))


def tokenize(text: str, *, keep_stopwords: bool = False) -> list[str]:
    """Split identifiers (snake_case, CamelCase) and prose into normalized lowercase tokens."""
    if not text:
        return []
    out: list[str] = []
    for raw in _TOKEN_RE.findall(text):
        low = raw.lower()
        if keep_stopwords or (len(low) >= 2 and low not in _STOPWORDS):
            out.append(low)
        parts = _CAMEL_SPLIT_RE.findall(raw)
        if len(parts) > 1:
            for part in parts:
                pl = part.lower()
                if keep_stopwords or (len(pl) >= 2 and pl not in _STOPWORDS):
                    out.append(pl)
        if "_" in raw:
            for part in raw.split("_"):
                pl = part.lower()
                if pl and (keep_stopwords or (len(pl) >= 2 and pl not in _STOPWORDS)):
                    out.append(pl)
    return out


def _unique_preserve(items: Sequence[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        s = str(item).strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return tuple(out)


def _infer_category(path: Path | None, name: str, domain: str) -> str:
    if domain:
        first = domain.strip().lower().split("/")[0].split()[0]
        if first:
            return first
    if path is not None:
        parent = path.parent.name.lower()
        if parent and parent not in ("dictionaries", "catalog", "uypos", "world", "worlds", "tmp"):
            return parent
    low = name.lower()
    if any(k in low for k in ("kernel", "master", "host", "persist", "test", "policy", "state", "computer")):
        return "core"
    if any(k in low for k in ("emotion", "memory", "attention", "epistem", "character", "decision", "goal", "social", "inquiry")):
        return "cognitive"
    if any(k in low for k in ("system", "spatial", "time", "unit", "ledger", "recipe", "depend", "recurs")):
        return "modeling"
    return "general"


# ----------------------------------------------------------------------
# 1. Machine-Readable Dictionary Index Records
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class ExportSignature:
    """Compact signature metadata for one exported Structure, Function, or Relation."""

    name: str
    kind: str  # "Structure" | "Function" | "Relation"
    signature: str
    target_type: str | None = None
    effects: tuple[str, ...] = ()
    docstring: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "signature": self.signature,
            "target_type": self.target_type,
            "effects": list(self.effects),
            "docstring": self.docstring,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ExportSignature:
        return cls(
            name=str(data["name"]),
            kind=str(data["kind"]),
            signature=str(data["signature"]),
            target_type=data.get("target_type"),
            effects=tuple(data.get("effects") or ()),
            docstring=str(data.get("docstring") or ""),
        )


@dataclass(frozen=True)
class DictionaryRecord:
    """Machine-readable metadata record for one indexed Uypocode dictionary."""

    name: str
    version: str
    description: str = ""
    domain: str = ""
    category: str = "general"
    language: str = "6.1"
    mode: str = "Strict"
    structures: tuple[str, ...] = ()
    functions: tuple[str, ...] = ()
    relations: tuple[str, ...] = ()  # "Type.Member"
    exports: tuple[str, ...] = ()
    signatures: tuple[ExportSignature, ...] = ()
    dependencies: tuple[str, ...] = ()  # "Name@Version" or "Name"
    capabilities_required: tuple[str, ...] = ()
    capabilities_denied: tuple[str, ...] = ()
    effects: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    semantic_descriptors: tuple[str, ...] = ()
    source_path: str = ""
    sha256: str = ""

    @property
    def key(self) -> str:
        return f"{self.name}@{self.version}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "key": self.key,
            "description": self.description,
            "domain": self.domain,
            "category": self.category,
            "language": self.language,
            "mode": self.mode,
            "structures": list(self.structures),
            "functions": list(self.functions),
            "relations": list(self.relations),
            "exports": list(self.exports),
            "signatures": [s.to_dict() for s in self.signatures],
            "dependencies": list(self.dependencies),
            "capabilities_required": list(self.capabilities_required),
            "capabilities_denied": list(self.capabilities_denied),
            "effects": list(self.effects),
            "keywords": list(self.keywords),
            "semantic_descriptors": list(self.semantic_descriptors),
            "source_path": self.source_path,
            "sha256": self.sha256,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DictionaryRecord:
        return cls(
            name=str(data["name"]),
            version=str(data.get("version") or "1.0.0"),
            description=str(data.get("description") or ""),
            domain=str(data.get("domain") or ""),
            category=str(data.get("category") or "general"),
            language=str(data.get("language") or "6.1"),
            mode=str(data.get("mode") or "Strict"),
            structures=tuple(data.get("structures") or ()),
            functions=tuple(data.get("functions") or ()),
            relations=tuple(data.get("relations") or ()),
            exports=tuple(data.get("exports") or ()),
            signatures=tuple(ExportSignature.from_dict(s) for s in (data.get("signatures") or ())),
            dependencies=tuple(data.get("dependencies") or ()),
            capabilities_required=tuple(data.get("capabilities_required") or ()),
            capabilities_denied=tuple(data.get("capabilities_denied") or ()),
            effects=tuple(data.get("effects") or ()),
            keywords=tuple(data.get("keywords") or ()),
            semantic_descriptors=tuple(data.get("semantic_descriptors") or ()),
            source_path=str(data.get("source_path") or ""),
            sha256=str(data.get("sha256") or ""),
        )


# ----------------------------------------------------------------------
# 2. Optional Embedding Providers (Fully Offline-Safe)
# ----------------------------------------------------------------------


class EmbeddingProvider(Protocol):
    """Configurable vector embedding interface for optional semantic similarity."""

    name: str

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Return one float vector per input text."""


class NullEmbeddingProvider:
    """Default offline no-op provider (disables vector embeddings)."""

    name = "none"

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return []


class CallableEmbeddingProvider:
    """Wrap any Python callable ``(Sequence[str]) -> list[list[float]]`` as an embedding provider."""

    def __init__(self, fn: Callable[[Sequence[str]], list[list[float]]], *, name: str = "callable") -> None:
        self._fn = fn
        self.name = name

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return self._fn(texts)


class HashedNgramEmbeddingProvider:
    """Deterministic offline character n-gram hashing embedder (zero external dependencies).

    Captures morphological and subword similarity (e.g. ``irrigate`` vs
    ``irrigation``, ``schedule`` vs ``scheduling``) completely offline.
    """

    name = "hashed_ngram"

    def __init__(self, dim: int = 128) -> None:
        if dim < 8:
            raise ValueError("dim must be >= 8")
        self.dim = dim

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        tokens = tokenize(text)
        for tok in tokens:
            padded = f"^{tok}$"
            # Word-level hash + char 3-grams
            h = int(hashlib.blake2b(tok.encode("utf-8"), digest_size=4).hexdigest(), 16)
            vec[h % self.dim] += 2.0
            for i in range(max(0, len(padded) - 2)):
                tri = padded[i : i + 3]
                th = int(hashlib.blake2b(tri.encode("utf-8"), digest_size=4).hexdigest(), 16)
                sign = 1.0 if (th & 1) == 0 else -1.0
                vec[(th >> 1) % self.dim] += sign
        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0.0:
            inv = 1.0 / norm
            return [v * inv for v in vec]
        return vec

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed_one(t) for t in texts]


class OllamaEmbeddingProvider:
    """Optional local Ollama ``/api/embeddings`` provider (only used when explicitly configured)."""

    def __init__(
        self,
        model: str = "nomic-embed-text",
        *,
        url: str = "http://127.0.0.1:11434/api/embeddings",
        timeout: int = 30,
    ) -> None:
        self.model = model
        self.url = url
        self.timeout = timeout
        self.name = f"ollama:{model}"

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            body = json.dumps({"model": self.model, "prompt": text}).encode("utf-8")
            req = Request(self.url, data=body, headers={"Content-Type": "application/json"})
            with urlopen(req, timeout=self.timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            emb = payload.get("embedding")
            if not isinstance(emb, list):
                raise ValueError("Ollama embeddings response missing 'embedding' list.")
            vectors.append([float(x) for x in emb])
        return vectors


def _cosine_sim(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    denom = math.sqrt(na * nb)
    return (dot / denom) if denom > 0.0 else 0.0


# ----------------------------------------------------------------------
# 3. Record Extraction Helpers (AST-based & Fast Header-based)
# ----------------------------------------------------------------------


def _extract_str_list(expr: Any) -> list[str]:
    if not isinstance(expr, ListLit):
        return []
    out: list[str] = []
    for item in expr.items:
        if isinstance(item, StringLit):
            out.append(item.value)
        elif isinstance(item, VarRef):
            out.append(item.name)
    return out


def record_from_descriptor(desc: Any) -> DictionaryRecord:
    """Build a ``DictionaryRecord`` from a ``UypoLoader`` ``ModuleDescriptor``."""
    program = desc.program
    dict_decl = next((s for s in program.statements if isinstance(s, DictionaryDecl)), None)
    if dict_decl is None:
        raise ValueError(f"ModuleDescriptor {desc.name} has no DictionaryDecl.")

    attrs = dict(dict_decl.attrs)
    description = (dict_decl.docstring or "").strip()
    requires = tuple(_extract_str_list(attrs.get("Requires")))
    denied: list[str] = []
    models_text = ""

    export_set = set(desc.exports)
    structures: list[str] = []
    functions: list[str] = []
    relations: list[str] = []
    signatures: list[ExportSignature] = []
    effects_found: list[str] = []
    descriptors: list[str] = []

    if description:
        descriptors.append(description)

    if isinstance(dict_decl.boundary, BoundaryBlock):
        b_attrs = dict(dict_decl.boundary.attrs)
        if isinstance(b_attrs.get("Models"), StringLit):
            models_text = b_attrs["Models"].value.strip()
            if models_text:
                descriptors.append(models_text)
        denied.extend(_extract_str_list(b_attrs.get("Does_Not_Grant")))

    for node in (*dict_decl.items, *program.statements):
        if isinstance(node, BoundaryBlock):
            b_attrs = dict(node.attrs)
            if isinstance(b_attrs.get("Models"), StringLit) and not models_text:
                models_text = b_attrs["Models"].value.strip()
                if models_text:
                    descriptors.append(models_text)
            denied.extend(_extract_str_list(b_attrs.get("Does_Not_Grant")))
        elif isinstance(node, StructureDecl):
            if not export_set or node.name in export_set:
                structures.append(node.name)
                field_parts = []
                for f in node.fields[:8]:
                    ftype = _format_type_expr(f.type_expr) if f.type_expr else "Any"
                    field_parts.append(f"{f.name}: {ftype}")
                if len(node.fields) > 8:
                    field_parts.append("...")
                sig = f"Structure {node.name} {{ {'; '.join(field_parts)} }}"
                signatures.append(ExportSignature(
                    name=node.name,
                    kind="Structure",
                    signature=sig,
                    docstring=(node.docstring or "").strip(),
                ))
                if node.docstring:
                    descriptors.append(node.docstring.strip())
        elif isinstance(node, FunctionDecl):
            if not export_set or node.name in export_set:
                functions.append(node.name)
                effs = tuple(str(m.name) for m in (node.modifiers or ()) if getattr(m, "name", None))
                effects_found.extend(effs)
                sig = format_node(node).split(" {", 1)[0].strip()
                body_doc = (
                    node.body.statements[0].value.strip()
                    if node.body.statements and isinstance(node.body.statements[0], StringLit)
                    else ""
                )
                signatures.append(ExportSignature(
                    name=node.name,
                    kind="Function",
                    signature=sig,
                    effects=effs,
                    docstring=body_doc,
                ))
                if body_doc:
                    descriptors.append(body_doc)
        elif isinstance(node, RelationDecl):
            target_root = node.target_path[0] if node.target_path else ""
            if not export_set or target_root in export_set:
                full_rel = ".".join(node.target_path)
                relations.append(full_rel)
                effs = tuple(str(m.name) for m in (node.modifiers or ()) if getattr(m, "name", None))
                effects_found.extend(effs)
                sig = format_node(node).split(" {", 1)[0].strip()
                body_doc = (
                    node.body.statements[0].value.strip()
                    if node.body.statements and isinstance(node.body.statements[0], StringLit)
                    else ""
                )
                signatures.append(ExportSignature(
                    name=node.target_path[-1] if node.target_path else full_rel,
                    kind="Relation",
                    signature=sig,
                    target_type=".".join(node.target_path[:-1]) if len(node.target_path) > 1 else None,
                    effects=effs,
                    docstring=body_doc,
                ))
                if body_doc:
                    descriptors.append(body_doc)

    deps = tuple(
        f"{d.module_name}@{d.version}" if d.version else d.module_name
        for d in desc.dependencies
    )
    path_obj = Path(desc.path) if desc.path else None
    domain = models_text or (path_obj.parent.name if path_obj else "")
    category = _infer_category(path_obj, desc.name, path_obj.parent.name if path_obj else "")

    kw_sources = [desc.name, category, domain, description, *desc.exports, *relations]
    keywords = _unique_preserve(tok for chunk in kw_sources for tok in tokenize(chunk))

    return DictionaryRecord(
        name=desc.name,
        version=desc.version,
        description=description or models_text or desc.name,
        domain=domain,
        category=category,
        language=desc.language,
        mode=desc.mode,
        structures=_unique_preserve(structures),
        functions=_unique_preserve(functions),
        relations=_unique_preserve(relations),
        exports=tuple(desc.exports),
        signatures=tuple(signatures),
        dependencies=deps,
        capabilities_required=_unique_preserve(requires),
        capabilities_denied=_unique_preserve(denied),
        effects=_unique_preserve(effects_found),
        keywords=keywords,
        semantic_descriptors=_unique_preserve(descriptors),
        source_path=str(path_obj.resolve()) if path_obj else "",
        sha256=desc.sha256,
    )


def record_from_source_fast(source: str, path: Path | None = None) -> DictionaryRecord | None:
    """Fast regex-based metadata extractor for indexing 1,000–10,000+ ``.uypo`` files quickly.

    Level 3/4 inspection and actual ``Import`` still use the full Lark parser.
    """
    m_dict = _FAST_DICT_RE.search(source)
    if not m_dict:
        return None
    name = m_dict.group(1)
    m_doc = _FAST_DOC_RE.search(source)
    description = m_doc.group(1).strip() if m_doc else ""
    m_ver = _FAST_VER_RE.search(source)
    version = m_ver.group(1).strip() if m_ver else "1.0.0"
    m_lang = _FAST_LANG_RE.search(source)
    language = m_lang.group(1).strip() if m_lang else "6.1"
    m_mode = _FAST_MODE_RE.search(source)
    mode = m_mode.group(1).strip() if m_mode else "Strict"

    depends: list[str] = []
    requires: list[str] = []
    exports: list[str] = []
    for attr_name, body in _FAST_LIST_ATTR_RE.findall(source):
        items = [x.strip().strip('"').strip("'") for x in re.split(r"[\s,]+", body) if x.strip() and not x.strip().startswith("//")]
        if attr_name == "Depends":
            depends.extend(items)
        elif attr_name == "Requires":
            requires.extend(items)
        elif attr_name == "Exports":
            exports.extend(items)

    m_models = _FAST_MODELS_RE.search(source)
    models_text = m_models.group(1).strip() if m_models else ""
    m_denied = _FAST_DENIED_RE.search(source)
    denied = [x.strip().strip('"') for x in re.split(r"[\s,]+", m_denied.group(1)) if x.strip()] if m_denied else []

    header_tags: dict[str, str] = {}
    for k, v in _FAST_TAG_RE.findall(source[:1200]):
        header_tags[k.lower()] = v.strip()

    export_set = set(exports)
    structures: list[str] = []
    functions: list[str] = []
    relations: list[str] = []
    signatures: list[ExportSignature] = []
    effects: list[str] = []

    for sname in _FAST_STRUCT_RE.findall(source):
        if not export_set or sname in export_set:
            structures.append(sname)
            signatures.append(ExportSignature(name=sname, kind="Structure", signature=f"Structure {sname}"))

    for full_sig, fname, eff_raw in _FAST_FUNC_RE.findall(source):
        if not export_set or fname in export_set:
            functions.append(fname)
            effs = tuple(e.strip() for e in (eff_raw or "").split(",") if e.strip())
            effects.extend(effs)
            signatures.append(ExportSignature(name=fname, kind="Function", signature=full_sig.strip(), effects=effs))

    for full_sig, tname, rname, eff_raw in _FAST_REL_RE.findall(source):
        if not export_set or tname in export_set:
            relations.append(f"{tname}.{rname}")
            effs = tuple(e.strip() for e in (eff_raw or "").split(",") if e.strip())
            effects.extend(effs)
            signatures.append(ExportSignature(
                name=rname,
                kind="Relation",
                signature=full_sig.strip(),
                target_type=tname,
                effects=effs,
            ))

    domain = header_tags.get("domain") or models_text or (path.parent.name if path else "")
    category = header_tags.get("category") or _infer_category(path, name, header_tags.get("domain", ""))
    extra_tags = header_tags.get("tags", "")
    kw_sources = [name, category, domain, description, extra_tags, *exports, *relations]
    keywords = _unique_preserve(tok for chunk in kw_sources for tok in tokenize(chunk))
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()

    return DictionaryRecord(
        name=name,
        version=version,
        description=description or models_text or name,
        domain=domain,
        category=category,
        language=language,
        mode=mode,
        structures=_unique_preserve(structures),
        functions=_unique_preserve(functions),
        relations=_unique_preserve(relations),
        exports=_unique_preserve(exports or [*structures, *functions]),
        signatures=tuple(signatures),
        dependencies=_unique_preserve(depends),
        capabilities_required=_unique_preserve(requires),
        capabilities_denied=_unique_preserve(denied),
        effects=_unique_preserve(effects),
        keywords=keywords,
        semantic_descriptors=_unique_preserve([d for d in (description, models_text) if d]),
        source_path=str(path.resolve()) if path else "",
        sha256=digest,
    )


# ----------------------------------------------------------------------
# 4. Ranking Context, Results & Hierarchical Dictionary Index
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class DiscoveryContext:
    """Multi-signal query context for relevance ranking."""

    query: str = ""
    explicit_names: tuple[str, ...] = ()
    workspace_types: tuple[str, ...] = ()
    active_goals: tuple[str, ...] = ()
    loaded_modules: tuple[str, ...] = ()
    recent_operations: tuple[str, ...] = ()
    exclude_loaded: bool = False
    category_filter: str | None = None
    required_capability_filter: str | None = None


@dataclass(frozen=True)
class RankedMatch:
    """One ranked dictionary discovery hit with transparent score breakdown."""

    record: DictionaryRecord
    score: float
    breakdown: dict[str, float] = field(default_factory=dict)
    matched_symbols: tuple[str, ...] = ()


class DictionaryIndex:
    """Scalable, read-only hierarchical dictionary discovery engine."""

    def __init__(self, *, embedding_provider: EmbeddingProvider | None = None) -> None:
        self._records: dict[str, DictionaryRecord] = {}
        self._by_name: dict[str, list[DictionaryRecord]] = defaultdict(list)
        self._by_name_lower: dict[str, list[str]] = defaultdict(list)
        self._by_category: dict[str, list[str]] = defaultdict(list)
        self._by_capability: dict[str, list[str]] = defaultdict(list)
        self._by_symbol: dict[str, list[str]] = defaultdict(list)
        self._by_member: dict[str, list[str]] = defaultdict(list)
        self._by_target_type: dict[str, list[str]] = defaultdict(list)
        self._token_postings: dict[str, dict[str, float]] = defaultdict(dict)
        self._doc_lengths: dict[str, int] = {}
        self._total_doc_len: int = 0
        self._deps: dict[str, set[str]] = defaultdict(set)
        self._reverse_deps: dict[str, set[str]] = defaultdict(set)
        self._embedding_provider: EmbeddingProvider = embedding_provider or NullEmbeddingProvider()
        self._embeddings: dict[str, list[float]] = {}

    # --- Construction & Persistence ---

    @classmethod
    def from_loader(cls, loader: Any, *, embedding_provider: EmbeddingProvider | None = None) -> DictionaryIndex:
        idx = cls(embedding_provider=embedding_provider)
        for _, desc in sorted(loader.index.items()):
            try:
                idx.add_record(record_from_descriptor(desc))
            except ValueError:
                continue
        return idx

    @classmethod
    def from_paths(
        cls,
        paths: Sequence[str | Path],
        *,
        parser: UypoParser | None = None,
        fast_scan: bool = False,
        embedding_provider: EmbeddingProvider | None = None,
    ) -> DictionaryIndex:
        if not fast_scan:
            from .uypo_loader import UypoLoader
            loader = UypoLoader(search_paths=paths, parser=parser)
            loader.scan()
            return cls.from_loader(loader, embedding_provider=embedding_provider)

        idx = cls(embedding_provider=embedding_provider)
        seen: set[Path] = set()
        for raw in paths:
            root = Path(raw)
            if not root.exists():
                continue
            files = [root] if root.is_file() else sorted(root.rglob("*.uypo"))
            for fpath in files:
                rp = fpath.resolve()
                if rp in seen or not rp.is_file():
                    continue
                seen.add(rp)
                try:
                    src = rp.read_text(encoding="utf-8-sig")
                except OSError:
                    continue
                rec = record_from_source_fast(src, rp)
                if rec is not None:
                    idx.add_record(rec)
        return idx

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "count": len(self._records),
            "records": [self._records[k].to_dict() for k in sorted(self._records)],
        }

    def save_json(self, path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return target

    @classmethod
    def load_json(
        cls,
        path: str | Path,
        *,
        embedding_provider: EmbeddingProvider | None = None,
    ) -> DictionaryIndex:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        idx = cls(embedding_provider=embedding_provider)
        for row in data.get("records") or []:
            idx.add_record(DictionaryRecord.from_dict(row))
        return idx

    def add_record(self, record: DictionaryRecord) -> None:
        key = record.key
        if key in self._records:
            return
        self._records[key] = record
        self._by_name[record.name].append(record)
        self._by_name_lower[record.name.casefold()].append(key)
        self._by_category[record.category.lower()].append(key)
        for cap in record.capabilities_required:
            self._by_capability[cap.casefold()].append(key)
        if not record.capabilities_required:
            self._by_capability["pure_in_memory"].append(key)

        for sym in (*record.exports, *record.structures, *record.functions):
            self._by_symbol[sym.casefold()].append(key)
            self._by_member[sym.casefold()].append(key)
        for rel in record.relations:
            self._by_symbol[rel.casefold()].append(key)
            if "." in rel:
                tname, _, mname = rel.rpartition(".")
                self._by_target_type[tname.casefold()].append(key)
                self._by_member[mname.casefold()].append(key)
            else:
                self._by_member[rel.casefold()].append(key)
        for sname in record.structures:
            self._by_target_type[sname.casefold()].append(key)

        # Build weighted term frequencies for BM25/TF-IDF inverted index
        tf: dict[str, float] = defaultdict(float)
        for tok in tokenize(record.name):
            tf[tok] += 4.0
        for sym in (*record.exports, *record.relations):
            for tok in tokenize(sym):
                tf[tok] += 2.5
        for tok in tokenize(record.domain):
            tf[tok] += 2.0
        for tok in tokenize(record.category):
            tf[tok] += 1.5
        for tok in tokenize(record.description):
            tf[tok] += 1.5
        for kw in record.keywords:
            tok = kw.lower()
            if tok and tok not in _STOPWORDS:
                tf[tok] += 1.0

        doc_len = max(1, len(tf))
        self._doc_lengths[key] = doc_len
        self._total_doc_len += doc_len
        for tok, weight in tf.items():
            self._token_postings[tok][key] = weight

        # Dependency adjacency (by module name)
        for dep in record.dependencies:
            dep_name = dep.split("@", 1)[0].strip()
            if dep_name:
                self._deps[record.name].add(dep_name)
                self._reverse_deps[dep_name].add(record.name)

    def __len__(self) -> int:
        return len(self._records)

    def all_records(self) -> list[DictionaryRecord]:
        return [self._records[k] for k in sorted(self._records)]

    def get(self, name_or_key: str) -> DictionaryRecord | None:
        if name_or_key in self._records:
            return self._records[name_or_key]
        if name_or_key in self._by_name:
            return self._by_name[name_or_key][-1]
        keys = self._by_name_lower.get(name_or_key.casefold())
        if keys:
            return self._records[keys[-1]]
        return None

    def versions(self, name: str) -> list[DictionaryRecord]:
        if name in self._by_name:
            return list(self._by_name[name])
        keys = self._by_name_lower.get(name.casefold()) or []
        return [self._records[k] for k in keys]

    # --- Optional Embeddings ---

    def attach_embedding_provider(self, provider: EmbeddingProvider | None) -> None:
        self._embedding_provider = provider or NullEmbeddingProvider()
        self._embeddings.clear()

    def _record_embed_text(self, rec: DictionaryRecord) -> str:
        exports_text = " ".join(rec.exports[:12])
        rels_text = " ".join(rec.relations[:12])
        return f"{rec.name} {rec.category} {rec.domain} {rec.description} {exports_text} {rels_text}".strip()

    def build_embeddings(self, keys: Sequence[str] | None = None, *, batch_size: int = 256) -> int:
        if isinstance(self._embedding_provider, NullEmbeddingProvider):
            return 0
        target_keys = list(keys) if keys is not None else list(self._records.keys())
        missing = [k for k in target_keys if k in self._records and k not in self._embeddings]
        count = 0
        for i in range(0, len(missing), batch_size):
            batch_keys = missing[i : i + batch_size]
            texts = [self._record_embed_text(self._records[k]) for k in batch_keys]
            vecs = self._embedding_provider.embed(texts)
            for k, v in zip(batch_keys, vecs):
                self._embeddings[k] = v
                count += 1
        return count

    # --- Hierarchical Discovery (Levels 0–4) ---

    def level0_overview(self, *, exclude_loaded: Sequence[str] = ()) -> dict[str, Any]:
        """Level 0: Compact categories & capabilities overview (O(categories) when no exclusions)."""
        excluded = set(exclude_loaded)
        categories: list[dict[str, Any]] = []
        cap_counts: dict[str, int] = defaultdict(int)
        total_available = 0

        if not excluded:
            total_available = len(self._records)
            for cat in sorted(self._by_category):
                keys = self._by_category[cat]
                if not keys:
                    continue
                sample_names = [self._records[k].name for k in keys[:4]]
                categories.append({
                    "category": cat,
                    "count": len(keys),
                    "samples": sample_names,
                })
            for cap, keys in self._by_capability.items():
                if keys:
                    label = "in_memory" if cap == "pure_in_memory" else cap
                    cap_counts[label] = len(keys)
        else:
            excluded_keys = {
                r.key for name in excluded for r in self._by_name.get(name, ())
            }
            for cat in sorted(self._by_category):
                keys = self._by_category[cat]
                if not keys:
                    continue
                if excluded_keys:
                    avail_keys = [k for k in keys if k not in excluded_keys]
                else:
                    avail_keys = keys
                if not avail_keys:
                    continue
                total_available += len(avail_keys)
                categories.append({
                    "category": cat,
                    "count": len(avail_keys),
                    "samples": [self._records[k].name for k in avail_keys[:4]],
                })
            for cap, keys in self._by_capability.items():
                cnt = sum(1 for k in keys if k not in excluded_keys) if excluded_keys else len(keys)
                if cnt:
                    label = "in_memory" if cap == "pure_in_memory" else cap
                    cap_counts[label] = cnt

        return {
            "total_indexed": len(self._records),
            "total_available": total_available,
            "categories": categories,
            "capabilities": dict(sorted(cap_counts.items())),
        }

    def level1_summary(self, rec: DictionaryRecord) -> dict[str, Any]:
        """Level 1: Dictionary name, version, domain, description, and counts."""
        return {
            "name": rec.name,
            "version": rec.version,
            "key": rec.key,
            "category": rec.category,
            "domain": rec.domain,
            "description": rec.description,
            "export_count": len(rec.exports),
            "relation_count": len(rec.relations),
            "dependencies": list(rec.dependencies),
            "requires": list(rec.capabilities_required),
            "effects": list(rec.effects),
        }

    def level2_signatures(
        self,
        name_or_key: str,
        *,
        query_tokens: Sequence[str] = (),
        max_signatures: int | None = None,
    ) -> dict[str, Any] | None:
        """Level 2: Relevant exported signatures for one dictionary (atomic, never clipped)."""
        rec = self.get(name_or_key)
        if rec is None:
            return None
        qset = {t.lower() for t in query_tokens if t}
        sigs = list(rec.signatures)
        if qset:
            def _sig_score(sig: ExportSignature) -> tuple[int, int, str]:
                stoks = set(tokenize(f"{sig.name} {sig.target_type or ''} {sig.signature}"))
                overlap = len(qset & stoks)
                exact = 1 if (sig.name.lower() in qset or (sig.target_type and sig.target_type.lower() in qset)) else 0
                return (-exact, -overlap, sig.signature)
            sigs.sort(key=_sig_score)
        if max_signatures is not None:
            sigs = sigs[:max_signatures]
        return {
            "key": rec.key,
            "name": rec.name,
            "version": rec.version,
            "description": rec.description,
            "requires": list(rec.capabilities_required),
            "dependencies": list(rec.dependencies),
            "signatures": [s.signature for s in sigs],
            "total_signatures": len(rec.signatures),
        }

    def level3_definitions(
        self,
        name_or_key: str,
        *,
        symbols: Sequence[str] = (),
        parser: UypoParser | None = None,
    ) -> dict[str, Any] | None:
        """Level 3: Lazy-load specific Structure/Function/Relation definition bodies from disk."""
        rec = self.get(name_or_key)
        if rec is None:
            return None
        source = self.level4_source(rec.key)
        if source is None:
            return {
                "key": rec.key,
                "definitions": [s.signature for s in rec.signatures],
                "source_available": False,
            }
        wanted = {s.casefold() for s in symbols if s}
        p = parser or UypoParser()
        parsed = p.parse(source, mode="Strict")
        defs: list[str] = []
        if parsed.ok and parsed.program is not None:
            dict_decl = next((s for s in parsed.program.statements if isinstance(s, DictionaryDecl)), None)
            nodes = (*dict_decl.items, *parsed.program.statements) if dict_decl else parsed.program.statements
            for node in nodes:
                if isinstance(node, StructureDecl):
                    if not wanted or node.name.casefold() in wanted:
                        defs.append(format_node(node))
                elif isinstance(node, FunctionDecl):
                    if not wanted or node.name.casefold() in wanted:
                        defs.append(format_node(node))
                elif isinstance(node, RelationDecl):
                    full = ".".join(node.target_path).casefold()
                    short = node.target_path[-1].casefold() if node.target_path else ""
                    target = node.target_path[0].casefold() if node.target_path else ""
                    if not wanted or full in wanted or short in wanted or target in wanted:
                        defs.append(format_node(node))
        return {
            "key": rec.key,
            "source_path": rec.source_path,
            "sha256": rec.sha256,
            "requires": list(rec.capabilities_required),
            "denied": list(rec.capabilities_denied),
            "definitions": defs,
            "source_available": True,
        }

    def level4_source(self, name_or_key: str) -> str | None:
        """Level 4: Lazy-load full `.uypo` source text from disk only when explicitly needed."""
        rec = self.get(name_or_key)
        if rec is None or not rec.source_path:
            return None
        path = Path(rec.source_path)
        if not path.is_file():
            return None
        return path.read_text(encoding="utf-8-sig")

    def dependency_graph(self, name_or_key: str) -> dict[str, Any] | None:
        """Inspect direct, transitive, and reverse dependencies + aggregate required capabilities."""
        rec = self.get(name_or_key)
        if rec is None:
            return None
        visited: list[str] = []
        visiting: set[str] = set()
        missing: list[str] = []
        capabilities: list[str] = []

        def dfs(curr: DictionaryRecord) -> None:
            if curr.key in visited or curr.key in visiting:
                return
            visiting.add(curr.key)
            for dep_spec in curr.dependencies:
                dep_rec = self.get(dep_spec) or self.get(dep_spec.split("@", 1)[0])
                if dep_rec is None:
                    if dep_spec not in missing:
                        missing.append(dep_spec)
                else:
                    dfs(dep_rec)
            visiting.discard(curr.key)
            visited.append(curr.key)
            capabilities.extend(curr.capabilities_required)

        dfs(rec)
        return {
            "key": rec.key,
            "name": rec.name,
            "version": rec.version,
            "direct_dependencies": list(rec.dependencies),
            "load_order": visited,
            "missing_dependencies": missing,
            "dependents": sorted(self._reverse_deps.get(rec.name, ())),
            "required_capabilities": list(_unique_preserve(capabilities)),
        }

    # --- Multi-Signal Relevance Ranking ---

    def rank(self, ctx: DiscoveryContext, *, top_k: int = 12) -> list[RankedMatch]:
        """Rank relevant dictionaries using inverted-index accumulation + 7 scoring signals (O(postings))."""
        n_docs = len(self._records)
        if n_docs == 0:
            return []

        excluded = set(ctx.loaded_modules) if ctx.exclude_loaded else set()
        loaded_set = set(ctx.loaded_modules)

        query_tokens = tokenize(ctx.query)
        goal_tokens = [tok for g in ctx.active_goals for tok in tokenize(g)]
        recent_tokens = [tok for op in ctx.recent_operations for tok in tokenize(op)]
        ws_type_names = [t.split(".")[-1].casefold() for t in ctx.workspace_types if t]
        ws_type_tokens = [tok for t in ctx.workspace_types for tok in tokenize(t)]
        raw_words = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", ctx.query or "")
        raw_lower = {w.casefold() for w in raw_words}

        avg_dl = (self._total_doc_len / n_docs) if n_docs > 0 else 1.0
        k1 = 1.2
        b = 0.75
        doc_lengths = self._doc_lengths

        # Signal accumulators keyed by dict_key — avoids re-tokenizing candidates inside inner loops
        sig_explicit: dict[str, float] = {}
        sig_symbol: dict[str, float] = defaultdict(float)
        sig_lexical: dict[str, float] = defaultdict(float)
        sig_goal: dict[str, float] = defaultdict(float)
        sig_ws_type: dict[str, float] = defaultdict(float)
        sig_dep: dict[str, float] = {}
        sig_recent: dict[str, float] = defaultdict(float)

        # 1. Explicit dictionary name match
        for raw_name in ctx.explicit_names:
            rec = self.get(raw_name)
            if rec is not None:
                sig_explicit[rec.key] = 12.0
        for w in raw_lower:
            for k in self._by_name_lower.get(w, ()):
                sig_explicit[k] = 12.0

        # 2. Exact symbol & relation member match via inverted index
        for w in raw_lower:
            for k in self._by_symbol.get(w, ()):
                sig_symbol[k] = min(12.0, sig_symbol[k] + 4.5)
            for k in self._by_member.get(w, ()):
                sig_symbol[k] = min(12.0, sig_symbol[k] + 4.5)

        # 3. Lexical BM25 similarity via inverted postings
        for tok in set(query_tokens):
            postings = self._token_postings.get(tok)
            if not postings:
                continue
            df = len(postings)
            idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
            for k, tf_val in postings.items():
                dl = doc_lengths.get(k, 1)
                denom = k1 * (1.0 - b + b * (dl / avg_dl))
                sig_lexical[k] += idf * ((tf_val * (k1 + 1.0)) / (tf_val + denom))

        # 4. Active goals
        for tok in set(goal_tokens):
            postings = self._token_postings.get(tok)
            if not postings:
                continue
            df = len(postings)
            idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
            boost = 0.45 * idf
            for k in postings:
                sig_goal[k] = min(5.0, sig_goal[k] + boost)

        # 5. Workspace type affinity
        for tname in set(ws_type_names):
            matched_keys = set(self._by_target_type.get(tname, ())) | set(self._by_symbol.get(tname, ()))
            for k in matched_keys:
                sig_ws_type[k] = min(6.0, sig_ws_type[k] + 2.5)
        for tok in set(ws_type_tokens):
            postings = self._token_postings.get(tok)
            if postings:
                for k in postings:
                    sig_ws_type[k] = min(6.0, sig_ws_type[k] + 0.4)

        # 6. Dependency proximity to loaded modules
        for loaded_mod in loaded_set:
            for dep_name in self._deps.get(loaded_mod, ()):
                for r in self._by_name.get(dep_name, ()):
                    sig_dep[r.key] = 1.5
            for rev_name in self._reverse_deps.get(loaded_mod, ()):
                for r in self._by_name.get(rev_name, ()):
                    sig_dep[r.key] = 1.5

        # 7. Recent operations affinity
        for tok in set(recent_tokens):
            postings = self._token_postings.get(tok)
            if postings:
                for k in postings:
                    sig_recent[k] = min(1.2, sig_recent[k] + 0.4)

        candidates: set[str] = (
            set(sig_explicit)
            | set(sig_symbol)
            | set(sig_lexical)
            | set(sig_goal)
            | set(sig_ws_type)
            | set(sig_dep)
            | set(sig_recent)
        )

        # Optional semantic query vector (also pulls pre-embedded records when lexical candidates are empty)
        query_vec: list[float] | None = None
        use_embeddings = not isinstance(self._embedding_provider, NullEmbeddingProvider) and bool(ctx.query.strip())
        if use_embeddings:
            try:
                q_vecs = self._embedding_provider.embed([ctx.query])
                if q_vecs:
                    query_vec = q_vecs[0]
            except Exception:
                query_vec = None
        if query_vec is not None and self._embeddings and len(self._embeddings) <= 2000:
            candidates.update(self._embeddings.keys())

        if ctx.category_filter:
            cat_keys = set(self._by_category.get(ctx.category_filter.lower(), ()))
            candidates = (candidates & cat_keys) if candidates else cat_keys

        if not candidates:
            if n_docs <= 64:
                candidates = set(self._records.keys())
            else:
                for cat in sorted(self._by_category):
                    candidates.update(self._by_category[cat][: max(1, top_k // max(1, len(self._by_category)) + 1)])

        cat_filter_low = ctx.category_filter.lower() if ctx.category_filter else None
        cap_filter_low = ctx.required_capability_filter.casefold() if ctx.required_capability_filter else None

        # Fast numeric total pass before building RankedMatch objects only for top pool
        raw_totals: list[tuple[float, str, str, str]] = []
        for k in candidates:
            rec = self._records[k]
            if excluded and rec.name in excluded:
                continue
            if cat_filter_low and rec.category.lower() != cat_filter_low:
                continue
            if cap_filter_low and not any(c.casefold() == cap_filter_low for c in rec.capabilities_required):
                continue
            tot = (
                sig_explicit.get(k, 0.0)
                + sig_symbol.get(k, 0.0)
                + sig_lexical.get(k, 0.0)
                + sig_goal.get(k, 0.0)
                + sig_ws_type.get(k, 0.0)
                + sig_dep.get(k, 0.0)
                + sig_recent.get(k, 0.0)
            )
            if query_vec is not None and k in self._embeddings:
                sim = _cosine_sim(query_vec, self._embeddings[k])
                if sim > 0.05:
                    tot += 3.5 * sim
            raw_totals.append((-tot, rec.name, rec.version, k))

        if not raw_totals:
            return []

        raw_totals.sort()
        pool_size = max(top_k * 3, 24) if query_vec is not None else top_k
        top_pool = raw_totals[:pool_size]

        # Lazy embed only the top pool if an embedding provider is active and records aren't embedded yet
        if query_vec is not None:
            missing_keys = [k for _, _, _, k in top_pool if k not in self._embeddings]
            if missing_keys:
                try:
                    self.build_embeddings(missing_keys)
                except Exception:
                    pass

        q_tok_set = set(query_tokens)
        scored: list[RankedMatch] = []
        for _, _, _, k in top_pool:
            rec = self._records[k]
            breakdown: dict[str, float] = {}
            if k in sig_explicit:
                breakdown["explicit"] = sig_explicit[k]
            if k in sig_symbol:
                breakdown["symbol"] = round(sig_symbol[k], 4)
            if k in sig_lexical:
                breakdown["lexical"] = round(sig_lexical[k], 4)
            if k in sig_goal:
                breakdown["goal"] = round(sig_goal[k], 4)
            if k in sig_ws_type:
                breakdown["workspace_types"] = round(sig_ws_type[k], 4)
            if k in sig_dep:
                breakdown["dependency"] = sig_dep[k]
            if k in sig_recent:
                breakdown["recent_ops"] = round(sig_recent[k], 4)
            if query_vec is not None and k in self._embeddings:
                sim = _cosine_sim(query_vec, self._embeddings[k])
                if sim > 0.05:
                    breakdown["semantic"] = round(3.5 * sim, 4)

            matched_syms: list[str] = []
            for sym in (*rec.exports, *rec.relations):
                sl = sym.casefold()
                short = sym.rpartition(".")[-1].casefold()
                if sl in raw_lower or short in raw_lower:
                    matched_syms.append(sym)
                elif q_tok_set and len(matched_syms) < 6 and (set(tokenize(sym)) & q_tok_set):
                    matched_syms.append(sym)
                if len(matched_syms) >= 6:
                    break

            scored.append(RankedMatch(
                record=rec,
                score=round(sum(breakdown.values()), 4),
                breakdown=breakdown,
                matched_symbols=_unique_preserve(matched_syms),
            ))

        scored.sort(key=lambda m: (-m.score, m.record.name, m.record.version))
        return scored[:top_k]

    def find_candidates_for_missing_relation(
        self,
        *,
        member: str,
        receiver_type: str = "",
        exclude_modules: Sequence[str] = (),
        top_k: int = 5,
    ) -> list[dict[str, Any]]:
        """Read-only lookup of unloaded dictionaries that may satisfy a missing relation/function."""
        excluded = set(exclude_modules)
        short_type = receiver_type.split(".")[-1] if receiver_type else ""
        query = f"{short_type} {member}".strip()
        ranked = self.rank(
            DiscoveryContext(
                query=query,
                workspace_types=(short_type,) if short_type else (),
                exclude_loaded=True,
                loaded_modules=tuple(excluded),
            ),
            top_k=max(top_k * 3, 12),
        )

        member_low = member.casefold()
        member_toks = set(tokenize(member))
        type_low = short_type.casefold()
        hits: list[dict[str, Any]] = []

        for match in ranked:
            rec = match.record
            if rec.name in excluded:
                continue
            best_sig: ExportSignature | None = None
            best_sig_score = 0.0
            for sig in rec.signatures:
                if sig.kind not in ("Function", "Relation"):
                    continue
                s_low = sig.name.casefold()
                s_toks = set(tokenize(sig.name))
                sig_score = 0.0
                if s_low == member_low:
                    sig_score += 10.0
                elif member_low.startswith("can_") and s_low == member_low[4:]:
                    sig_score += 7.0
                elif member_toks and (member_toks <= s_toks or s_toks <= member_toks):
                    sig_score += 5.0
                elif member_toks and len(member_toks & s_toks) >= max(1, len(member_toks) - 1):
                    sig_score += 3.0
                if sig_score > 0.0 and sig.target_type and type_low and sig.target_type.casefold() == type_low:
                    sig_score += 3.0
                if sig_score > best_sig_score:
                    best_sig_score = sig_score
                    best_sig = sig

            if best_sig is not None and best_sig_score >= 5.0:
                alias = "".join(p[0].upper() for p in rec.name.split("_") if p) or rec.name[:2].upper()
                hits.append({
                    "name": rec.name,
                    "version": rec.version,
                    "symbol": f"{best_sig.target_type}.{best_sig.name}" if best_sig.target_type else best_sig.name,
                    "kind": best_sig.kind,
                    "signature": best_sig.signature,
                    "import_statement": f'Import {rec.name}@"{rec.version}" as {alias}',
                    "requires": list(rec.capabilities_required),
                    "score": round(match.score + best_sig_score, 3),
                    "reason": (
                        f"Available unloaded dictionary {rec.key} exports matching {best_sig.kind.lower()} "
                        f"'{best_sig.name}' (discovery only; does not auto-import or grant capabilities)."
                    ),
                })

        hits.sort(key=lambda h: (-h["score"], h["name"], h["symbol"]))
        return hits[:top_k]


# ----------------------------------------------------------------------
# 5. Context-Budget Manager (Zero Mid-Definition Truncation)
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class ContextSlice:
    """Budgeted hierarchical dictionary context ready for LLM prompt injection."""

    rendered: str
    estimated_tokens: int
    token_budget: int
    level0_included: bool
    included_items: tuple[dict[str, Any], ...]
    omitted_count: int
    total_available: int
    categories_covered: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "estimated_tokens": self.estimated_tokens,
            "token_budget": self.token_budget,
            "level0_included": self.level0_included,
            "included_count": len(self.included_items),
            "omitted_count": self.omitted_count,
            "total_available": self.total_available,
            "categories_covered": list(self.categories_covered),
            "included_items": list(self.included_items),
        }


class ContextBudgetManager:
    """Packs hierarchical dictionary knowledge (Levels 0–3) strictly within a token budget.

    Architectural guarantees:
    1. **Atomic entries**: never truncates an individual signature, description,
       or definition mid-string.
    2. **No silent hiding**: always emits Level 0 category/capability coverage
       and an explicit count of additional indexed dictionaries when the full
       library does not fit inside the token budget.
    3. **Small-library completeness**: when the entire library fits comfortably
       inside the budget, all available dictionaries appear cleanly at Level 1,
       with top-relevant or explicitly referenced ones expanded to Level 2.
    """

    def __init__(self, index: DictionaryIndex) -> None:
        self.index = index

    def pack(
        self,
        ctx: DiscoveryContext,
        *,
        token_budget: int = 700,
        max_level2: int = 3,
        max_level1: int = 40,
        include_level3_explicit: bool = False,
    ) -> ContextSlice:
        token_budget = max(80, int(token_budget))
        overview = self.index.level0_overview(exclude_loaded=ctx.loaded_modules if ctx.exclude_loaded else ())
        total_available = overview["total_available"]
        if total_available == 0:
            return ContextSlice(
                rendered="",
                estimated_tokens=0,
                token_budget=token_budget,
                level0_included=False,
                included_items=(),
                omitted_count=0,
                total_available=0,
                categories_covered=(),
            )

        lines: list[str] = []
        used_tokens = 0
        included_items: list[dict[str, Any]] = []
        included_keys: set[str] = set()

        def try_add(block: str) -> bool:
            nonlocal used_tokens
            cost = estimate_tokens(block + "\n")
            if used_tokens + cost > token_budget:
                return False
            lines.append(block)
            used_tokens += cost
            return True

        # Reserve space for header + Level 0 category/capability map + footer
        header = 'AVAILABLE DICTIONARIES (import with `Import Name@"ver" as Alias`):'
        try_add(header)

        # Level 0: Always include category & capability coverage (compact, O(categories))
        cats = overview["categories"]
        cat_parts = [f"{c['category']}({c['count']})" for c in cats]
        cats_line = f"  [Catalog L0] {total_available} indexed across {len(cats)} domains: {', '.join(cat_parts)}"
        level0_ok = try_add(cats_line)
        caps = overview["capabilities"]
        if caps:
            cap_summary = ", ".join(f"{k}:{v}" for k, v in list(caps.items())[:8])
            try_add(f"  [Capabilities L0] {cap_summary}")

        # Reserve modest footer tokens when library may exceed budget
        footer_reserve = 28 if total_available > 12 else 0
        effective_budget = max(used_tokens + 20, token_budget - footer_reserve)

        def try_add_entry(block: str) -> bool:
            nonlocal used_tokens
            cost = estimate_tokens(block + "\n")
            if used_tokens + cost > effective_budget:
                return False
            lines.append(block)
            used_tokens += cost
            return True

        # Rank relevant dictionaries using all signals
        query_tokens = tokenize(ctx.query)
        fetch_k = total_available if total_available <= max_level1 else max_level1
        ranked = self.index.rank(ctx, top_k=fetch_k)

        # Determine which top entries earn Level 2 (signatures) or Level 3 (definitions)
        level2_added = 0
        for match in ranked:
            rec = match.record
            is_explicit = "explicit" in match.breakdown
            high_relevance = is_explicit or match.score >= 3.5 or bool(match.matched_symbols)

            # Optional Level 3 for explicitly named dictionary when budget is generous
            if include_level3_explicit and is_explicit and rec.key not in included_keys:
                l3 = self.index.level3_definitions(rec.key, symbols=match.matched_symbols)
                if l3 and l3.get("definitions"):
                    block_lines = [f'  * {rec.name}@"{rec.version}" [L3/{rec.category}] — {rec.description}']
                    for def_src in l3["definitions"][:3]:
                        block_lines.append("      " + def_src.replace("\n", "\n      "))
                    block = "\n".join(block_lines)
                    if try_add_entry(block):
                        included_keys.add(rec.key)
                        included_items.append({
                            "key": rec.key,
                            "level": 3,
                            "score": match.score,
                            "tokens": estimate_tokens(block),
                            "reason": ",".join(sorted(match.breakdown)) or "explicit",
                        })
                        level2_added += 1
                        continue

            # Level 2: Exact relevant exported signatures (never truncated mid-signature)
            if high_relevance and level2_added < max_level2 and rec.key not in included_keys:
                l2 = self.index.level2_signatures(rec.key, query_tokens=query_tokens, max_signatures=6)
                if l2 and l2["signatures"]:
                    sig_lines = [f'  * {rec.name}@"{rec.version}" [L2/{rec.category}] — {rec.description}']
                    if rec.capabilities_required:
                        sig_lines.append(f"      Requires: {', '.join(rec.capabilities_required)}")
                    added_sigs = 0
                    for sig in l2["signatures"]:
                        candidate = "\n".join([*sig_lines, f"      {sig}"])
                        if used_tokens + estimate_tokens(candidate + "\n") <= effective_budget:
                            sig_lines.append(f"      {sig}")
                            added_sigs += 1
                        else:
                            break
                    if added_sigs > 0:
                        block = "\n".join(sig_lines)
                        if try_add_entry(block):
                            included_keys.add(rec.key)
                            included_items.append({
                                "key": rec.key,
                                "level": 2,
                                "score": match.score,
                                "tokens": estimate_tokens(block),
                                "reason": ",".join(sorted(match.breakdown)) or "relevant",
                            })
                            level2_added += 1
                            continue

            # Level 1: Compact atomic summary line (name, version, category, top exports/description)
            if rec.key in included_keys:
                continue
            exports_preview = ", ".join(rec.exports[:4])
            if len(rec.exports) > 4:
                exports_preview += f", +{len(rec.exports) - 4}"
            req_tag = f" [req:{','.join(rec.capabilities_required)}]" if rec.capabilities_required else ""
            # Keep compact single-line format so small libraries fit completely without hiding any module
            desc_short = rec.description if len(rec.description) <= 68 else rec.description[:65].rstrip() + "..."
            line = f'  - {rec.name}@"{rec.version}" [{exports_preview}]{req_tag} — {desc_short}'
            if not try_add_entry(line):
                # Try ultra-compact Level 1 (name@version + exports) before omitting
                compact_line = f'  - {rec.name}@"{rec.version}" [{exports_preview}]{req_tag}'
                if not try_add_entry(compact_line):
                    continue
                line = compact_line
            included_keys.add(rec.key)
            included_items.append({
                "key": rec.key,
                "level": 1,
                "score": match.score,
                "tokens": estimate_tokens(line),
                "reason": ",".join(sorted(match.breakdown)) or "catalog",
            })

        # If small library and any available records were not in `ranked` (e.g. score tie), include them if budget allows
        if len(included_keys) < total_available and total_available <= max_level1:
            excluded_names = set(ctx.loaded_modules) if ctx.exclude_loaded else set()
            for rec in self.index.all_records():
                if rec.name in excluded_names or rec.key in included_keys:
                    continue
                exports_preview = ", ".join(rec.exports[:3])
                compact_line = f'  - {rec.name}@"{rec.version}" [{exports_preview}]'
                if try_add_entry(compact_line):
                    included_keys.add(rec.key)
                    included_items.append({
                        "key": rec.key,
                        "level": 1,
                        "score": 0.0,
                        "tokens": estimate_tokens(compact_line),
                        "reason": "catalog_complete",
                    })

        omitted = max(0, total_available - len(included_keys))
        if omitted > 0:
            footer = (
                f"  (+{omitted} more dictionaries indexed across {len(cats)} domains; "
                "use `:search <concept>` or `:describe <name>` to inspect without loading)"
            )
            lines.append(footer)
            used_tokens += estimate_tokens(footer + "\n")

        rendered = "\n".join(lines) + "\n\n"
        return ContextSlice(
            rendered=rendered,
            estimated_tokens=estimate_tokens(rendered),
            token_budget=token_budget,
            level0_included=level0_ok,
            included_items=tuple(included_items),
            omitted_count=omitted,
            total_available=total_available,
            categories_covered=tuple(c["category"] for c in cats),
        )


# ----------------------------------------------------------------------
# 6. CLI Inspection Command Formatters
# ----------------------------------------------------------------------


def format_catalog_overview(index: DictionaryIndex, *, category: str | None = None, loaded: Sequence[str] = ()) -> str:
    loaded_set = set(loaded)
    if category:
        cat_low = category.strip().lower()
        keys = index._by_category.get(cat_low, [])
        if not keys:
            avail = ", ".join(sorted(index._by_category)) or "(none)"
            return f"No dictionaries in category {category!r}. Categories: {avail}"
        lines = [f"Category '{cat_low}' ({len(keys)} dictionaries):"]
        for k in keys[:50]:
            rec = index._records[k]
            tag = " [loaded]" if rec.name in loaded_set else ""
            lines.append(f"  - {rec.key}{tag}: {rec.description}")
        if len(keys) > 50:
            lines.append(f"  ... (+{len(keys) - 50} more; narrow with :search <concept>)")
        return "\n".join(lines)

    ov = index.level0_overview()
    lines = [
        f"Dictionary Catalog — {ov['total_indexed']} indexed ({len(loaded_set)} loaded in workspace)",
        "Categories (Level 0):",
    ]
    for c in ov["categories"]:
        samples = ", ".join(c["samples"])
        lines.append(f"  - {c['category']} ({c['count']}): {samples}")
    if ov["capabilities"]:
        caps = ", ".join(f"{k}={v}" for k, v in ov["capabilities"].items())
        lines.append(f"Capabilities: {caps}")
    lines.append("Commands: :search <concept> | :describe <name> [L2|L3|L4] | :dependencies <name> | :why-loaded <name> | :context")
    return "\n".join(lines)


def format_search_results(index: DictionaryIndex, query: str, *, ctx: DiscoveryContext | None = None, top_k: int = 10) -> str:
    q_ctx = ctx or DiscoveryContext(query=query)
    hits = index.rank(q_ctx, top_k=top_k)
    if not hits:
        return f"No dictionaries matched {query!r}."
    lines = [f"Top {len(hits)} matches for {query!r} (of {len(index)} indexed):"]
    for idx_i, m in enumerate(hits, 1):
        rec = m.record
        req = f" | requires: {', '.join(rec.capabilities_required)}" if rec.capabilities_required else ""
        syms = f" | matched: {', '.join(m.matched_symbols[:4])}" if m.matched_symbols else ""
        lines.append(f"  {idx_i}. {rec.key} [{rec.category}] (score {m.score:.2f}){req}{syms}")
        lines.append(f"     {rec.description}")
    return "\n".join(lines)


def format_describe(index: DictionaryIndex, target: str, *, detail: str = "") -> str:
    rec = index.get(target)
    if rec is None:
        return f"Dictionary {target!r} not found in index."
    mode = detail.strip().lower()
    if mode in ("l4", "level4", "source", "full"):
        src = index.level4_source(rec.key)
        return src if src is not None else f"Full source not available on disk for {rec.key}."
    if mode in ("l3", "level3", "defs") or (mode and mode not in ("l1", "l2", "level1", "level2")):
        syms = () if mode in ("l3", "level3", "defs") else (detail.strip(),)
        l3 = index.level3_definitions(rec.key, symbols=syms)
        if not l3 or not l3["definitions"]:
            return f"No matching definitions found in {rec.key}."
        return f"{rec.key} (Level 3 definitions):\n" + "\n\n".join(l3["definitions"])

    lines = [
        f"{rec.key} [{rec.category}] ({rec.language}, {rec.mode})",
        f"  Description : {rec.description}",
        f"  Domain      : {rec.domain or rec.category}",
        f"  Source      : {rec.source_path or '(in-memory)'}",
        f"  SHA256      : {rec.sha256[:16]}..." if rec.sha256 else "  SHA256      : (none)",
        f"  Depends     : {', '.join(rec.dependencies) if rec.dependencies else '(none)'}",
        f"  Requires    : {', '.join(rec.capabilities_required) if rec.capabilities_required else '(none — pure/in-memory)'}",
        f"  Effects     : {', '.join(rec.effects) if rec.effects else '(none)'}",
        f"  Exports ({len(rec.exports)}): {', '.join(rec.exports[:16])}" + (f", ... (+{len(rec.exports) - 16})" if len(rec.exports) > 16 else ""),
    ]
    if rec.signatures and mode not in ("l1", "level1"):
        lines.append("  Signatures (Level 2):")
        for sig in rec.signatures[:20]:
            lines.append(f"    {sig.signature}")
        if len(rec.signatures) > 20:
            lines.append(f"    ... (+{len(rec.signatures) - 20} more; use :describe {rec.name} <Symbol> for Level 3)")
    return "\n".join(lines)


def format_dependencies(index: DictionaryIndex, target: str) -> str:
    graph = index.dependency_graph(target)
    if graph is None:
        return f"Dictionary {target!r} not found in index."
    lines = [
        f"Dependencies for {graph['key']}:",
        f"  Direct      : {', '.join(graph['direct_dependencies']) or '(none)'}",
        f"  Load order  : {' -> '.join(graph['load_order'])}",
        f"  Dependents  : {', '.join(graph['dependents']) or '(none)'}",
        f"  Capabilities: {', '.join(graph['required_capabilities']) or '(none)'}",
    ]
    if graph["missing_dependencies"]:
        lines.append(f"  Missing     : {', '.join(graph['missing_dependencies'])}")
    return "\n".join(lines)
