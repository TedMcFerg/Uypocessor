"""Reusable HTML world renderer and local web player for Uypocode manifest worlds.

Supports two browser UI backends:
1. ``classic`` (default): zero-dependency stdlib web player for Animals /
   Uypocode 6.0 manifest worlds::

       python -m uypocessor.web_player ../Programs/Animals-feature-uypocode-farm/World_Manifest.json --save haven.db
       python -m uypocessor.web_player --resume haven.db --port 8765

2. ``uyportal``: launches Uyportal's full split-pane Uypocessor Studio & Live
   Observatory (FastAPI + SSE) for any Uypo, manifest app, world, kernel, or
   dictionary catalog::

       python -m uypocessor.web_player --ui uyportal --offline
       python -m uypocessor.web_player uypos/mission_planner.uypo --uyportal --offline

The type-dispatched ``render_uypo_value()`` helper also serves as a reusable
building block for rendering arbitrary Uypocode structures (such as Labyrinth /
Uyportal rooms) safely in HTML.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import html
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import socket
import sys
import threading
import time
from typing import Any, Callable
from urllib.parse import parse_qs, urlencode, urlparse
import webbrowser

from .animals_adapter import ManifestSession, open_world

HtmlRenderer = Callable[[dict[str, Any], Callable[[Any], str]], str]


# ----------------------------------------------------------------------
# Reusable Type-Dispatched HTML Renderer for Uypocode Plain Data
# ----------------------------------------------------------------------


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _render_stock_card(obj: dict[str, Any], recurse: Callable[[Any], str]) -> str:
    name = _esc(obj.get("Name", "Stock"))
    unit = _esc(obj.get("Unit", ""))
    level = obj.get("Level", 0)
    cap = obj.get("Capacity")
    pct_html = ""
    if isinstance(level, (int, float)) and isinstance(cap, (int, float)) and cap > 0:
        pct = max(0, min(100, int(round((level / cap) * 100))))
        pct_html = (
            f'<div class="meter"><div class="meter-fill" style="width:{pct}%"></div></div>'
            f'<div class="muted">{_esc(level)} / {_esc(cap)} {unit}</div>'
        )
    else:
        pct_html = f'<div class="stat-big">{_esc(level)} <span class="muted">{unit}</span></div>'
    return (
        f'<div class="uypo-card uypo-stock">'
        f'<div class="uypo-card-head"><strong>{name}</strong>'
        f'<span class="badge">{_esc(obj.get("__structure__", "Stock"))}</span></div>'
        f'{pct_html}</div>'
    )


def _render_generic_instance(obj: dict[str, Any], recurse: Callable[[Any], str]) -> str:
    struct = _esc(obj.get("__structure__", "Instance"))
    title = _esc(obj.get("Name") or obj.get("Title") or struct)
    rows = []
    for key, val in obj.items():
        if key.startswith("__"):
            continue
        rows.append(f"<dt>{_esc(key)}</dt><dd>{recurse(val)}</dd>")
    body = f'<dl class="uypo-kv">{"".join(rows)}</dl>' if rows else '<span class="muted">Empty</span>'
    return (
        f'<div class="uypo-card">'
        f'<div class="uypo-card-head"><strong>{title}</strong><span class="badge">{struct}</span></div>'
        f'{body}</div>'
    )


DEFAULT_STRUCTURE_RENDERERS: dict[str, HtmlRenderer] = {
    "Systems.Stock": _render_stock_card,
}


def render_uypo_value(
    value: Any,
    *,
    registry: dict[str, HtmlRenderer] | None = None,
    _depth: int = 0,
) -> str:
    """Render any ``to_plain_data()`` Uypocode value into XSS-safe HTML."""
    active_registry = DEFAULT_STRUCTURE_RENDERERS if registry is None else {
        **DEFAULT_STRUCTURE_RENDERERS,
        **registry,
    }
    if _depth > 10:
        return '<span class="muted">...</span>'

    def recurse(child: Any) -> str:
        return render_uypo_value(child, registry=registry, _depth=_depth + 1)

    if value is None:
        return '<span class="muted">None</span>'
    if isinstance(value, bool):
        cls = "pill-ok" if value else "pill-bad"
        return f'<span class="pill {cls}">{"Yes" if value else "No"}</span>'
    if isinstance(value, (int, float)):
        return f'<span class="num">{_esc(value)}</span>'
    if isinstance(value, str):
        return f'<span class="txt">{_esc(value)}</span>'
    if isinstance(value, list):
        if not value:
            return '<span class="muted">None</span>'
        if all(isinstance(item, (str, int, float, bool)) for item in value):
            pills = "".join(f'<span class="pill">{_esc(item)}</span>' for item in value)
            return f'<div class="pill-row">{pills}</div>'
        items = "".join(f"<li>{recurse(item)}</li>" for item in value)
        return f'<ul class="uypo-list">{items}</ul>'
    if isinstance(value, dict):
        tag = value.get("__uypo__")
        if tag == "Instance":
            struct = str(value.get("__structure__", ""))
            renderer = active_registry.get(struct, _render_generic_instance)
            return renderer(value, recurse)
        if tag == "InstanceRef":
            struct = _esc(value.get("structure", "Ref"))
            iid = _esc(value.get("instance_id", ""))
            return f'<span class="pill pill-ref" title="{iid}">&rarr; {struct}</span>'
        if tag == "Approx":
            return f'<span class="pill pill-approx">{_esc(value.get("low"))}&ndash;{_esc(value.get("high"))}</span>'
        if tag == "Stall":
            reason = _esc(value.get("reason", "Stall"))
            detail = _esc(value.get("detail", ""))
            return f'<div class="alert alert-err"><strong>{reason}</strong> {detail}</div>'
        if tag == "Productive_Stall":
            reason = _esc(value.get("Reason", "Productive_Stall"))
            note = _esc(value.get("Yield", ""))
            return f'<div class="alert alert-warn"><strong>{reason}</strong> {note}</div>'
        if not value:
            return '<span class="muted">Empty</span>'
        rows = [
            f"<dt>{_esc(k)}</dt><dd>{recurse(v)}</dd>"
            for k, v in value.items()
            if not str(k).startswith("__")
        ]
        return f'<dl class="uypo-kv">{"".join(rows)}</dl>'
    return _esc(value)


# ----------------------------------------------------------------------
# Interactive World Page Renderer
# ----------------------------------------------------------------------


@dataclass
class LogEntry:
    kind: str  # "play" | "preview" | "error" | "info" | "build"
    command: str
    message: str
    detail: Any = None


@dataclass
class PlayerUIState:
    log: list[LogEntry] = field(default_factory=list)
    last_preview: tuple[str, dict[str, Any]] | None = None
    inspected: tuple[str, dict[str, Any]] | None = None

    def add_log(self, kind: str, command: str, message: str, detail: Any = None) -> None:
        self.log.insert(0, LogEntry(kind=kind, command=command, message=message, detail=detail))
        del self.log[25:]


_CSS = """
:root {
  --bg: #151412;
  --panel: #1f1d1a;
  --panel-alt: #272420;
  --border: #38332c;
  --text: #efe9df;
  --muted: #a69c8e;
  --accent: #d99b43;
  --accent-dim: #543e1c;
  --ok: #59a86b;
  --ok-bg: #1b3322;
  --bad: #d96559;
  --bad-bg: #3b1d1b;
  --warn-bg: #382c16;
  --radius: 10px;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
  background: var(--bg);
  color: var(--text);
  line-height: 1.5;
}
header {
  background: var(--panel);
  border-bottom: 1px solid var(--border);
  padding: 16px 24px;
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}
header h1 { margin: 0; font-size: 1.35rem; color: var(--accent); }
.goal { margin: 4px 0 0; color: var(--muted); font-size: 0.92rem; max-width: 72ch; }
.header-meta { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
main {
  max-width: 1240px;
  margin: 0 auto;
  padding: 20px 24px 48px;
  display: grid;
  grid-template-columns: minmax(0, 1.55fr) minmax(300px, 1fr);
  gap: 20px;
}
@media (max-width: 860px) {
  main { grid-template-columns: 1fr; }
}
.panel {
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 16px 18px;
  margin-bottom: 16px;
}
.panel h2 {
  margin: 0 0 12px;
  font-size: 0.92rem;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: var(--muted);
}
.scene-text {
  font-size: 1.08rem;
  margin: 0;
  white-space: pre-wrap;
}
.actions-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.action-chip {
  display: inline-flex;
  align-items: stretch;
  border: 1px solid var(--border);
  border-radius: 8px;
  overflow: hidden;
  background: var(--panel-alt);
}
.action-chip form { margin: 0; display: flex; }
button {
  cursor: pointer;
  border: 1px solid var(--border);
  background: var(--panel-alt);
  color: var(--text);
  padding: 7px 12px;
  border-radius: 7px;
  font-size: 0.92rem;
}
button:hover { border-color: var(--accent); color: var(--accent); }
button.primary {
  background: var(--accent-dim);
  border-color: var(--accent);
  color: var(--text);
  font-weight: 600;
}
button.primary:hover { background: var(--accent); color: #151412; }
.action-chip button { border: 0; border-radius: 0; }
.action-chip .btn-play { font-weight: 600; padding: 8px 13px; }
.action-chip .btn-prev {
  border-left: 1px solid var(--border);
  color: var(--muted);
  font-size: 0.8rem;
  padding: 8px 9px;
}
.cmd-form { display: flex; gap: 8px; margin-top: 12px; flex-wrap: wrap; }
input[type="text"] {
  flex: 1;
  min-width: 180px;
  background: var(--bg);
  border: 1px solid var(--border);
  border-radius: 7px;
  color: var(--text);
  padding: 8px 11px;
  font-size: 0.94rem;
}
input[type="text"]:focus { outline: none; border-color: var(--accent); }
.pill {
  display: inline-block;
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 0.82rem;
  border: 1px solid var(--border);
  background: var(--panel-alt);
}
.pill-ok { background: var(--ok-bg); border-color: var(--ok); color: #a8e6b5; }
.pill-bad { background: var(--bad-bg); border-color: var(--bad); color: #f6b2aa; }
.pill-ref { border-style: dashed; color: var(--accent); }
.pill-approx { background: var(--warn-bg); border-color: var(--accent); color: #f6d59d; }
.pill-row { display: flex; flex-wrap: wrap; gap: 6px; }
.badge {
  font-size: 0.74rem;
  padding: 2px 7px;
  border-radius: 6px;
  background: var(--bg);
  color: var(--muted);
  border: 1px solid var(--border);
}
.muted { color: var(--muted); font-size: 0.88rem; }
.num { font-variant-numeric: tabular-nums; color: #f3d096; font-weight: 600; }
.uypo-kv {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 5px 12px;
  margin: 0;
  font-size: 0.9rem;
}
.uypo-kv dt { color: var(--muted); font-weight: 500; }
.uypo-kv dd { margin: 0; min-width: 0; word-break: break-word; }
.uypo-card {
  background: var(--panel-alt);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 10px 12px;
  margin-top: 6px;
}
.uypo-card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.uypo-list { margin: 0; padding-left: 18px; }
.meter {
  height: 8px;
  background: var(--bg);
  border-radius: 999px;
  overflow: hidden;
  margin: 6px 0;
}
.meter-fill { height: 100%; background: var(--accent); }
.alert {
  padding: 10px 12px;
  border-radius: 8px;
  margin-bottom: 10px;
  font-size: 0.92rem;
}
.alert-ok { background: var(--ok-bg); border: 1px solid var(--ok); }
.alert-err { background: var(--bad-bg); border: 1px solid var(--bad); }
.alert-warn { background: var(--warn-bg); border: 1px solid var(--accent); }
.map-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(135px, 1fr));
  gap: 8px;
}
.room-node {
  background: var(--panel-alt);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px 10px;
  font-size: 0.86rem;
}
.room-node.here {
  border-color: var(--accent);
  background: var(--accent-dim);
}
.room-node .exits { margin-top: 6px; display: flex; flex-wrap: wrap; gap: 4px; }
.room-node .exits button { padding: 2px 7px; font-size: 0.76rem; }
.log-entry {
  border-top: 1px solid var(--border);
  padding: 8px 0;
  font-size: 0.9rem;
}
.log-entry:first-child { border-top: 0; padding-top: 0; }
.log-cmd { font-family: ui-monospace, SFMono-Regular, Consolas, monospace; color: var(--accent); font-size: 0.84rem; }
a.inspect-link {
  text-decoration: none;
  color: var(--text);
  border: 1px solid var(--border);
  background: var(--panel-alt);
  padding: 3px 9px;
  border-radius: 999px;
  font-size: 0.84rem;
}
a.inspect-link:hover, a.inspect-link.active {
  border-color: var(--accent);
  color: var(--accent);
}
"""


def _render_map_panel(snapshot: dict[str, Any]) -> str:
    places = snapshot.get("places")
    if not isinstance(places, dict) or not places:
        return ""
    state = snapshot["view"].get("State") or {}
    current_loc = str(state.get("Location", "")).lower()
    available = set(snapshot["view"].get("Actions") or [])
    cards = []
    for key, place in places.items():
        if not isinstance(place, dict) or key.startswith("__"):
            continue
        name = str(place.get("Name", key))
        here = name.lower() == current_loc
        adjacent = place.get("Adjacent") or []
        exit_btns = []
        for adj in adjacent:
            cmd = f"go {adj}"
            if here and cmd in available:
                exit_btns.append(
                    f'<form method="post" action="/play" style="display:inline">'
                    f'<input type="hidden" name="command" value="{_esc(cmd)}">'
                    f'<button type="submit">&rarr; {_esc(adj)}</button></form>'
                )
            else:
                exit_btns.append(f'<span class="badge">{_esc(adj)}</span>')
        here_tag = ' <span class="badge">Here</span>' if here else ""
        cards.append(
            f'<div class="room-node{" here" if here else ""}">'
            f'<div><strong>{_esc(name)}</strong>{here_tag}</div>'
            f'<div class="exits">{"".join(exit_btns)}</div>'
            f"</div>"
        )
    if not cards:
        return ""
    return (
        '<section class="panel"><h2>Connected Places</h2>'
        f'<div class="map-grid">{"".join(cards)}</div></section>'
    )


def render_world_page(
    snapshot: dict[str, Any],
    ui: PlayerUIState,
    *,
    registry: dict[str, HtmlRenderer] | None = None,
) -> str:
    """Render the complete interactive HTML page for a Uypocode manifest world."""
    view = snapshot["view"]
    world_title = _esc(view.get("World", "Uypocode World"))
    goal = _esc(view.get("Goal", ""))
    scene = _esc(view.get("Scene", ""))
    status = str(view.get("Status", "playing"))
    status_cls = "pill-ok" if status == "won" else ("pill-bad" if status == "lost" else "")
    actions = view.get("Actions") or []

    undo_btn = ""
    if snapshot.get("can_undo"):
        undo_btn = (
            '<form method="post" action="/undo" style="margin:0">'
            '<button type="submit">Undo</button></form>'
        )

    action_chips = []
    for act in actions:
        esc_act = _esc(act)
        action_chips.append(
            f'<div class="action-chip">'
            f'<form method="post" action="/play"><input type="hidden" name="command" value="{esc_act}">'
            f'<button class="btn-play" type="submit">{esc_act}</button></form>'
            f'<form method="post" action="/preview"><input type="hidden" name="command" value="{esc_act}">'
            f'<button class="btn-prev" type="submit" title="Preview without applying">?</button></form>'
            f"</div>"
        )
    actions_html = (
        f'<div class="actions-grid">{"".join(action_chips)}</div>'
        if action_chips
        else f'<p class="muted">No further moves ({_esc(status)}).</p>'
    )

    preview_html = ""
    if ui.last_preview is not None:
        cmd, decision = ui.last_preview
        allowed = bool(decision.get("Allowed"))
        cls = "alert-ok" if allowed else "alert-err"
        verdict = "Allowed" if allowed else "Blocked"
        preview_html = (
            f'<section class="panel"><h2>Preview: {_esc(cmd)}</h2>'
            f'<div class="alert {cls}"><strong>{verdict}</strong> &mdash; preview only, no state changed.</div>'
            f'{render_uypo_value(decision, registry=registry)}</section>'
        )

    build_html = ""
    if snapshot.get("can_build"):
        pending = snapshot.get("pending_build")
        if pending:
            q = _esc(pending.get("question", "Please clarify your request."))
            build_html = (
                '<section class="panel"><h2>Construction (Clarification Needed)</h2>'
                f'<div class="alert alert-warn"><strong>Productive Stall:</strong> {q}</div>'
                '<form class="cmd-form" method="post" action="/build">'
                '<input type="text" name="text" placeholder="Answer the clarification..." required>'
                '<button class="primary" type="submit">Reply</button></form>'
                '<form method="post" action="/build/cancel" style="margin-top:8px">'
                '<button type="submit">Cancel Request</button></form></section>'
            )
        else:
            build_html = (
                '<section class="panel"><h2>Construction (/build)</h2>'
                '<p class="muted">Describe something to build. The model proposes a read-only relation, '
                'which is validated in isolation before committing.</p>'
                '<form class="cmd-form" method="post" action="/build">'
                '<input type="text" name="text" placeholder="e.g. Build a wooden fence around the pasture using wood from the barn" required>'
                '<button class="primary" type="submit">Propose Build</button></form></section>'
            )

    log_items = []
    for entry in ui.log:
        cls = "alert-err" if entry.kind == "error" else ("alert-warn" if entry.kind == "preview" else "")
        box_open = f'<div class="alert {cls}">' if cls else ""
        box_close = "</div>" if cls else ""
        log_items.append(
            f'<div class="log-entry">{box_open}'
            f'<div class="log-cmd">&gt; {_esc(entry.command)}</div>'
            f'<div>{_esc(entry.message)}</div>{box_close}</div>'
        )
    log_html = "".join(log_items) if log_items else '<p class="muted">No turns recorded yet.</p>'

    inspect_links = []
    active_name = ui.inspected[0] if ui.inspected else ""
    for name in snapshot.get("inspectables") or []:
        cls = "inspect-link active" if name == active_name else "inspect-link"
        href = "/inspect?" + urlencode({"name": name})
        inspect_links.append(f'<a class="{cls}" href="{href}">{_esc(name)}</a>')

    inspected_card = ""
    if ui.inspected is not None:
        iname, idata = ui.inspected
        inspected_card = (
            f'<div style="margin-top:12px">'
            f'<div class="muted" style="margin-bottom:6px">Inspect({_esc(iname)})</div>'
            f'{render_uypo_value(idata, registry=registry)}</div>'
        )

    construction_panel = ""
    if "Construction" in view:
        construction_panel = (
            '<section class="panel"><h2>Construction Facts</h2>'
            f'{render_uypo_value(view["Construction"], registry=registry)}</section>'
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{world_title} &bull; Uypocessor</title>
<style>{_CSS}</style>
</head>
<body>
<header>
  <div>
    <h1>{world_title}</h1>
    <p class="goal">{goal}</p>
  </div>
  <div class="header-meta">
    <span class="pill {status_cls}">Status: {_esc(status)}</span>
    <span class="badge">Rev {_esc(snapshot.get("revision", 0))}</span>
    {undo_btn}
  </div>
</header>
<main>
  <div>
    <section class="panel">
      <h2>Scene</h2>
      <p class="scene-text">{scene}</p>
    </section>
    <section class="panel">
      <h2>Moves</h2>
      {actions_html}
      <form class="cmd-form" method="post" action="/play">
        <input type="text" name="command" placeholder="Type a move (e.g. look, help, go barn)..." autocomplete="off">
        <button class="primary" type="submit">Play</button>
        <button type="submit" formaction="/preview">Preview</button>
      </form>
    </section>
    {preview_html}
    {build_html}
    <section class="panel">
      <h2>Turn Log</h2>
      {log_html}
    </section>
  </div>
  <div>
    {_render_map_panel(snapshot)}
    <section class="panel">
      <h2>World State</h2>
      {render_uypo_value(view.get("State"), registry=registry)}
    </section>
    {construction_panel}
    <section class="panel">
      <h2>Inspect Objects</h2>
      <div class="pill-row">{"".join(inspect_links) or '<span class="muted">None</span>'}</div>
      {inspected_card}
    </section>
  </div>
</main>
</body>
</html>"""


# ----------------------------------------------------------------------
# Local HTTP Server Wrapper
# ----------------------------------------------------------------------


class WebPlayerApp:
    """Thread-safe controller backing both HTML routes and JSON API endpoints."""

    def __init__(
        self,
        session: ManifestSession,
        *,
        registry: dict[str, HtmlRenderer] | None = None,
    ):
        self.session = session
        self.registry = registry
        self.ui = PlayerUIState()
        self.lock = threading.Lock()

    def get_snapshot(self) -> dict[str, Any]:
        with self.lock:
            return self.session.world_snapshot()

    def render_index(self) -> str:
        with self.lock:
            snap = self.session.world_snapshot()
            return render_world_page(snap, self.ui, registry=self.registry)

    def handle_play(self, command: str) -> tuple[bool, str]:
        with self.lock:
            cleaned = command.strip()
            if not cleaned:
                return False, "Enter a move."
            self.ui.last_preview = None
            try:
                out = self.session.play(cleaned)
                self.ui.add_log("play", cleaned, str(out))
                return True, str(out)
            except ValueError as exc:
                self.ui.add_log("error", cleaned, str(exc))
                return False, str(exc)

    def handle_preview(self, command: str) -> tuple[bool, Any]:
        with self.lock:
            cleaned = command.strip()
            if not cleaned:
                return False, "Enter a move to preview."
            try:
                decision = self.session.preview(cleaned)
                self.ui.last_preview = (cleaned, decision)
                verdict = "Allowed" if decision.get("Allowed") else "Blocked"
                self.ui.add_log("preview", f"/preview {cleaned}", verdict, detail=decision)
                return True, decision
            except ValueError as exc:
                self.ui.add_log("error", f"/preview {cleaned}", str(exc))
                return False, str(exc)

    def handle_undo(self) -> tuple[bool, Any]:
        with self.lock:
            self.ui.last_preview = None
            try:
                info = self.session.undo()
                self.ui.add_log("info", "/undo", f"Rolled back revision {info['undone_revision']}.")
                return True, info
            except ValueError as exc:
                self.ui.add_log("error", "/undo", str(exc))
                return False, str(exc)

    def handle_inspect(self, name: str) -> tuple[bool, Any]:
        with self.lock:
            try:
                data = self.session.inspect_object(name.strip())
                self.ui.inspected = (name.strip(), data)
                return True, data
            except ValueError as exc:
                self.ui.add_log("error", f"Inspect({name})", str(exc))
                return False, str(exc)

    def handle_build(self, text: str) -> tuple[bool, Any]:
        with self.lock:
            try:
                step = self.session.build_step(text)
                if step["status"] == "clarify":
                    self.ui.add_log("preview", f"/build {text}", f"Clarification: {step['question']}")
                else:
                    self.ui.add_log("build", f"/build {text}", str(step["result"]))
                return True, step
            except ValueError as exc:
                self.ui.add_log("error", f"/build {text}", str(exc))
                return False, str(exc)

    def handle_build_cancel(self) -> None:
        with self.lock:
            self.session.cancel_build()
            self.ui.add_log("info", "/build cancel", "Construction cancelled.")


def make_handler(app: WebPlayerApp) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_html(self, body: str, status: int = HTTPStatus.OK) -> None:
            encoded = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
            encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def _redirect(self, location: str = "/") -> None:
            self.send_response(HTTPStatus.SEE_OTHER)
            self.send_header("Location", location)
            self.end_headers()

        def _read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length") or "0")
            if length > 262_144:
                raise ValueError("Request body too large.")
            return self.rfile.read(length) if length > 0 else b""

        def _read_form_or_json(self) -> dict[str, Any]:
            raw = self._read_body().decode("utf-8", errors="replace")
            ctype = (self.headers.get("Content-Type") or "").lower()
            if "application/json" in ctype:
                parsed = json.loads(raw) if raw.strip() else {}
                return parsed if isinstance(parsed, dict) else {}
            form = parse_qs(raw, keep_blank_values=True)
            return {k: v[0] for k, v in form.items()}

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            if parsed.path == "/":
                self._send_html(app.render_index())
            elif parsed.path == "/inspect":
                name = (qs.get("name") or [""])[0]
                app.handle_inspect(name)
                self._send_html(app.render_index())
            elif parsed.path == "/api/state":
                self._send_json(app.get_snapshot())
            elif parsed.path == "/api/inspect":
                name = (qs.get("name") or [""])[0]
                ok, data = app.handle_inspect(name)
                self._send_json({"ok": ok, "data": data}, HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST)
            else:
                self._send_html("<h1>Not Found</h1>", HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            try:
                data = self._read_form_or_json()
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if parsed.path == "/play":
                app.handle_play(str(data.get("command", "")))
                self._redirect("/")
            elif parsed.path == "/preview":
                app.handle_preview(str(data.get("command", "")))
                self._redirect("/")
            elif parsed.path == "/undo":
                app.handle_undo()
                self._redirect("/")
            elif parsed.path == "/build":
                app.handle_build(str(data.get("text", "")))
                self._redirect("/")
            elif parsed.path == "/build/cancel":
                app.handle_build_cancel()
                self._redirect("/")
            elif parsed.path == "/api/play":
                ok, out = app.handle_play(str(data.get("command", "")))
                self._send_json(
                    {"ok": ok, "result": out, "snapshot": app.get_snapshot()},
                    HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST,
                )
            elif parsed.path == "/api/preview":
                ok, out = app.handle_preview(str(data.get("command", "")))
                self._send_json({"ok": ok, "decision": out}, HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST)
            elif parsed.path == "/api/undo":
                ok, out = app.handle_undo()
                self._send_json(
                    {"ok": ok, "result": out, "snapshot": app.get_snapshot()},
                    HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST,
                )
            else:
                self._send_json({"ok": False, "error": "Not found"}, HTTPStatus.NOT_FOUND)

    return Handler


def create_server(
    app: WebPlayerApp,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(app))


# ----------------------------------------------------------------------
# Second UI Option: Uyportal Uypocessor Studio & Live Observatory
# ----------------------------------------------------------------------


def resolve_uyportal_dir(explicit: Path | str | None = None) -> Path | None:
    """Locate the sibling Uyportal inner package directory (containing portal/server.py)."""
    pkg_home = Path(__file__).resolve().parents[1]
    candidates: list[Path] = []
    if explicit is not None and str(explicit).strip():
        p = Path(explicit).expanduser().resolve()
        candidates.extend([p, p / "uyportal"])
    env_dir = os.environ.get("UYPORTAL_DIR", "").strip()
    if env_dir:
        p = Path(env_dir).expanduser().resolve()
        candidates.extend([p, p / "uyportal"])

    for base in (pkg_home.parent, pkg_home):
        candidates.extend([
            (base / "Uyportal" / "uyportal").resolve(),
            (base / "uyportal").resolve(),
            (base / "Uyportal").resolve(),
        ])

    seen: set[Path] = set()
    for cand in candidates:
        if cand in seen:
            continue
        seen.add(cand)
        if (cand / "portal" / "server.py").is_file():
            return cand
    return None


def create_uyportal_app(
    *,
    uyportal_dir: Path | str | None = None,
    home_dir: Path | str | None = None,
    target: Path | str | None = None,
    workspace: Path | str | None = None,
    kernel_name: str | None = None,
    provider_name: str | None = None,
    model: str | None = None,
    offline: bool = False,
) -> Any:
    """Build the FastAPI ASGI app for Uyportal's Uypocessor Studio mode."""
    missing = [pkg for pkg in ("fastapi", "uvicorn") if importlib.util.find_spec(pkg) is None]
    if missing:
        raise RuntimeError(
            f"Uyportal web UI requires: {', '.join(missing)}. "
            f"Install with: pip install {' '.join(missing)}"
        )
    portal_root = resolve_uyportal_dir(uyportal_dir)
    if portal_root is None:
        raise RuntimeError(
            "Could not locate Uyportal (expected sibling Uyportal/uyportal/portal/server.py). "
            "Pass --uyportal-dir PATH or set UYPORTAL_DIR."
        )

    portal_str = str(portal_root)
    if portal_str not in sys.path:
        sys.path.insert(0, portal_str)

    from portal.server import PortalConfig, create_app  # type: ignore[import-not-found]

    resolved_home = Path(home_dir).expanduser().resolve() if home_dir else Path(__file__).resolve().parents[1]
    resolved_ws = Path(workspace).expanduser().resolve() if workspace else None

    target_arg: str | Path | None = None
    if target is not None and str(target).strip():
        cand = Path(target).expanduser()
        target_arg = cand.resolve() if cand.exists() else str(target).strip()

    cfg = PortalConfig(
        model=model or "ornith-1.5:9b",
        offline=bool(offline or (provider_name or "").strip().lower() == "none"),
        uypocessor_home=resolved_home,
        uypocessor_target=target_arg,
        uypocessor_kernel=kernel_name,
        uypocessor_workspace=resolved_ws,
        uypocessor_provider=provider_name,
        uypocessor_only=True,
    )
    return create_app(cfg)


def _open_browser_when_ready(host: str, port: int, *, timeout_sec: float = 15.0) -> None:
    connect_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    url = f"http://{connect_host}:{port}/"
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((connect_host, port), timeout=0.5):
                webbrowser.open(url)
                return
        except OSError:
            time.sleep(0.25)


def run_uyportal_ui(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = False,
    uyportal_dir: Path | str | None = None,
    home_dir: Path | str | None = None,
    target: Path | str | None = None,
    workspace: Path | str | None = None,
    kernel_name: str | None = None,
    provider_name: str | None = None,
    model: str | None = None,
    offline: bool = False,
) -> int:
    """Launch Uyportal's Uypocessor Studio webpage via Uvicorn."""
    app = create_uyportal_app(
        uyportal_dir=uyportal_dir,
        home_dir=home_dir,
        target=target,
        workspace=workspace,
        kernel_name=kernel_name,
        provider_name=provider_name,
        model=model,
        offline=offline,
    )
    import uvicorn  # type: ignore[import-not-found]

    display_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    print(f"Uypocessor (Uyportal Observatory UI) running at http://{display_host}:{port}/")
    print("Press Ctrl+C to stop.")
    if open_browser:
        threading.Thread(
            target=_open_browser_when_ready,
            args=(host, port),
            daemon=True,
        ).start()
    uvicorn.run(app, host=host, port=port, reload=False, log_level="info")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run Uypocessor or a Uypocode manifest world in your browser."
    )
    parser.add_argument(
        "world",
        nargs="?",
        help="Path to World_Manifest.json, app_manifest.json, a .uypo file, or a Uypo id",
    )
    parser.add_argument(
        "--ui",
        choices=("classic", "uyportal"),
        default="classic",
        help="Web UI backend: 'classic' (zero-dep manifest player) or 'uyportal' (full Uypocessor Observatory).",
    )
    parser.add_argument(
        "--uyportal",
        action="store_true",
        help="Shortcut for --ui uyportal (launch Uyportal's Uypocessor Studio & Live Observatory).",
    )
    parser.add_argument(
        "--uyportal-dir",
        type=Path,
        help="Explicit path to the Uyportal repository (or inner uyportal/ directory).",
    )
    parser.add_argument(
        "--home",
        type=Path,
        help="Uypocessor kernel home directory (used with --ui uyportal).",
    )
    parser.add_argument(
        "--kernel",
        help="Initial kernel profile for --ui uyportal (e.g. general, strict, world, builder, inquiry).",
    )
    parser.add_argument(
        "--provider",
        help="LLM provider override for --ui uyportal (ollama, openai, gemini, anthropic, none).",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Run deterministically without Ollama (for --ui uyportal).",
    )
    parser.add_argument(
        "--open",
        dest="open_browser",
        action="store_true",
        help="Automatically open the browser tab once the server is listening.",
    )
    saves = parser.add_mutually_exclusive_group()
    saves.add_argument("--save", type=Path, help="Create or use a SQLite save/workspace file")
    saves.add_argument("--resume", type=Path, help="Resume an existing SQLite save/workspace file")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    parser.add_argument("--model", help="Optional LLM model (Ollama for /build or Uyportal Studio)")
    parser.add_argument("--threshold", type=float, default=0.8, help="Construction confidence threshold")
    args = parser.parse_args(argv)

    ui_mode = "uyportal" if args.uyportal else args.ui
    if not 0.0 <= args.threshold <= 1.0:
        parser.error("--threshold must be between 0.0 and 1.0.")

    save = args.resume or args.save

    if ui_mode == "uyportal":
        try:
            return run_uyportal_ui(
                host=args.host,
                port=args.port,
                open_browser=args.open_browser,
                uyportal_dir=args.uyportal_dir,
                home_dir=args.home,
                target=args.world,
                workspace=save,
                kernel_name=args.kernel,
                provider_name=args.provider,
                model=args.model,
                offline=args.offline,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"Cannot start Uyportal web UI: {exc}", file=sys.stderr)
            return 1

    if (args.world is None) == (args.resume is None):
        parser.error("Provide a world path for a new game, or --resume SAVE (or use --ui uyportal).")

    world_path = Path(args.world) if args.world is not None else None
    try:
        with open_world(world_path, save, model=args.model, threshold=args.threshold) as session:
            app = WebPlayerApp(session)
            server = create_server(app, host=args.host, port=args.port)
            actual_host, actual_port = server.server_address[:2]
            print(f"Uypocessor Web Player running at http://{actual_host}:{actual_port}/")
            print("Press Ctrl+C to stop.")
            if args.open_browser:
                threading.Thread(
                    target=_open_browser_when_ready,
                    args=(actual_host, actual_port),
                    daemon=True,
                ).start()
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                print("\nStopping web player.")
            finally:
                server.server_close()
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Cannot start web player: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
