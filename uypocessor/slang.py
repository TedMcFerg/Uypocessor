"""Backup Slang dictionary stored as native, parse-verified `.uypo`.

Kept outside `dictionaries/` (under `.uypocessor/slang.uypo` for file-backed
projects) so adding learned phrases never invalidates `uypo_programs` SHA-256 pins.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from .uypo_parser import (
    DictionaryDecl,
    FunctionDecl,
    ListLit,
    RecordLit,
    StringLit,
    UypoParser,
)
from .uypo_writer import UypoWriter, format_value


_PUNCT_RE = re.compile(r"[?!.,;:]+$")
_WS_RE = re.compile(r"\s+")


def normalize_phrase(text: str) -> str:
    """Normalize a natural-language phrase for backup Slang lookup."""
    cleaned = _WS_RE.sub(" ", text.strip()).strip()
    cleaned = _PUNCT_RE.sub("", cleaned).strip()
    return cleaned.casefold()


@dataclass(frozen=True)
class SlangEntry:
    phrase: str
    target: str
    note: str = ""


class SlangDictionary:
    """Native `.uypo` backup phrase-to-Uypocode dictionary."""

    def __init__(
        self,
        path: Path | None = None,
        *,
        persist: bool = False,
        parser: UypoParser | None = None,
    ) -> None:
        self.path = Path(path) if path is not None else None
        self.persist = persist and self.path is not None
        self.parser = parser or UypoParser()
        self._entries: dict[str, SlangEntry] = {}
        if self.path is not None and self.path.is_file():
            self._load()

    def _load(self) -> None:
        if self.path is None or not self.path.is_file():
            return
        parsed = self.parser.parse_file(self.path, mode="Strict")
        if not parsed.ok or parsed.program is None:
            return
        for stmt in parsed.program.statements:
            if not isinstance(stmt, DictionaryDecl) or stmt.name != "Slang":
                continue
            for item in stmt.items:
                if not isinstance(item, FunctionDecl) or item.name != "Phrases":
                    continue
                if not item.body.statements:
                    continue
                last = item.body.statements[-1]
                if not isinstance(last, ListLit):
                    continue
                for elem in last.items:
                    if not isinstance(elem, RecordLit):
                        continue
                    fields = {k: v.value for k, v in elem.fields if isinstance(v, StringLit)}
                    phrase = fields.get("Phrase", "").strip()
                    target = fields.get("Target", "").strip()
                    note = fields.get("Note", "").strip()
                    key = normalize_phrase(phrase)
                    if key and target:
                        self._entries[key] = SlangEntry(phrase=phrase, target=target, note=note)

    def render_uypo(self) -> str:
        """Render the current slang entries as a canonical Uypocode Dictionary."""
        rows = []
        for entry in self._entries.values():
            rows.append(
                f"            (Phrase = {format_value(entry.phrase)}, "
                f"Target = {format_value(entry.target)}, "
                f"Note = {format_value(entry.note)})"
            )
        if rows:
            body = "[\n" + ",\n".join(rows) + "\n        ]"
        else:
            body = "[]"
        return (
            "// @uypo-kind: dictionary\n"
            "Dictionary Slang {\n"
            '    "Learned natural-language backup aliases for this workspace."\n'
            '    Version = "1.0.0"\n'
            '    Language = "6.1"\n'
            "    Mode = Strict\n"
            "    Depends = []\n"
            "    Requires = []\n"
            "    Exports = [Phrases]\n\n"
            "    Boundary {\n"
            '        Models = "Backup natural-language phrase aliases checked only when primary parsing and translation stall"\n'
            '        Does_Not_Grant = ["Automatic_Installation", "Host_Capabilities"]\n'
            "    }\n\n"
            "    Function Phrases() -> List<Record> : Pure {\n"
            f"        {body}\n"
            "    }\n"
            "}\n"
        )

    def _save(self) -> None:
        if not self.persist or self.path is None:
            return
        writer = UypoWriter(parser=self.parser, sandbox_root=self.path.parent)
        receipt = writer.write_uypo_file(
            self.path,
            self.render_uypo(),
            file_kind="dictionary",
            canonicalize=False,
            overwrite=True,
        )
        if not receipt.ok:
            raise ValueError(f"Unable to save slang dictionary: {receipt.stall}")

    def lookup(self, phrase: str) -> SlangEntry | None:
        return self._entries.get(normalize_phrase(phrase))

    def entries(self) -> tuple[SlangEntry, ...]:
        return tuple(self._entries.values())

    def add(self, phrase: str, target: str, note: str = "") -> SlangEntry:
        """Validate and record a phrase -> canonical Uypocode backup entry."""
        key = normalize_phrase(phrase)
        if not key:
            raise ValueError("Slang phrase must be nonempty.")
        cleaned_target = target.strip()
        parsed = self.parser.parse(cleaned_target, mode="Strict")
        if not parsed.ok or not parsed.program or not parsed.program.statements:
            detail = parsed.stall.detail if parsed.stall else "Invalid Uypocode target."
            raise ValueError(f"Slang target must be valid Uypocode: {detail}")
        if any(isinstance(s, DictionaryDecl) for s in parsed.program.statements):
            raise ValueError("Slang target cannot declare a Dictionary.")
        entry = SlangEntry(phrase=phrase.strip(), target=cleaned_target, note=note.strip())
        self._entries[key] = entry
        self._save()
        return entry

    def remove(self, phrase: str) -> bool:
        key = normalize_phrase(phrase)
        if key not in self._entries:
            return False
        del self._entries[key]
        self._save()
        return True

    def clear(self) -> None:
        self._entries.clear()
        self._save()

    def format_for_prompt(self, *, max_entries: int = 25) -> str:
        items = list(self._entries.values())[-max_entries:]
        if not items:
            return ""
        lines = []
        for entry in items:
            suffix = f"  // {entry.note}" if entry.note else ""
            lines.append(f'  - "{entry.phrase}" => {entry.target}{suffix}')
        return "\n".join(lines)
