"""Render an architecture page from a JSON page spec.

The author decides what the page says: which plates exist, the claim each one makes,
which boxes sit in which grid cell, what state each thing is in. Code does the rest:
pixel layout, text wrapping, arrow routing, the code plate (through
``code_inventory.py``), the table of contents, the tab router, and the checks that
make a page trustworthy (every link resolves, every arrow is labelled, every thing
that is not built points at a row in the build queue).

    uv run python .claude/skills/proto-design/assets/render_architecture.py \
        docs/architecture.spec.json [-o docs/architecture.html] [--check]
        [--text page.txt] [--claims claims.json]

``--text`` writes the page as a reader meets it (tab by tab, no markup), for the cold
reader. ``--claims`` writes every sentence that states an absolute or a number, with the
code its plate names, for the claim checker. Both are in ``design-views.md`` section 5.5.

The spec format is documented in ``.claude/specs/design-views.md`` section 5. Paths
inside the spec are relative to the spec file. Standard library only, so it runs
against any repo from this one. Exit status is 1 when a check fails; the page is
still written, so the failure can be looked at.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import code_inventory  # noqa: E402

STATES = {
    "built": ("p-built", "BUILT"),
    "partial": ("p-partial", "BUILT, NOT WIRED"),
    "planned": ("p-planned", "DESIGNED"),
    "gap": ("p-absent", "GAP"),
}
PILL = re.compile(r"^@(built|partial|planned|gap)(?::([\w.-]+))?(!)?(?:\|([^ ].*?))?(?:\s+(.*))?$", re.S)
STATE_TAG = {"partial": "NOT WIRED", "planned": "PLANNED", "gap": "GAP"}
AROUND = {"below": "b", "above": "t", "right": "r", "left": "l"}
# Colour says what a thing is; outline and tag say what state it is in. Never the reverse.
TONES = {
    "code": "Code: rules, routes, workers",
    "rank": "Plain-code scoring or ML",
    "model": "Calls a language model",
    "data": "Store or table",
    "ext": "Outside service",
    "person": "Person",
}
KIND_TONE = {"box": "code", "store": "data", "ext": "ext", "person": "person", "note": "none"}
TOKEN = re.compile(r"^--[a-z][\w-]*$")
TOKEN_VAL = re.compile(r"^[#\w\s.,%()'\"-]+$")

VIEW_W = 940
FILES_MAX = 24  # rows in a file table on a system page before it must roll up
MARGIN = 24
TITLE_CH = 7.0  # px per character, 12.5px semibold sans
LABEL_CH = 6.65  # 11px mono
EDGE_CH = 5.75  # 9.5px mono


class Report:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.links: list[tuple[str, str]] = []  # (where, target id)
        self.ids: dict[str, str] = {}  # id -> tab id
        self.tones: set[str] = set()  # tones drawn anywhere, for the page legend
        self.root: Path | None = None  # repo root for code/spec source paths
        self.tone_labels: dict[str, str] = dict(TONES)
        self.strict = False  # "mode": "system" pages: dashed key, source footer, tab heads

    def err(self, where: str, msg: str) -> None:
        self.errors.append(f"{where}: {msg}")

    def warn(self, where: str, msg: str) -> None:
        self.warnings.append(f"{where}: {msg}")

    def claim(self, ident: str, tab: str, where: str) -> None:
        if not re.fullmatch(r"[A-Za-z][\w.-]*", ident or ""):
            self.err(where, f"bad id {ident!r}")
        elif ident in self.ids:
            self.err(where, f"id {ident!r} is used twice")
        else:
            self.ids[ident] = tab


def esc(text: object) -> str:
    return html.escape(str(text), quote=True)


def inline(text: object, rep: Report, where: str) -> str:
    """Escape, then apply the three inline marks: `code`, **bold**, [text](#id)."""
    out = esc(text)
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    out = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", out)

    def link(m: re.Match) -> str:
        label, target = m.group(1), m.group(2)
        if target.startswith("#"):
            rep.links.append((where, target[1:]))
        elif "://" in target or target.startswith("//"):
            rep.err(where, f"external link {target!r}; the page makes no outside requests")
        return f'<a href="{target}">{label}</a>'

    return re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", link, out)


def cell(text: object, rep: Report, where: str, labels: dict, row_has_id: bool) -> str:
    m = PILL.match(str(text))
    if not m:
        return inline(text, rep, where)
    state, ref, optout, label, note = m.groups()
    css = STATES[state][0]
    out = f'<span class="pill {css}">{esc(label or labels[state])}</span>'
    if ref:
        rep.links.append((where, ref))
        out += f' <a class="dnum" href="#{esc(ref)}">{esc(ref.upper())}</a>'
    elif state != "built" and not optout and not row_has_id:
        rep.err(where, f"state {state!r} has no build-queue row; write @{state}:<row id>, or @{state}! if none applies")
    if note:
        out += f'<div class="cell-note">{inline(note, rep, where)}</div>'
    return out


# ---------------------------------------------------------------- figures

def wrap(text: str, width: float, ch: float) -> list[str]:
    limit = max(4, int(width / ch))
    lines: list[str] = []
    for para in str(text).split("\n"):
        cur = ""
        for word in para.split():
            if cur and len(cur) + 1 + len(word) > limit:
                lines.append(cur)
                cur = word
            else:
                cur = f"{cur} {word}".strip()
        lines.append(cur)
    return lines or [""]


class Node:
    def __init__(self, spec: dict) -> None:
        self.id = spec["id"]
        self.c = float(spec.get("c", 0))
        self.r = int(spec.get("r", 0))
        self.w = float(spec.get("w", 1))
        self.h = int(spec.get("h", 1))
        self.title = spec.get("title", self.id)
        self.lines = spec.get("lines", [])
        self.state = spec.get("state", "none")
        self.kind = spec.get("kind", "box")
        self.tone = spec.get("tone") or KIND_TONE.get(self.kind, "code")
        self.link = spec.get("link")
        self.x0 = self.y0 = self.x1 = self.y1 = 0.0
        self.t_lines: list[str] = []
        self.l_lines: list[str] = []
        self.need = 0.0

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2


def overlap(a0: float, a1: float, b0: float, b1: float) -> tuple[float, float]:
    return max(a0, b0), min(a1, b1)


def seg_hits(p: tuple, q: tuple, n: Node, pad: float = -3) -> bool:
    x0, x1 = sorted((p[0], q[0]))
    y0, y1 = sorted((p[1], q[1]))
    return x0 < n.x1 + pad and x1 > n.x0 - pad and y0 < n.y1 + pad and y1 > n.y0 - pad


def boxes_hit(a: tuple, b: tuple) -> bool:
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


NORMAL = {"l": (-1, 0), "r": (1, 0), "t": (0, -1), "b": (0, 1)}


def rounded_path(pts: list[tuple[float, float]], radius: float = 6) -> str:
    """An orthogonal route with its corners rounded."""
    out = [f"M{pts[0][0]:.1f},{pts[0][1]:.1f}"]
    for k in range(1, len(pts) - 1):
        (ax, ay), (bx, by), (cx, cy) = pts[k - 1], pts[k], pts[k + 1]
        la, lc = abs(bx - ax) + abs(by - ay), abs(cx - bx) + abs(cy - by)
        r = min(radius, la / 2, lc / 2)
        ux, uy = ((bx - ax) / la, (by - ay) / la) if la else (0, 0)
        vx, vy = ((cx - bx) / lc, (cy - by) / lc) if lc else (0, 0)
        out.append(f"L{bx - ux * r:.1f},{by - uy * r:.1f} Q{bx:.1f},{by:.1f} {bx + vx * r:.1f},{by + vy * r:.1f}")
    out.append(f"L{pts[-1][0]:.1f},{pts[-1][1]:.1f}")
    return " ".join(out)


def curve_path(p: tuple, q: tuple, fs: str, ts: str) -> str:
    """A cubic that leaves and enters along the port normals."""
    k = max(30.0, (abs(q[0] - p[0]) + abs(q[1] - p[1])) / 2.5)
    a, b = NORMAL[fs], NORMAL[ts]
    return (f"M{p[0]:.1f},{p[1]:.1f} C{p[0] + a[0] * k:.1f},{p[1] + a[1] * k:.1f} "
            f"{q[0] + b[0] * k:.1f},{q[1] + b[1] * k:.1f} {q[0]:.1f},{q[1]:.1f}")


class Figure:
    def __init__(self, spec: dict, uid: str, rep: Report, where: str) -> None:
        self.spec, self.uid, self.rep, self.where = spec, uid, rep, where
        self.cols = int(spec.get("cols", 4))
        self.gap = float(spec.get("gap", 64))
        self.rowgap = float(spec.get("rowgap", 46))
        self.colw = (VIEW_W - 2 * MARGIN - self.gap * (self.cols - 1)) / self.cols
        self.nodes = [Node(n) for n in spec.get("nodes", [])]
        self.by_id = {n.id: n for n in self.nodes}
        if len(self.by_id) != len(self.nodes):
            rep.err(where, "two nodes share an id")
        for n in self.nodes:
            if n.kind == "note":
                continue
            if n.tone not in rep.tone_labels:
                rep.err(where, f"node {n.id!r} has tone {n.tone!r}; use one of {', '.join(rep.tone_labels)}")
            else:
                rep.tones.add(n.tone)
        self.extra_h = 0.0
        # An edge sent around the top needs room above the first row, as one sent below gets
        # room under the last (extra_h).
        self.top_pad = 34.0 if any(e.get("around") == "above" for e in spec.get("edges", [])) else 0.0
        self.bands = spec.get("bands", [])
        self.height = 0.0
        self.layout()

    def col_x(self, c: float) -> float:
        return MARGIN + c * (self.colw + self.gap)

    def layout(self) -> None:
        for n in self.nodes:
            n.x0 = self.col_x(n.c)
            n.x1 = n.x0 + n.w * self.colw + (n.w - 1) * self.gap
            if n.x1 > VIEW_W - MARGIN + 1 or n.x0 < MARGIN - 1:
                self.rep.err(self.where, f"node {n.id!r} runs off the grid (c={n.c}, w={n.w}, cols={self.cols})")
            inner = n.x1 - n.x0 - 20
            n.t_lines = wrap(n.title, inner, TITLE_CH)
            n.l_lines = [ln for raw in n.lines for ln in wrap(raw, inner, LABEL_CH)]
            for ln in n.t_lines + n.l_lines:
                ch = TITLE_CH if ln in n.t_lines else LABEL_CH
                if len(ln) * ch > inner + 6:
                    self.rep.warn(self.where, f"node {n.id!r}: {ln!r} is wider than its box")
            n.need = 22 + 16 * len(n.t_lines) + 14 * len(n.l_lines) + (3 if n.l_lines else 0)
            if n.kind == "store":
                n.need += 10
        rows = max((n.r + n.h for n in self.nodes), default=1)
        rowh = [48.0] * rows
        for n in self.nodes:
            if n.h == 1:
                rowh[n.r] = max(rowh[n.r], n.need)
        # band nesting: a band that contains another is drawn one step further out
        for b in self.bands:
            b["_lvl"] = 0
        for a in self.bands:
            for b in self.bands:
                if a is not b and a["c0"] <= b["c0"] and a["c1"] >= b["c1"] and a["r0"] <= b["r0"] and a["r1"] >= b["r1"]:
                    a["_lvl"] = max(a["_lvl"], b["_lvl"] + 1)
        top_extra = [0.0] * (rows + 1)
        bot_extra = [0.0] * (rows + 1)
        for b in self.bands:
            if b["r1"] >= rows or b["r0"] < 0:
                self.rep.err(self.where, f"band {b.get('label')!r} names a row that has no node")
                continue
            top_extra[b["r0"]] = max(top_extra[b["r0"]], 24 + 20 * b["_lvl"])
            bot_extra[b["r1"] + 1] = max(bot_extra[b["r1"] + 1], 12 + 10 * b["_lvl"])
        ytop = []
        y = 10.0 + self.top_pad
        for r in range(rows):
            y += top_extra[r] + (bot_extra[r] if r else 0) + (self.rowgap if r else 0)
            ytop.append(y)
            y += rowh[r]
        # a node spanning rows may need more room than the rows give it
        for n in self.nodes:
            if n.h > 1:
                have = ytop[n.r + n.h - 1] + rowh[n.r + n.h - 1] - ytop[n.r]
                if n.need > have:
                    rowh[n.r + n.h - 1] += n.need - have
                    for r in range(n.r + n.h, rows):
                        ytop[r] += n.need - have
        self.height = ytop[-1] + rowh[-1] + bot_extra[rows] + 14 if rows else 60
        for n in self.nodes:
            n.y0 = ytop[n.r]
            n.y1 = ytop[n.r + n.h - 1] + rowh[n.r + n.h - 1]
        for b in self.bands:
            if b["r1"] >= rows:
                continue
            pad = 12 + 12 * b["_lvl"]
            b["_box"] = (
                self.col_x(b["c0"]) - pad,
                ytop[b["r0"]] - 24 - 20 * b["_lvl"],
                self.col_x(b["c1"]) + self.colw + pad,
                ytop[b["r1"]] + rowh[b["r1"]] + 12 + 10 * b["_lvl"],
            )
        for i, a in enumerate(self.nodes):
            for b in self.nodes[i + 1:]:
                if a.x0 < b.x1 and a.x1 > b.x0 and a.y0 < b.y1 and a.y1 > b.y0:
                    self.rep.err(self.where, f"nodes {a.id!r} and {b.id!r} overlap")

    # ---- edges

    def sides(self, s: Node, t: Node, e: dict) -> tuple[str, str]:
        if e.get("around"):
            side = AROUND.get(e["around"])
            if not side:
                self.rep.err(self.where, f"edge {s.id} -> {t.id}: around must be one of {', '.join(AROUND)}")
            else:
                return side, side
        ylo, yhi = overlap(s.y0, s.y1, t.y0, t.y1)
        if t.x0 >= s.x1 and yhi > ylo:
            auto = ("r", "l")
        elif t.x1 <= s.x0 and yhi > ylo:
            auto = ("l", "r")
        elif t.y0 >= s.y1:
            auto = ("b", "t")
        elif t.y1 <= s.y0:
            auto = ("t", "b")
        else:
            auto = ("r", "l")
        return e.get("fs", auto[0]), e.get("ts", auto[1])

    def edges(self) -> list[dict]:
        out = []
        for i, e in enumerate(self.spec.get("edges", [])):
            s, t = self.by_id.get(e.get("from")), self.by_id.get(e.get("to"))
            if not s or not t:
                self.rep.err(self.where, f"edge {e.get('from')!r} -> {e.get('to')!r} names an unknown node")
                continue
            if not e.get("label"):
                self.rep.err(self.where, f"edge {s.id} -> {t.id} has no label")
            fs, ts = self.sides(s, t, e)
            out.append({"e": e, "s": s, "t": t, "fs": fs, "ts": ts, "i": i})
        ports: dict[tuple[str, str], list[tuple[float, dict, str]]] = {}
        for d in out:
            for end, node, side, other in (("a", d["s"], d["fs"], d["t"]), ("b", d["t"], d["ts"], d["s"])):
                key = other.cx if side in "tb" else other.cy
                ports.setdefault((node.id, side), []).append((key, d, end))
        for (nid, side), items in ports.items():
            node = self.by_id[nid]
            items.sort(key=lambda it: (it[0], it[1]["i"]))
            lo, hi = (node.x0, node.x1) if side in "tb" else (node.y0, node.y1)
            for k, (_, d, end) in enumerate(items):
                d[end] = lo + (hi - lo) * (k + 1) / (len(items) + 1)
                d[end + "n"] = len(items)
        facing = {("r", "l"), ("l", "r"), ("b", "t"), ("t", "b")}
        for d in out:
            if (d["fs"], d["ts"]) not in facing:
                continue
            s, t = d["s"], d["t"]
            rs = (s.x0, s.x1) if d["fs"] in "tb" else (s.y0, s.y1)
            rt = (t.x0, t.x1) if d["ts"] in "tb" else (t.y0, t.y1)
            lo, hi = overlap(*rs, *rt)
            if d["an"] == 1 and d["bn"] == 1:
                if hi - lo > 16:
                    d["a"] = d["b"] = (lo + hi) / 2
            elif d["an"] == 1 and rt[0] + 8 <= d["a"] <= rt[1] - 8:
                d["b"] = d["a"]
            elif d["bn"] == 1 and rs[0] + 8 <= d["b"] <= rs[1] - 8:
                d["a"] = d["b"]
        mids: dict[tuple[str, int], list[dict]] = {}
        for d in out:
            s, t = d["s"], d["t"]
            p = self.port(s, d["fs"], d["a"])
            q = self.port(t, d["ts"], d["b"])
            sh, th = d["fs"] in "lr", d["ts"] in "lr"
            frac = float(d["e"].get("mid", 0.5))
            d["p"], d["q"] = p, q
            if sh == th:
                axis = 0 if sh else 1
                if d["fs"] != d["ts"]:
                    m = p[axis] + (q[axis] - p[axis]) * frac
                elif d["e"].get("around"):
                    # go outside every node and every band box (its label sits on the top edge),
                    # not just the two ends
                    boxes = [(n.x0, n.y0, n.x1, n.y1) for n in self.nodes if n.kind != "note"]
                    boxes += [b["_box"] for b in self.bands if "_box" in b]
                    if d["fs"] == "b":
                        m = max(bx[3] for bx in boxes) + 22
                    elif d["fs"] == "t":
                        m = min(bx[1] for bx in boxes) - 14
                    elif d["fs"] == "r":
                        m = max(bx[2] for bx in boxes) + 22
                    else:
                        m = min(bx[0] for bx in boxes) - 22
                else:
                    far = max(p[axis], q[axis]) + 26 if d["fs"] in "rb" else min(p[axis], q[axis]) - 26
                    m = far
                d["m"], d["axis"] = m, axis
                if abs(p[1 - axis] - q[1 - axis]) > 0.5:
                    mids.setdefault((str(axis), round(m / 4)), []).append(d)
            else:
                d["m"] = None
        for group in mids.values():
            group.sort(key=lambda d: d["p"][1 - d["axis"]])
            for k, d in enumerate(group):
                d["m"] += (k - (len(group) - 1) / 2) * 9
        for d in out:
            if d["e"].get("around") and d["m"] is not None:
                if d["fs"] == "b":
                    self.extra_h = max(self.extra_h, d["m"] + 26 - self.height)
                elif d["fs"] == "t" and d["m"] < 4:
                    self.rep.warn(self.where, f"edge {d['s'].id} -> {d['t'].id} goes around the top and leaves the figure")
                elif d["fs"] in "lr" and not (4 < d["m"] < VIEW_W - 4):
                    self.rep.warn(self.where, f"edge {d['s'].id} -> {d['t'].id} goes around the side and leaves the figure; "
                                              "leave a free column on that side")
        for d in out:
            p, q = d["p"], d["q"]
            if d["m"] is None:
                pts = [p, (q[0], p[1]) if d["fs"] in "lr" else (p[0], q[1]), q]
            elif d["axis"] == 0:
                pts = [p, (d["m"], p[1]), (d["m"], q[1]), q]
            else:
                pts = [p, (p[0], d["m"]), (q[0], d["m"]), q]
            clean = [pts[0]]
            for pt in pts[1:]:
                if abs(pt[0] - clean[-1][0]) > 0.5 or abs(pt[1] - clean[-1][1]) > 0.5:
                    clean.append(pt)
            k = 1
            while k < len(clean) - 1:  # drop the middle point of a straight run
                (ax, ay), (bx, by), (cx, cy) = clean[k - 1], clean[k], clean[k + 1]
                if (abs(ax - bx) < 0.5 and abs(bx - cx) < 0.5) or (abs(ay - by) < 0.5 and abs(by - cy) < 0.5):
                    del clean[k]
                else:
                    k += 1
            d["pts"] = clean
            hit = {n.id for a, b in zip(clean, clean[1:]) for n in self.nodes
                   if n is not d["s"] and n is not d["t"] and n.kind != "note" and seg_hits(a, b, n)}
            for nid in sorted(hit):
                self.rep.warn(self.where, f"edge {d['s'].id} -> {d['t'].id} crosses node {nid!r}; "
                                          "move a node or set fs/ts on the edge")
        return out

    @staticmethod
    def port(n: Node, side: str, at: float) -> tuple[float, float]:
        return {"l": (n.x0, at), "r": (n.x1, at), "t": (at, n.y0), "b": (at, n.y1)}[side]

    def place_labels(self, edges: list[dict]) -> None:
        placed: list[tuple] = []
        node_boxes = [(n.x0 - 2, n.y0 - 2, n.x1 + 2, n.y1 + 2) for n in self.nodes if n.kind != "note"]
        for d in edges:
            label = d["e"].get("label", "")
            if not label:
                continue
            segs = list(zip(d["pts"], d["pts"][1:]))
            order = sorted(range(len(segs)), key=lambda k: -(abs(segs[k][0][0] - segs[k][1][0]) + abs(segs[k][0][1] - segs[k][1][1])))
            if "labelAt" in d["e"]:
                order = [min(int(d["e"]["labelAt"]), len(segs) - 1)]
            cands = []
            for k in order:
                (ax, ay), (bx, by) = segs[k]
                length = abs(ax - bx) + abs(ay - by)
                if abs(ay - by) < 0.5:  # horizontal
                    lines = wrap(label, max(length - 10, 54), EDGE_CH)
                    w = max(len(ln) for ln in lines) * EDGE_CH
                    mx = (ax + bx) / 2
                    hgt = 11 * len(lines)
                    cands.append(("middle", mx, ay - 5 - hgt + 9, lines, (mx - w / 2, ay - 5 - hgt, mx + w / 2, ay - 3)))
                    cands.append(("middle", mx, ay + 13, lines, (mx - w / 2, ay + 4, mx + w / 2, ay + 6 + hgt)))
                else:
                    lines = wrap(label, 150, EDGE_CH)
                    w = max(len(ln) for ln in lines) * EDGE_CH
                    my = (ay + by) / 2
                    hgt = 11 * len(lines)
                    top = my - hgt / 2
                    cands.append(("start", ax + 6, top + 9, lines, (ax + 4, top, ax + 8 + w, top + hgt)))
                    cands.append(("end", ax - 6, top + 9, lines, (ax - 8 - w, top, ax - 4, top + hgt)))
            pick = None
            for cnd in cands:
                box = cnd[4]
                if box[0] < 2 or box[2] > VIEW_W - 2:
                    continue
                if any(boxes_hit(box, nb) for nb in node_boxes) or any(boxes_hit(box, pb) for pb in placed):
                    continue
                pick = cnd
                break
            if pick is None:
                pick = cands[0]
                self.rep.warn(self.where, f"label {label!r} on {d['s'].id} -> {d['t'].id} overlaps something; "
                                          "widen gap/rowgap or shorten the label")
            placed.append(pick[4])
            d["label"] = pick

    # ---- output

    def node_svg(self, n: Node) -> str:
        w, h = n.x1 - n.x0, n.y1 - n.y0
        state = n.state if n.state in STATES else "none"
        cls = f"n n-{state} k-{n.kind} t-{n.tone}"
        parts = []
        if n.kind == "note":
            pass
        elif n.kind == "store":
            e = 7
            parts.append(
                f'<path class="shape" d="M{n.x0:.1f},{n.y0 + e:.1f} a{w / 2:.1f},{e} 0 0 1 {w:.1f},0 v{h - 2 * e:.1f} '
                f'a{w / 2:.1f},{e} 0 0 1 {-w:.1f},0 z"/>'
                f'<path class="shape lid" d="M{n.x0:.1f},{n.y0 + e:.1f} a{w / 2:.1f},{e} 0 0 0 {w:.1f},0"/>'
            )
        else:
            rx = h / 2 if n.kind == "person" else 8
            parts.append(f'<rect class="shape" x="{n.x0:.1f}" y="{n.y0:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{min(rx, 26):.1f}"/>')
        if state == "partial" and n.kind not in ("note", "person"):
            top = n.y0 + (7 if n.kind == "store" else 0)
            bot = n.y1 - (7 if n.kind == "store" else 0)
            parts.append(f'<path class="bar" d="M{n.x0 + 1.5:.1f},{top + 6:.1f} V{bot - 6:.1f}"/>')
        block =16 * len(n.t_lines) + 14 * len(n.l_lines) + (3 if n.l_lines else 0)
        y = n.y0 + (h - block) / 2 + 12 + (4 if n.kind == "store" else 0)
        for ln in n.t_lines:
            parts.append(f'<text class="svg-title" x="{n.cx:.1f}" y="{y:.1f}" text-anchor="middle">{esc(ln)}</text>')
            y += 16
        y += 1 if n.l_lines else 0
        for ln in n.l_lines:
            parts.append(f'<text class="svg-label" x="{n.cx:.1f}" y="{y:.1f}" text-anchor="middle">{esc(ln)}</text>')
            y += 14
        tag = STATE_TAG.get(state)
        if tag and n.kind != "note":
            tw = len(tag) * 5.6 + 12
            tx = n.x1 - tw - 8
            parts.append(f'<g class="tag"><rect x="{tx:.1f}" y="{n.y0 - 7:.1f}" width="{tw:.1f}" height="14" rx="3"/>'
                         f'<text x="{tx + tw / 2:.1f}" y="{n.y0 + 3:.1f}" text-anchor="middle">{tag}</text></g>')
        body = "".join(parts)
        if n.link:
            self.rep.links.append((self.where, n.link))
            body = f'<a href="#{esc(n.link)}">{body}</a>'
        return f'<g class="{cls}">{body}</g>'

    def chips(self) -> str:
        """The key above a figure: only what this figure draws."""
        solid = [n for n in self.nodes if n.kind != "note"]
        out = []
        for tone in self.rep.tone_labels:
            used = [n for n in solid if n.tone == tone]
            if used:
                shape = "store" if all(n.kind == "store" for n in used) else "person" if all(n.kind == "person" for n in used) else "box"
                out.append(f'<span class="chip t-{tone}"><i class="sw sw-{shape}"></i>{esc(self.rep.tone_labels[tone])}</span>')
        for state in ("partial", "planned", "gap"):
            if any(n.state == state for n in solid):
                out.append(f'<span class="chip s-{state}"><i class="sw"></i>{esc(STATE_TAG[state].capitalize())}</span>')
        dashed = self.spec.get("dashed")
        if dashed and any(e.get("dashed") for e in self.spec.get("edges", [])):
            out.append(f'<span class="chip c-dash"><i class="ln"></i>{inline(dashed, self.rep, self.where)}</span>')
        elif self.rep.strict and any(e.get("dashed") for e in self.spec.get("edges", [])):
            self.rep.warn(self.where, "figure has dashed edges but no `dashed` key saying what a dashed arrow means")
        return f'<div class="chips" aria-hidden="true">{"".join(out)}</div>' if len(out) > 1 else ""

    def svg(self) -> str:
        edges = self.edges()
        self.place_labels(edges)
        aria = self.spec.get("aria")
        if not aria:
            self.rep.err(self.where, "figure has no aria text (say in one sentence what it shows)")
        mid = f"ah-{self.uid}"
        out = [
            f'<svg viewBox="0 0 {VIEW_W} {self.height + max(0.0, self.extra_h):.0f}" role="img" aria-label="{esc(aria or "")}">',
            f'<defs><marker id="{mid}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
            'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="currentColor"/></marker></defs>',
        ]
        band_labels = []
        for b in sorted(self.bands, key=lambda b: -b.get("_lvl", 0)):
            if "_box" not in b:
                continue
            x0, y0, x1, y1 = b["_box"]
            bcls = "band"
            if b.get("tone"):
                if b["tone"] not in self.rep.tone_labels:
                    self.rep.err(self.where, f"band {b.get('label')!r} has unknown tone {b['tone']!r}")
                bcls += f" t-{b['tone']}"
            if b.get("style") == "solid":
                bcls += " b-solid"
            out.append(f'<g class="{bcls}"><rect x="{x0:.1f}" y="{y0:.1f}" width="{x1 - x0:.1f}" height="{y1 - y0:.1f}" rx="10"/></g>')
            # the label is drawn after the edges, with a halo, so an edge passes under it, not through it
            band_labels.append(
                f'<g class="{bcls}"><text class="svg-band" x="{x0 + 11:.1f}" y="{y0 + 15:.1f}">{esc(str(b.get("label", "")).upper())}</text></g>'
            )
        for d in edges:
            if d["e"].get("curve"):
                path = curve_path(d["p"], d["q"], d["fs"], d["ts"])
            else:
                path = rounded_path(d["pts"])
            dash = ' stroke-dasharray="4 3"' if d["e"].get("dashed") else ""
            start = f' marker-start="url(#{mid})"' if d["e"].get("both") else ""
            out.append(f'<path class="edge" d="{path}"{dash}{start} marker-end="url(#{mid})"/>')
        out += band_labels
        for n in self.nodes:
            out.append(self.node_svg(n))
        for d in edges:
            if "label" not in d:
                continue
            anchor, x, y, lines, _ = d["label"]
            spans = "".join(f'<tspan x="{x:.1f}" dy="{0 if k == 0 else 11}">{esc(ln)}</tspan>' for k, ln in enumerate(lines))
            out.append(f'<text class="svg-edge" x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}">{spans}</text>')
        out.append("</svg>")
        return "\n".join(out)


# ---------------------------------------------------------------- blocks

def table_html(t: dict, rep: Report, where: str, labels: dict, tab: str) -> str:
    head = "".join(f"<th>{inline(h, rep, where)}</th>" for h in t["head"])
    body = []
    for k, row in enumerate(t["rows"]):
        rid = None
        if isinstance(row, dict):
            rid, row = row.get("id"), row["cells"]
            if rid:
                rep.claim(rid, tab, where)
        if len(row) != len(t["head"]):
            rep.err(where, f"row {k + 1} has {len(row)} cells, the head has {len(t['head'])}")
        tds = "".join(f"<td>{cell(c, rep, f'{where} row {k + 1}', labels, bool(rid))}</td>" for c in row)
        if rid and t.get("show_ids", True):
            # An id that pills and prose cite is printed on its row; a reader cannot follow
            # "Q18" to a row that does not say Q18.
            tds = tds.replace("<td>", f'<td><span class="rid">{esc(rid.upper())}</span>', 1)
        body.append(f'<tr id="{esc(rid)}">{tds}</tr>' if rid else f"<tr>{tds}</tr>")
    title = f'<p class="table-title">{inline(t["title"], rep, where)}</p>' if t.get("title") else ""
    return f'{title}<div class="table-scroll"><table><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'


def short(path: str) -> str:
    return path.rsplit("/", 1)[-1]


def inventory_html(spec: dict, base: Path, rep: Report, where: str, labels: dict) -> str:
    src = [(base / p).resolve() for p in spec["src"]]
    tests = [(base / p).resolve() for p in spec.get("tests", [])]
    for p in src + tests:
        if not p.exists():
            rep.err(where, f"inventory path not found: {p}")
            return ""
    aliases = {k: (base / v).resolve() for k, v in spec.get("alias", {}).items()}
    # Default root: the nearest directory holding every source and test path, so a page
    # never prints a path from above the repository (an absolute path names the machine).
    if spec.get("rel_to"):
        rel_to = (base / spec["rel_to"]).resolve()
    else:
        rel_to = Path(os.path.commonpath([str(p if p.is_dir() else p.parent) for p in src + tests]))
    inv = code_inventory.build(src, tests, aliases, rel_to)
    files = inv["files"]
    include = spec.get("include")
    focus = [f for f in files if not include or any(f["path"] == i or f["path"].startswith(i.rstrip("/") + "/") for i in include)]
    if include:
        for i in include:
            if not any(f["path"] == i or f["path"].startswith(i.rstrip("/") + "/") for f in files):
                rep.err(where, f"inventory include {i!r} matches no file")
    purpose = spec.get("purpose", {})
    for key in purpose:
        if not any(f["path"] == key or short(f["path"]) == key for f in files):
            rep.err(where, f"purpose given for {key!r}, which is not in the tree")
    for f in files:
        if f["path"].startswith("/"):
            rep.err(where, f"inventory path {f['path']} is outside rel_to ({rel_to}); set rel_to to a directory above it")
            return ""
    out = []
    mode = spec.get("mode", "files")
    strip = spec.get("strip")
    if strip is None:
        dirs = [f["path"].rsplit("/", 1)[0] if "/" in f["path"] else "" for f in focus]
        strip = os.path.commonpath(dirs) + "/" if dirs and all(dirs) and os.path.commonpath(dirs) else ""
    regex = any(f["reader"] == "regex" for f in focus)
    if mode in ("files", "both"):
        untested = [f for f in focus if not f["tests"]]
        lines = sum(f["lines"] for f in focus)
        layer_n = len({f["layer"] for f in focus if f["layer"] is not None})
        all_cyc = inv["cycles"]
        fpaths = {f["path"] for f in focus}
        # With a focus list, name only the cycles a focus file sits in; the tree's total
        # goes with the roll-up, where the rest of the tree is counted.
        cyc = [c for c in all_cyc if not include or any(x in fpaths for x in c)]
        head = (f"{len(focus)} focus files of {len(files)}, {lines:,} lines" if include
                else f"{len(focus)} files, {lines:,} lines, across {layer_n} import layers")
        summary = (
            f"<b>{head}{'' if cyc else ', in no import cycle' if include else ', no import cycle'}.</b> "
            + (f"{len(untested)} of them are imported by no test: "
               + ", ".join(f"<code>{esc(short(f['path']))}</code>" for f in untested[:12])
               + (f" and {len(untested) - 12} more" if len(untested) > 12 else "") + ". "
               if untested else "Every file is imported by at least one test. ")
            + ("Import cycles" + (" through these files" if include else "") + ": "
               + "; ".join("{" + ", ".join(f"<code>{esc(x[len(strip):] if strip and x.startswith(strip) else x)}</code>" for x in c[:5])
                           + (f" +{len(c) - 5}" if len(c) > 5 else "") + "}" for c in cyc[:4])
               + (f" and {len(cyc) - 4} more" if len(cyc) > 4 else "")
               + ". Each group imports itself in a ring; a file in one has no layer. " if cyc else "")
            + (f"Paths are under <code>{esc(strip)}</code>. " if strip else "")
            + "Counts, exports, layers and test links are computed from the tree by <code>code_inventory.py</code>; "
              "only the purpose column is written by hand."
            + (" TypeScript is read by regular expression, so barrel re-exports are not followed and "
               "“used by” and “tests” undercount." if regex else "")
        )
        out.append(f'<p class="inv-summary">{summary}</p>')
        rows = []
        missing = []
        for f in focus:
            why = purpose.get(f["path"]) or purpose.get(short(f["path"])) or f["doc"]
            if not why:
                missing.append(f["path"])
            ex = f["exports"]
            ex_txt = ", ".join(f"<code>{esc(x)}</code>" for x in ex[:6]) + (f" +{len(ex) - 6}" if len(ex) > 6 else "")
            tests_txt = (
                ", ".join(f"<code>{esc(short(t))}</code>" for t in f["tests"][:3])
                + (f" +{len(f['tests']) - 3}" if len(f["tests"]) > 3 else "")
                if f["tests"] else '<span class="pill p-absent">NO TEST</span>'
            )
            deps = ", ".join(esc(short(i).rsplit(".", 1)[0]) for i in f["imports"][:6]) + (
                f" +{len(f['imports']) - 6}" if len(f["imports"]) > 6 else "")
            shown = f["path"][len(strip):] if strip and f["path"].startswith(strip) else f["path"]
            folder, _, leaf = shown.rpartition("/")
            folder_html = f'<span class="inv-dir">{esc(folder)}/</span>' if folder else ""
            rows.append(
                f"<tr><td class=\"num\">{'cycle' if f['layer'] is None else f['layer']}</td>"
                f"<td>{folder_html}<code>{esc(leaf)}</code>{' <span class=\"entry\">entry</span>' if f['entry'] else ''}</td>"
                f"<td class=\"num\">{f['lines']}</td><td>{inline(why, rep, where) if why else '—'}</td>"
                f"<td>{ex_txt or '—'}</td><td>{deps or '—'}</td><td class=\"num\">{f['imported_by']}</td><td>{tests_txt}</td></tr>"
            )
        if rep.strict and len(focus) > FILES_MAX:
            rep.warn(where, f"file table has {len(focus)} rows; on a system page a component's code plate holds at most "
                            f"{FILES_MAX}: narrow `include` to the files the flow figure names, or use mode 'rollup'")
        if missing:
            rep.warn(where, f"{len(missing)} files have no purpose (no docstring, none in the spec): " + ", ".join(missing[:8]))
        out.append(
            '<div class="table-scroll"><table class="inv inv-files"><colgroup><col style="width:5%"><col style="width:13%">'
            '<col style="width:6%"><col style="width:23%"><col style="width:17%"><col style="width:10%">'
            '<col style="width:6%"><col style="width:20%"></colgroup><thead><tr><th>Layer</th><th>File</th><th>Lines</th>'
            "<th>What it is for</th><th>Exports</th><th>Imports</th><th>Used by</th><th>Tests</th>"
            f'</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
        )
    if mode in ("rollup", "both"):
        depth = int(spec.get("rollup", 2))
        groups: dict[str, dict] = {}
        for f in files:
            key = "/".join(f["path"].split("/")[:-1][:depth]) or "."
            g = groups.setdefault(key, {"files": 0, "lines": 0, "exports": 0, "untested": 0})
            g["files"] += 1
            g["lines"] += f["lines"]
            g["exports"] += len(f["exports"])
            g["untested"] += 0 if f["tests"] else 1
        notes = spec.get("rollup_purpose", {})
        for key in notes:
            if key not in groups:
                rep.err(where, f"rollup_purpose given for {key!r}, which is not a directory in the roll-up")
        t = inv["totals"]
        blank = [k for k in sorted(groups) if not notes.get(k)]
        if blank:
            rep.warn(where, f"{len(blank)} roll-up rows have no rollup_purpose: " + ", ".join(blank))
        ncyc = len(inv["cycles"])
        out.append(
            f'<p class="inv-summary"><b>The whole tree: {t["files"]} files, {t["lines"]:,} lines, '
            f'{t["test_files"]} test files.</b> One row per directory; '
            + ("the focus component above is read file by file, the rest is counted, not read."
               if mode == "both" else "counted from the tree, not read file by file.")
            + (f" {ncyc} import cycle{'s' if ncyc != 1 else ''} in the tree." if ncyc else " No import cycle in the tree.")
            + "</p>"
        )
        rows = [
            f"<tr><td><code>{esc(k)}</code></td><td class=\"num\">{g['files']}</td><td class=\"num\">{g['lines']:,}</td>"
            f"<td class=\"num\">{g['exports']}</td><td class=\"num\">{g['untested']}</td>"
            f"<td>{inline(notes.get(k, ''), rep, where) or '—'}</td></tr>"
            for k, g in sorted(groups.items())
        ]
        out.append(
            '<div class="table-scroll"><table class="inv"><thead><tr><th>Directory</th><th>Files</th><th>Lines</th>'
            f'<th>Exports</th><th>No test imports</th><th>What lives there</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
        )
    return "\n".join(out)


def tone_of(spec: dict, rep: Report, where: str, default: str = "") -> str:
    tone = spec.get("tone", default)
    if not tone:
        return ""
    if tone not in rep.tone_labels:
        rep.err(where, f"tone {tone!r} is not one of {', '.join(rep.tone_labels)}")
        return ""
    rep.tones.add(tone)
    return tone


def state_of(spec: dict, rep: Report, where: str, labels: dict) -> tuple[str, str]:
    """A block's state as (state name, pill html). The state string is a pill: @planned:row."""
    raw = spec.get("state")
    if not raw:
        return "", ""
    m = PILL.match(str(raw))
    if not m:
        rep.err(where, f"state {raw!r} is not a pill; write @built, @partial:<row>, @planned:<row> or @gap:<row>")
        return "", ""
    return m.group(1), cell(raw, rep, where, labels, False)


def cards_html(cards: list[dict], rep: Report, where: str, labels: dict | None = None) -> str:
    out = []
    for c in cards:
        items = "".join(
            f"<li>{inline(i[0], rep, where)} <span>{inline(i[1], rep, where)}</span></li>" if isinstance(i, list)
            else f"<li>{inline(i, rep, where)}</li>"
            for i in c.get("items", [])
        )
        desc = f'<p class="desc">{inline(c["desc"], rep, where)}</p>' if c.get("desc") else ""
        tone = tone_of(c, rep, where)
        state, pill = state_of(c, rep, where, labels or {}) if labels is not None else ("", "")
        code = f'<span class="lc-code">{esc(c["code"])}</span>' if c.get("code") else ""
        cls = "card schema-card" + (f" t-{tone}" if tone else "") + (f" s-{state}" if state else "")
        out.append(f'<div class="{cls}">{code}<h4>{inline(c["title"], rep, where)}</h4>{desc}'
                   + (f"<ul>{items}</ul>" if items else "") + (f'<div class="lc-state">{pill}</div>' if pill else "") + "</div>")
    return f'<div class="schema-grid">{"".join(out)}</div>'


def thesis_html(t: object, rep: Report, where: str) -> str:
    t = t if isinstance(t, dict) else {"is": t}
    gloss = f'<p class="thesis-gloss">{inline(t["gloss"], rep, where)}</p>' if t.get("gloss") else ""
    return f'<div class="thesis"><p class="thesis-is">{inline(t.get("is", ""), rep, where)}</p>{gloss}</div>'


def layers_html(layers: list[dict], rep: Report, where: str, labels: dict) -> str:
    out = []
    for li, layer in enumerate(layers):
        lw = f"{where} layer {li + 1}"
        if not layer.get("label"):
            rep.err(lw, "a layer needs a label")
        meta = f'<span class="layer-meta">{inline(layer["meta"], rep, lw)}</span>' if layer.get("meta") else ""
        cards = []
        for c in layer.get("cards", []):
            cw = f"{lw} card {c.get('code') or c.get('title', '?')}"
            for key in ("title", "desc"):
                if not c.get(key):
                    rep.err(cw, f"missing {key!r}")
            tone = tone_of(c, rep, cw, "code")
            state, pill = state_of(c, rep, cw, labels)
            if c.get("link"):
                # The card is itself a link; an <a> inside an <a> makes the browser close the
                # card early and spill the pill into the grid. Keep the row id as text.
                pill = re.sub(r'<a class="dnum" href="[^"]*">(.*?)</a>', r'<span class="dnum">\1</span>', pill)
            head = " · ".join(x for x in (c.get("code"), c.get("kicker")) if x)
            body = (
                (f'<span class="lc-code">{esc(head)}</span>' if head else "")
                + f'<h4 class="lc-title">{inline(c.get("title", ""), rep, cw)}</h4>'
                + f'<p class="lc-desc">{inline(c.get("desc", ""), rep, cw)}</p>'
                + (f'<div class="lc-state">{pill}</div>' if pill and state != "built" else "")
            )
            cls = f"lcard t-{tone}" + (f" s-{state}" if state else "")
            if c.get("link"):
                rep.links.append((cw, c["link"]))
                cards.append(f'<a class="{cls}" href="#{esc(c["link"])}">{body}</a>')
            else:
                cards.append(f'<div class="{cls}">{body}</div>')
        cols = int(layer.get("cols", 3))
        out.append(
            f'<div class="layer"><div class="layer-head"><span class="layer-label">{inline(layer.get("label", ""), rep, lw)}</span>'
            f'<span class="layer-rule"></span>{meta}</div>'
            f'<div class="layer-grid" style="--cols:{cols}">{"".join(cards)}</div></div>'
        )
    return f'<div class="layers">{"".join(out)}</div>'


def steps_html(steps: list[dict], rep: Report, where: str, labels: dict) -> str:
    out = []
    for k, s in enumerate(steps):
        sw = f"{where} step {k + 1}"
        if not s.get("title"):
            rep.err(sw, "a step needs a title")
        if not s.get("fail"):
            rep.warn(sw, f"step {s.get('title', k + 1)!r} has no fail direction (what happens when it fails)")
        tone = tone_of(s, rep, sw, "code")
        state, pill = state_of(s, rep, sw, labels)
        fail = f'<p class="st-fail"><b>Fails</b> {inline(s["fail"], rep, sw)}</p>' if s.get("fail") else ""
        out.append(
            f'<li class="step t-{tone}{" s-" + state if state else ""}"><span class="st-num">{k + 1:02d}</span>'
            f'<h4>{inline(s.get("title", ""), rep, sw)}</h4>'
            + (f'<p class="st-text">{inline(s["text"], rep, sw)}</p>' if s.get("text") else "")
            + fail + (f'<div class="lc-state">{pill}</div>' if pill and state != "built" else "") + "</li>"
        )
    return f'<ol class="steps">{"".join(out)}</ol>'


def source_html(p: dict, rep: Report, where: str) -> str:
    parts = []
    for key, label in (("code", "Code"), ("spec", "Spec")):
        paths = p.get(key) or []
        paths = [paths] if isinstance(paths, str) else paths
        if not paths:
            continue
        for path in paths:
            if path.startswith("/") or ".." in Path(path).parts:
                rep.err(where, f"{key} path {path!r} must be relative to the page root, inside the repository")
            elif rep.root is not None and not (rep.root / path.split("#")[0].split(":")[0]).exists():
                rep.err(where, f"{key} path {path!r} does not exist under the page root")
        parts.append(f'<span class="src-k">{label}</span>' + " ".join(f"<code>{esc(x)}</code>" for x in paths))
    return f'<p class="source">{" ".join(parts)}</p>' if parts else ""


def plate_html(p: dict, tab: str, base: Path, rep: Report, labels: dict) -> str:
    where = f"plate {p.get('id', '?')}"
    rep.claim(p.get("id", ""), tab, where)
    for key in ("num", "title", "claim"):
        if not p.get(key):
            rep.err(where, f"missing {key!r}")
    out = [
        f'<section class="plate" id="{esc(p.get("id", ""))}">',
        f'<div class="plate-head"><span class="plate-num">{esc(p.get("num", ""))}</span>'
        f'<h2 class="plate-title">{inline(p.get("title", ""), rep, where)}</h2>'
        + (f'<span class="plate-tag">{inline(p["tag"], rep, where)}</span>' if p.get("tag") else "")
        + "</div>",
        f'<p class="plate-sub">{inline(p.get("claim", ""), rep, where)}</p>',
    ]
    if p.get("thesis"):
        out.append(thesis_html(p["thesis"], rep, where))
    if p.get("layers"):
        out.append(layers_html(p["layers"], rep, where, labels))
    if p.get("figure"):
        if not p.get("finding"):
            rep.err(where, "a figure needs a finding: the one sentence a reader should take from it")
        fig = Figure(p["figure"], p.get("id", "x"), rep, where)
        cap = f'<b>{inline(p.get("finding", ""), rep, where)}</b> {inline(p.get("caption", ""), rep, where)}'
        svg = fig.svg()
        out.append(f'<figure>{fig.chips()}<div class="fig-scroll">{svg}</div><figcaption>{cap}</figcaption></figure>')
    elif p.get("finding"):
        out.append(f'<p class="finding"><b>{inline(p["finding"], rep, where)}</b> {inline(p.get("caption", ""), rep, where)}</p>')
    for para in p.get("prose", []):
        out.append(f'<p class="prose">{inline(para, rep, where)}</p>')
    if p.get("steps"):
        out.append(steps_html(p["steps"], rep, where, labels))
    if p.get("inventory"):
        out.append(inventory_html(p["inventory"], base, rep, where, labels))
    for t in p.get("tables", []):
        out.append(table_html(t, rep, where, labels, tab))
    if p.get("cards"):
        out.append(cards_html(p["cards"], rep, where, labels))
    if p.get("callout"):
        c = p["callout"]
        c = c if isinstance(c, dict) else {"text": c}
        paras = c["text"] if isinstance(c["text"], list) else [c["text"]]
        out.append(f'<div class="callout{" warn" if c.get("warn") else ""}">'
                   + "".join(f"<p>{inline(x, rep, where)}</p>" for x in paras) + "</div>")
    out.append(source_html(p, rep, where))
    out.append("</section>")
    return "\n".join(out)


CSS = """
:root{--ground:#fafaf9;--surface:#ffffff;--surface-alt:#f5f5f4;--ink:#1c1917;--ink-soft:#57534e;--ink-faint:#78716c;
--rule:#e7e5e4;--rule-soft:#f0efed;--accent:#c2410c;--accent-rule:#f97316;--accent-soft:#ffedd5;--nav:#1c1917;
--built:#1a8a5a;--built-bg:#e4f5ee;--partial:#b5760a;--partial-bg:#fdf3dc;--planned:#57534e;--planned-bg:#f0efed;
--absent:#c93d3d;--absent-bg:#fbeaea;--radius:10px;--shadow:0 4px 20px -10px rgba(28,25,23,.18);
--t-code:#2a78d6;--t-code-bg:#eaf2fc;--t-rank:#15805a;--t-rank-bg:#e4f5ee;--t-model:#b5760a;--t-model-bg:#fdf3dc;
--t-data:#78716c;--t-data-bg:#f5f5f4;--t-ext:#a8a29e;--t-ext-bg:#ffffff;--t-person:#c2557f;--t-person-bg:#fbeaf1;
--serif:var(--sans);--sans:Geist,'Geist Sans',system-ui,-apple-system,'Segoe UI',sans-serif;
--mono:'Geist Mono',ui-monospace,'SF Mono',Menlo,Consolas,monospace;}
@media(prefers-color-scheme:dark){:root{--ground:#0c0a09;--surface:#1c1917;--surface-alt:#292524;--ink:#f5f5f4;
--ink-soft:#d6d3d1;--ink-faint:#a8a29e;--rule:#2e2a27;--rule-soft:#24201e;--accent:#fb923c;--accent-rule:#f97316;--accent-soft:#3b1f0c;
--nav:#000000;--built:#4fd1a1;--built-bg:#10301f;--partial:#f0b43a;--partial-bg:#3a2a0c;--planned:#d6d3d1;
--planned-bg:#292524;--absent:#f08080;--absent-bg:#3a1616;--shadow:none;
--t-code:#6aa5ef;--t-code-bg:#14243a;--t-rank:#4fd1a1;--t-rank-bg:#10301f;--t-model:#f0b43a;--t-model-bg:#3a2a0c;
--t-data:#a8a29e;--t-data-bg:#292524;--t-ext:#78716c;--t-ext-bg:#1c1917;--t-person:#f09cbf;--t-person-bg:#3a1a28;}}
*,*::before,*::after{box-sizing:border-box;}
html{scroll-behavior:auto;}
body{margin:0;font-family:var(--sans);color:var(--ink);background:var(--ground);font-size:16px;line-height:1.62;-webkit-font-smoothing:antialiased;}
h1,h2,h3,h4{font-family:var(--sans);margin:0;font-weight:600;}
p{margin:0 0 1em;line-height:1.65;color:var(--ink-soft);}
a{color:inherit;}
code{font-family:var(--mono);font-size:.875em;}
td code,p code,li code{background:var(--surface-alt);padding:1.5px 5px;border-radius:4px;color:var(--ink);}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-radius:4px;}
.tabs{display:flex;background:var(--nav);border-bottom:1px solid rgba(255,255,255,.14);position:sticky;top:0;z-index:100;overflow-x:auto;}
.tabs a{color:#98A2B3;font-family:var(--mono);font-size:13px;padding:14px 22px;white-space:nowrap;border-bottom:2px solid transparent;text-decoration:none;display:inline-flex;align-items:center;gap:8px;}
.tabs a:hover{color:#fff;background:rgba(255,255,255,.04);}
.tabs a[aria-selected="true"]{color:#fff;border-bottom-color:#F2751A;}
.tab-mark{font-size:10px;opacity:.6;letter-spacing:.06em;}
.tab-panel{display:none;}.tab-panel.is-active{display:block;}
.wrap{max-width:1080px;margin:0 auto;padding:0 28px 96px;}
.masthead{border-bottom:2px solid var(--ink);padding:56px 0 22px;margin-bottom:8px;}
.eyebrow{font-family:var(--mono);font-size:11.5px;letter-spacing:.16em;text-transform:uppercase;color:var(--accent);margin:0 0 14px;}
h1{font-weight:500;font-size:clamp(2.1rem,5vw,3.15rem);line-height:1.08;letter-spacing:-.018em;text-wrap:balance;margin:0 0 18px;}
.standfirst{font-size:1.075rem;color:var(--ink-soft);max-width:66ch;margin:0 0 26px;}
.meta-row{display:flex;flex-wrap:wrap;gap:10px 28px;font-family:var(--mono);font-size:12px;color:var(--ink-faint);}
.meta-row b{color:var(--ink-soft);font-weight:600;}
.legend{display:flex;flex-wrap:wrap;gap:8px 10px;padding:18px 0 34px;border-bottom:1px solid var(--rule);margin-bottom:40px;align-items:center;}
.key{display:inline-flex;align-items:center;gap:7px;font-family:var(--mono);font-size:11.5px;padding:5px 11px 5px 8px;border-radius:6px;border:1px solid var(--rule);background:var(--surface);color:var(--ink-soft);}
.key i{width:14px;height:10px;border-radius:2px;flex:none;display:block;border:1.5px solid;}
.k-built i{background:var(--built-bg);border-color:var(--built);}.k-partial i{background:var(--partial-bg);border-color:var(--partial);border-left-width:4px;}
.k-planned i{background:var(--planned-bg);border-color:var(--planned);border-style:dashed;}.k-absent i{background:var(--absent-bg);border-color:var(--absent);border-style:dotted;}
.legend-note{font-size:.8rem;color:var(--ink-faint);margin:0 0 0 6px;}
.intro{padding:8px 0 12px;}
.intro h2{font-weight:500;font-size:clamp(1.4rem,3vw,1.8rem);letter-spacing:-.012em;margin:0 0 14px;}
.intro p{font-size:1.02rem;max-width:70ch;}
.intro p b{color:var(--ink);}
.plate{margin-bottom:76px;scroll-margin-top:72px;}
.plate-head{display:flex;align-items:baseline;gap:16px;border-bottom:1px solid var(--ink);padding-bottom:10px;margin-bottom:10px;}
.plate-num{font-family:var(--mono);font-size:12px;font-weight:600;letter-spacing:.08em;color:var(--accent);padding:3px 8px;background:var(--accent-soft);border-radius:6px;flex:none;}
h2.plate-title{font-weight:500;font-size:clamp(1.4rem,3vw,1.9rem);letter-spacing:-.012em;margin:0;flex:1;}
.plate-tag{font-family:var(--mono);font-size:11px;color:var(--ink-faint);flex:none;text-align:right;}
.plate-sub{color:var(--ink-soft);font-size:.96rem;margin:0 0 26px;max-width:78ch;}
.prose{max-width:78ch;font-size:.95rem;}
.finding,.inv-summary{font-size:.9rem;max-width:90ch;}
.finding b,.inv-summary b,.prose b{color:var(--ink);font-weight:600;}
figure{margin:0 0 28px;background:var(--surface);border:1px solid var(--rule);border-radius:var(--radius);box-shadow:var(--shadow);overflow:hidden;}
.fig-scroll{overflow-x:auto;padding:22px 20px 8px;}
figure svg{display:block;width:100%;min-width:720px;height:auto;color:var(--ink-soft);}
figcaption{font-size:.875rem;color:var(--ink-soft);padding:14px 24px 18px;border-top:1px solid var(--rule-soft);background:var(--surface-alt);}
figcaption b{color:var(--ink);font-weight:600;}
.svg-title{font-family:var(--sans);font-size:12.5px;font-weight:600;fill:var(--ink);}
.svg-label{font-family:var(--mono);font-size:11px;fill:var(--ink-soft);}
.svg-edge{font-family:var(--mono);font-size:9.5px;fill:var(--ink-soft);paint-order:stroke;stroke:var(--surface);stroke-width:3px;stroke-linejoin:round;}
.svg-band{font-family:var(--sans);font-size:10px;font-weight:600;letter-spacing:.12em;fill:var(--ink-faint);paint-order:stroke;stroke:var(--surface);stroke-width:4px;stroke-linejoin:round;}
.band rect{fill:none;stroke:var(--ink-faint);stroke-width:1;stroke-dasharray:6 4;}
.edge{fill:none;stroke:currentColor;stroke-width:1.3;}
.n .shape{stroke-width:1.5;fill:var(--tcb,var(--surface-alt));stroke:var(--tc,var(--ink-faint));}
.n .lid{fill:none;}
.n-planned .shape{stroke-dasharray:5 3;}
.n-gap .shape{fill:var(--surface);stroke-dasharray:2 3;}
.n .bar{fill:none;stroke:var(--tc,var(--ink-faint));stroke-width:4;stroke-linecap:round;}
.tag rect{fill:var(--surface);stroke:var(--ink-faint);stroke-width:1;}
.tag text{font-family:var(--mono);font-size:8.5px;font-weight:600;letter-spacing:.06em;fill:var(--ink-soft);}
.n-gap .tag rect{stroke:var(--absent);}.n-gap .tag text{fill:var(--absent);}
.band.b-solid rect{stroke-dasharray:none;}
.band[class*=" t-"] rect{stroke:var(--tc);fill:var(--tcb);fill-opacity:.35;}
.band[class*=" t-"] .svg-band{fill:var(--tc);}
.n a{text-decoration:none;cursor:pointer;}
.n a:hover .shape{stroke-width:2.5;}
.table-title{font-family:var(--mono);font-size:11.5px;letter-spacing:.08em;text-transform:uppercase;color:var(--ink-faint);margin:0 0 8px;}
.table-scroll{overflow-x:auto;border:1px solid var(--rule);border-radius:var(--radius);background:var(--surface);margin-bottom:26px;}
table{width:100%;border-collapse:collapse;font-size:.875rem;min-width:600px;}
th{text-align:left;font-family:var(--sans);font-size:10.5px;font-weight:600;letter-spacing:.1em;text-transform:uppercase;color:var(--ink-faint);padding:11px 14px;border-bottom:1px solid var(--rule);background:var(--surface-alt);white-space:nowrap;}
td{padding:11px 14px;border-bottom:1px solid var(--rule-soft);vertical-align:top;color:var(--ink-soft);}
tbody tr:last-child td{border-bottom:none;}
td:first-child{color:var(--ink);}
td b{color:var(--ink);font-weight:600;}
tr[id]{scroll-margin-top:72px;}
tr:target td{background:var(--accent-soft);}
td.num{font-family:var(--mono);font-size:.8rem;text-align:right;white-space:nowrap;}
table.inv{font-size:.82rem;}
table.inv-files{table-layout:fixed;min-width:900px;}
table.inv-files td,table.inv-files th{overflow-wrap:anywhere;padding-left:10px;padding-right:10px;}
table.inv-files code{white-space:normal;}.inv-dir{display:block;font-family:var(--mono);font-size:10.5px;color:var(--ink-faint);line-height:1.35;margin-bottom:2px;}
.entry{font-family:var(--mono);font-size:10px;color:var(--accent);margin-left:4px;}
.rid{font-family:var(--mono);font-size:10px;font-weight:600;letter-spacing:.04em;color:var(--accent);margin-right:8px;white-space:nowrap;}
.cell-note{font-size:.78rem;color:var(--ink-faint);margin-top:4px;}
.pill{display:inline-block;font-family:var(--mono);font-size:10px;font-weight:500;letter-spacing:.05em;padding:4px 10px;border-radius:100px;white-space:nowrap;}
.p-built{background:var(--built-bg);color:var(--built);}.p-partial{background:var(--partial-bg);color:var(--partial);}
.p-planned{background:var(--planned-bg);color:var(--planned);}.p-absent{background:var(--absent-bg);color:var(--absent);}
.dnum{font-family:var(--mono);font-size:10px;color:var(--ink-faint);text-decoration:none;white-space:nowrap;}
.dnum:hover{color:var(--accent);}
.card{background:var(--surface);border:1px solid var(--rule);border-radius:var(--radius);padding:20px 22px;}
.schema-grid{display:grid;grid-template-columns:repeat(2,1fr);gap:14px;margin:0 0 26px;}
@media(max-width:760px){.schema-grid{grid-template-columns:1fr;}}
.schema-card h4{font-family:var(--mono);font-size:.92rem;color:var(--ink);margin-bottom:3px;}
.schema-card .desc{font-size:.81rem;margin-bottom:10px;}
.schema-card ul{font-family:var(--mono);font-size:.77rem;color:var(--ink-soft);margin:0;padding:0;list-style:none;}
.schema-card li{padding:5px 0;border-top:1px solid var(--rule);}
.schema-card li:first-child{border-top:none;}
.schema-card li span{color:var(--ink-faint);}
.callout{border-left:3px solid var(--accent);background:var(--surface);border-top:1px solid var(--rule);border-right:1px solid var(--rule);border-bottom:1px solid var(--rule);border-radius:0 var(--radius) var(--radius) 0;padding:18px 22px;margin:26px 0;}
.callout p{margin:0 0 8px;font-size:.92rem;}.callout p:last-child{margin:0;}
.callout b{color:var(--ink);font-weight:600;}
.callout.warn{border-left-color:var(--partial);}
.toc{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:1px;background:var(--rule);border:1px solid var(--rule);border-radius:var(--radius);overflow:hidden;margin:0 0 60px;}
.toc a{display:flex;align-items:baseline;gap:12px;padding:13px 16px;background:var(--surface);text-decoration:none;}
.toc a:hover,.toc a:focus-visible{background:var(--accent-soft);}
.t-num{font-family:var(--mono);font-size:11px;color:var(--accent);flex:none;min-width:38px;}
.t-name{font-size:.9rem;font-weight:500;color:var(--ink);}
.t-desc{font-size:.78rem;color:var(--ink-faint);display:block;margin-top:2px;}
.section-head{font-family:var(--mono);font-size:11.5px;letter-spacing:.14em;text-transform:uppercase;color:var(--ink-faint);margin:44px 0 14px;}
footer{font-family:var(--mono);font-size:11.5px;color:var(--ink-faint);border-top:1px solid var(--rule);padding-top:18px;}
.page-head{max-width:1080px;margin:0 auto;padding:0 28px;}
.page-head.has-side{max-width:1340px;}
.legend{display:grid;gap:10px;padding:18px 0 26px;margin-bottom:0;}
.legend-row{display:flex;flex-wrap:wrap;gap:8px 10px;align-items:center;}
.legend-k{font-family:var(--mono);font-size:10.5px;letter-spacing:.12em;text-transform:uppercase;color:var(--ink-faint);min-width:132px;}
.key[class*=" t-"] i{background:var(--tcb);border-color:var(--tc);}
.key.s-built i{background:var(--surface);border-color:var(--ink-soft);}
.key.s-partial i{background:var(--surface);border-color:var(--ink-soft);border-left-width:4px;}
.key.s-planned i{background:var(--surface);border-color:var(--ink-soft);border-style:dashed;}
.key.s-gap i{background:var(--surface);border-color:var(--absent);border-style:dotted;}
.tabs .tab-group{font-family:var(--mono);font-size:9.5px;letter-spacing:.16em;text-transform:uppercase;color:#a8a29e;padding:0 2px 0 18px;margin-left:6px;border-left:1px solid rgba(255,255,255,.14);display:inline-flex;align-items:center;white-space:nowrap;}
.tabs a{color:#a8a29e;}
.tabs a[aria-selected="true"]{border-bottom-color:var(--accent-rule);}
.wrap.has-side{max-width:1340px;display:grid;grid-template-columns:200px minmax(0,1fr);gap:52px;}
.main{min-width:0;}
.side{position:sticky;top:60px;align-self:start;max-height:calc(100vh - 76px);overflow:auto;padding:44px 0 24px;}
.side p{font-family:var(--mono);font-size:10px;letter-spacing:.14em;text-transform:uppercase;color:var(--ink-faint);margin:0 0 8px;}
.side a{display:flex;gap:8px;align-items:baseline;font-size:.8rem;line-height:1.35;padding:6px 8px;border-left:2px solid var(--rule);text-decoration:none;color:var(--ink-soft);}
.side a:hover{color:var(--ink);}
.side a[aria-current="true"]{border-left-color:var(--accent-rule);color:var(--ink);background:var(--surface);}
.side .s-num{font-family:var(--mono);font-size:10px;color:var(--ink-faint);min-width:30px;flex:none;}
@media(max-width:1099px){.wrap.has-side,.page-head.has-side{display:block;max-width:1080px;}.side{display:none;}}
.tab-head{padding:44px 0 6px;margin-bottom:40px;}
.tab-head h2{font-size:clamp(1.6rem,3.4vw,2.2rem);font-weight:600;letter-spacing:-.018em;margin:0 0 12px;text-wrap:balance;}
.tab-lead{font-size:1.04rem;max-width:72ch;}
.tab-lead b{color:var(--ink);}
.plate-head{border-bottom:none;position:relative;padding-bottom:12px;}
.plate-head::after{content:"";position:absolute;left:0;right:0;bottom:0;height:2px;background:linear-gradient(90deg,var(--accent-rule),var(--rule) 45%);}
h2.plate-title{font-weight:600;letter-spacing:-.015em;}
.thesis{background:var(--surface);border:1px solid var(--rule);border-left:4px solid var(--accent-rule);border-radius:0 var(--radius) var(--radius) 0;padding:16px 22px;margin:0 0 28px;}
.thesis-is{font-size:1.1rem;font-weight:600;color:var(--ink);margin:0 0 6px;line-height:1.42;}
.thesis-gloss{margin:0;font-size:.92rem;}
.layers{margin:0 0 30px;}
.layer{margin-bottom:22px;}
.layer-head{display:flex;align-items:center;gap:12px;margin-bottom:10px;}
.layer-label{font-family:var(--mono);font-size:11px;font-weight:600;letter-spacing:.12em;text-transform:uppercase;color:var(--ink);white-space:nowrap;}
.layer-rule{flex:1;height:1px;background:var(--rule);}
.layer-meta{font-family:var(--mono);font-size:11px;color:var(--ink-faint);white-space:nowrap;}
.layer-grid{display:grid;grid-template-columns:repeat(var(--cols),minmax(0,1fr));gap:10px;}
@media(max-width:760px){.layer-grid{grid-template-columns:1fr;}}
.lcard{display:block;text-decoration:none;background:var(--surface);border:1px solid var(--rule);border-top:3px solid var(--tc,var(--ink-faint));border-radius:8px;padding:12px 14px 13px;}
a.lcard:hover{border-color:var(--tc);}
.lcard.s-partial{border-left:4px solid var(--tc);}
.lcard.s-planned{border-style:dashed;border-top-style:dashed;border-color:var(--tc);}
.lcard.s-gap{border-style:dotted;border-top-style:dotted;border-color:var(--absent);background:transparent;}
.lc-code{display:block;font-family:var(--mono);font-size:10.5px;font-weight:600;letter-spacing:.08em;color:var(--tc,var(--accent));margin-bottom:4px;}
.lc-title{font-size:12.5px;font-weight:650;letter-spacing:.06em;text-transform:uppercase;color:var(--ink);margin:0 0 5px;}
.lc-desc{font-size:.84rem;line-height:1.5;margin:0;}
.lc-state{margin-top:9px;}
.schema-card[class*=" t-"]{border-top:3px solid var(--tc);}
.schema-card.s-planned{border-style:dashed;}.schema-card.s-gap{border-style:dotted;}.schema-card.s-partial{border-left:4px solid var(--tc,var(--ink-faint));}
.chips{display:flex;flex-wrap:wrap;gap:6px 16px;padding:14px 20px 0;font-family:var(--mono);font-size:10.5px;color:var(--ink-faint);}
.chip{display:inline-flex;align-items:center;gap:6px;}
.chip .sw{width:14px;height:10px;border:1.5px solid var(--ink-faint);border-radius:2px;display:block;flex:none;}
.chip[class*=" t-"] .sw{background:var(--tcb);border-color:var(--tc);}
.chip .sw-store{border-radius:50%/35%;}.chip .sw-person{border-radius:6px;}
.chip.s-partial .sw{border-left-width:4px;}.chip.s-planned .sw{border-style:dashed;}.chip.s-gap .sw{border-style:dotted;border-color:var(--absent);}
.chip .ln{width:18px;border-top:1.5px dashed var(--ink-soft);display:block;}
.steps{list-style:none;padding:0;margin:0 0 28px;display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:10px;}
.step{background:var(--surface);border:1px solid var(--rule);border-top:3px solid var(--tc,var(--ink-faint));border-radius:8px;padding:11px 14px 12px;}
.step.s-planned{border-style:dashed;}.step.s-gap{border-style:dotted;}.step.s-partial{border-left:4px solid var(--tc);}
.st-num{font-family:var(--mono);font-size:10.5px;font-weight:600;color:var(--tc,var(--accent));}
.step h4{font-size:.9rem;margin:2px 0 4px;color:var(--ink);}
.st-text{font-size:.82rem;line-height:1.5;margin:0 0 7px;}
.st-fail{font-size:.78rem;line-height:1.45;margin:0;color:var(--ink-faint);border-top:1px dashed var(--rule);padding-top:7px;}
.st-fail b{font-family:var(--mono);font-size:9.5px;letter-spacing:.1em;text-transform:uppercase;color:var(--absent);margin-right:4px;}
.source{font-family:var(--mono);font-size:11px;color:var(--ink-faint);border-top:1px solid var(--rule);padding-top:10px;margin:6px 0 0;display:flex;flex-wrap:wrap;gap:4px 8px;align-items:baseline;}
.src-k{font-size:10px;letter-spacing:.14em;text-transform:uppercase;color:var(--accent);font-weight:600;}
.src-k:not(:first-child){margin-left:10px;}
.source code{background:none;padding:0;color:var(--ink-soft);font-size:10.5px;}
@media print{.tabs,.side{display:none;}.tab-panel{display:block!important;}.wrap.has-side{display:block;}figure{box-shadow:none;break-inside:avoid;}.plate{break-inside:avoid-page;}}
""" + "".join(f".t-{t}{{--tc:var(--t-{t});--tcb:var(--t-{t}-bg);}}" for t in TONES) + "\n"

JS = """
(function(){var TAB_OF=%s;var tabs=document.querySelectorAll('.tabs a[data-tab]');var panels=document.querySelectorAll('.tab-panel');
function show(n){panels.forEach(function(p){p.classList.toggle('is-active',p.id==='tab-'+n);});
tabs.forEach(function(t){t.setAttribute('aria-selected',String(t.dataset.tab===n));});}
function route(){var h=decodeURIComponent(location.hash.replace('#',''));var a=null,t;
if(h&&document.getElementById('tab-'+h)){t=h;}else if(h&&TAB_OF[h]){t=TAB_OF[h];a=h;}else{t=%s;}
show(t);if(a){requestAnimationFrame(function(){var el=document.getElementById(a);if(el)el.scrollIntoView({block:'start'});});}
else{window.scrollTo(0,0);}}
window.addEventListener('hashchange',route);route();
if('IntersectionObserver' in window){document.querySelectorAll('.side').forEach(function(side){
var links=side.querySelectorAll('a[href^="#"]');var io=new IntersectionObserver(function(es){es.forEach(function(e){
if(!e.isIntersecting)return;links.forEach(function(l){l.setAttribute('aria-current',String(l.getAttribute('href')==='#'+e.target.id));});});},
{rootMargin:'-70px 0px -70%% 0px'});links.forEach(function(l){var t=document.getElementById(l.getAttribute('href').slice(1));if(t)io.observe(t);});});}
})();
"""


def page_html(spec: dict, base: Path, rep: Report, spec_name: str) -> str:
    labels = {k: v[1] for k, v in STATES.items()}
    labels.update(spec.get("states", {}))
    for key in ("title", "standfirst", "checked", "tabs"):
        if not spec.get(key):
            rep.err("page", f"missing {key!r}")
    tabs = spec.get("tabs", [])
    first = tabs[0]["id"] if tabs else "overview"
    if spec.get("root"):
        rep.root = (base / spec["root"]).resolve()
        if not rep.root.is_dir():
            rep.err("page", f"root {spec['root']!r} is not a directory")
            rep.root = None
    rep.tone_labels.update({k: v for k, v in spec.get("tone_labels", {}).items() if k in TONES})
    for k in spec.get("tone_labels", {}):
        if k not in TONES:
            rep.err("page", f"tone_labels names {k!r}, which is not a tone")
    tokens = []
    for scheme, key in (("", "tokens"), ("dark", "tokens_dark")):
        decl = []
        for name, val in spec.get(key, {}).items():
            if not TOKEN.match(name) or not TOKEN_VAL.match(str(val)) or "url" in str(val).lower():
                rep.err("page", f"{key} {name}: {val!r} is not a plain CSS custom property")
                continue
            decl.append(f"{name}:{val};")
        if decl:
            rule = ":root{" + "".join(decl) + "}"
            tokens.append(f"@media(prefers-color-scheme:dark){{{rule}}}" if scheme else rule)
    sided = spec.get("sidenav", True)
    rep.strict = spec.get("mode") == "system"
    if rep.strict:
        if not rep.root:
            rep.err("page", "a system page needs root: the repository, relative to the spec")
        for t in tabs:
            if not t.get("title"):
                rep.err(f"tab {t.get('id')}", "a tab on a system page needs a title: what the tab argues")
            for p in t.get("plates", []):
                if (p.get("figure") or p.get("inventory")) and not (p.get("code") or p.get("spec")):
                    rep.warn(f"plate {p.get('id')}", "a plate with a figure or inventory names the code or spec it was drawn from")
    for t in tabs:
        if f"tab-{t['id']}" in rep.ids or t["id"] in rep.ids:
            rep.err("page", f"tab id {t['id']!r} is used twice")
        rep.ids[t["id"]] = t["id"]
    panels = []
    toc = []
    for k, t in enumerate(tabs):
        plates = []
        if t.get("title") or t.get("lead") or t.get("thesis"):
            tw = f"tab {t['id']}"
            plates.append(
                '<header class="tab-head">'
                + (f'<p class="eyebrow">{esc(t.get("group") or t.get("mark") or "")} · {esc(t["label"])}</p>')
                + (f'<h2>{inline(t["title"], rep, tw)}</h2>' if t.get("title") else "")
                + "".join(f'<p class="tab-lead">{inline(x, rep, tw)}</p>'
                          for x in (t["lead"] if isinstance(t.get("lead"), list) else [t["lead"]] if t.get("lead") else []))
                + (thesis_html(t["thesis"], rep, tw) if t.get("thesis") else "")
                + "</header>"
            )
        plates += [plate_html(p, t["id"], base, rep, labels) for p in t.get("plates", [])]
        for p in t.get("plates", []):
            desc = p.get("toc") or p.get("tag") or ""
            toc.append(
                f'<a href="#{esc(p.get("id", ""))}"><span class="t-num">{esc(p.get("num", ""))}</span><span>'
                f'<span class="t-name">{inline(p.get("title", ""), rep, "toc")}</span>'
                f'<span class="t-desc">{esc(t["label"])}{" · " + inline(desc, rep, "toc") if desc else ""}</span></span></a>'
            )
        panels.append((k, t, plates))
    head = []
    top = []  # masthead and legend: above the tabs, on every tab
    if tabs and spec.get("masthead", True) is False:
        # No masthead: the title stays for the browser tab and for screen readers only.
        top.append(f'<h1 style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)">{esc(spec.get("title", ""))}</h1>')
    if tabs:
        meta = "".join(f"<span><b>{esc(k)}</b> {inline(v, rep, 'meta')}</span>" for k, v in spec.get("meta", []))
        if spec.get("masthead", True) is not False:
            top.append(
                f'<header class="masthead"><p class="eyebrow">{esc(spec.get("eyebrow", ""))}</p><h1>{esc(spec.get("title", ""))}</h1>'
                f'<p class="standfirst">{inline(spec.get("standfirst", ""), rep, "standfirst")}</p><div class="meta-row">{meta}</div></header>'
            )
        tone_keys = "".join(f'<span class="key t-{tn}"><i></i>{esc(rep.tone_labels[tn])}</span>'
                            for tn in rep.tone_labels if tn in rep.tones)
        state_keys = "".join(f'<span class="key s-{s}"><i></i>{esc(labels[s])}</span>' for s in STATES)
        legend_at = spec.get("legend", "top")
        if legend_at not in ("top", "first", "none"):
            rep.err("page", f"legend {legend_at!r} is not 'top', 'first' or 'none'")
        (top if legend_at == "top" else head if legend_at == "first" else []).append(
            '<div class="legend">'
            + (f'<div class="legend-row"><span class="legend-k">Colour = what it is</span>{tone_keys}</div>' if tone_keys else "")
            + f'<div class="legend-row"><span class="legend-k">Outline = state</span>{state_keys}'
            + '<span class="legend-note">'
            + inline(spec.get("legend_note", "Colour never carries state. Every state but the first links to a row in the build queue."), rep, "legend")
            + '</span></div></div>'
        )
        for sec in spec.get("intro", []):
            sid = f' id="{esc(sec["id"])}"' if sec.get("id") else ""
            if sec.get("id"):
                rep.claim(sec["id"], first, "intro")
            head.append(f'<section class="intro"{sid}><h2>{inline(sec["title"], rep, "intro")}</h2>'
                        + "".join(f"<p>{inline(x, rep, 'intro')}</p>" for x in sec.get("paras", [])) + "</section>")
        if spec.get("principles"):
            rows = "".join(
                f'<tr><td class="num">{i + 1}</td><td>{inline(p[0], rep, "principles")}</td><td>{inline(p[1], rep, "principles")}</td></tr>'
                for i, p in enumerate(spec["principles"])
            )
            head.append('<p class="section-head">Principles, each with the test that would show it broken</p>'
                        '<div class="table-scroll"><table><thead><tr><th>#</th><th>Principle</th><th>Test</th></tr></thead>'
                        f"<tbody>{rows}</tbody></table></div>")
        if spec.get("toc", True):
            head.append(f'<p class="section-head">Plates</p><nav class="toc" aria-label="Contents">{"".join(toc)}</nav>')
    nav_parts = []
    group = None
    for k, t in enumerate(tabs):
        if t.get("group") and t["group"] != group:
            nav_parts.append(f'<span class="tab-group" aria-hidden="true">{esc(t["group"])}</span>')
        group = t.get("group")
        nav_parts.append(
            f'<a href="#{esc(t["id"])}" role="tab" data-tab="{esc(t["id"])}" aria-selected="{"true" if k == 0 else "false"}">'
            f'<span class="tab-mark">{esc(t.get("mark", ""))}</span>{esc(t["label"])}</a>')
    nav = "".join(nav_parts)
    body = []
    any_side = False
    for k, t, plates in panels:
        inner = ("\n".join(head) if k == 0 and head else '<div style="height:36px"></div>') + "\n" + "\n".join(plates)
        inner += (f'\n<footer>Checked against {inline(spec.get("checked", ""), rep, "footer")}. Generated from '
                  f"<code>{esc(spec_name)}</code> by <code>render_architecture.py</code>; edit the spec, not this file.</footer>")
        tp = t.get("plates", [])
        if sided and len(tp) >= 2:
            any_side = True
            links = "".join(
                f'<a href="#{esc(p.get("id", ""))}"><span class="s-num">{esc(p.get("num", ""))}</span>'
                f'<span>{inline(p.get("short") or p.get("title", ""), rep, "sidenav")}</span></a>' for p in tp)
            inner = (f'<aside class="side" aria-label="On this tab"><p>{esc(t["label"])}</p>{links}</aside>'
                     f'<div class="main">\n{inner}\n</div>')
            cls = "wrap has-side"
        else:
            cls = "wrap"
        body.append(f'<div class="tab-panel{" is-active" if k == 0 else ""}" id="tab-{esc(t["id"])}" role="tabpanel"><div class="{cls}">\n{inner}\n</div></div>')
    for where, target in rep.links:
        if target not in rep.ids:
            rep.err(where, f"link to #{target}, which is not on the page")
    tab_of = {i: t for i, t in rep.ids.items() if i != t}
    page_top = f'<div class="page-head{" has-side" if any_side else ""}">' + "\n".join(top) + "</div>" if top else ""
    return (
        "<!DOCTYPE html>\n<!-- Generated by render_architecture.py from " + esc(spec_name) + ". Edit the spec, not this file. -->\n"
        '<html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        f'<meta name="color-scheme" content="light dark"><title>{esc(spec.get("title", ""))}: architecture</title>\n'
        f'<style>{CSS}{"".join(tokens)}</style></head>\n<body>\n{page_top}\n'
        f'<nav class="tabs" role="tablist" aria-label="Sections">{nav}</nav>\n' + "\n".join(body)
        + f"\n<script>{JS % (json.dumps(tab_of), json.dumps(first))}</script>\n</body></html>\n"
    )


# ---------------------------------------------------------------- content checks
#
# Layout checks say the page can be read; these say it does not contradict itself. They
# are warnings, and a page is not done with one standing (design-views.md section 5.5).

ROLES = {
    "requirements": "requirements coverage: each requirement, its state, where it is met (rule 16)",
    "context": "the system in one figure (rule 13, level 1)",
    "containers": "where each part runs (rule 13, level 2)",
    "components": "the components, one card each (rule 13, level 3)",
    "request": "one request followed end to end, each step with its fail direction (rules 5, 9)",
    "lifecycle": "the states the main record moves through and what moves it",
    "data": "the data model, grouped by who writes (rule 8)",
    "trust": "who may do what, one row per principal including the model (rule 14)",
    "rules": "the rules between components: idempotency, ordering, concurrency, retries (rule 15)",
    "scope": "what is not being built, and what is believed but not checked",
    "roadmap": "the queue every state that is not built links to (rule 4)",
}
WORDNUM = {w: k for k, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty".split())}
NUM = re.compile(r"\b(\d{1,3}|" + "|".join(WORDNUM) + r")\b((?:[ -]+[A-Za-z][\w-]*){1,3})", re.I)
STATE_WORD = {"built": "built", "live": "built", "partial": "partial", "planned": "planned", "gap": "gap", "gaps": "gap"}
STEP_WORD = {"step", "stage", "rule"}
LABEL = re.compile(r"^([A-Za-z]{0,3})[-.]?(\d{1,3})$")
CITE = re.compile(r"(?<![\w#/.-])([A-Z]{1,3})-?(\d{1,3})(?![\w%])")
ABSOLUTE = re.compile(r"\b(no|not|never|always|every|all|only|nothing|none|each|any|at most|at least|cannot|must|"
                      r"single|one|sole|without)\b|\d", re.I)
NO_MODEL = re.compile(r"\bno model\b|\bcalls? no model\b|\bno step calls a model\b|\bwithout a model\b", re.I)


def stem(word: str) -> str:
    w = word.lower()
    return w[:-3] + "y" if w.endswith("ies") else w[:-1] if w.endswith("s") and not w.endswith("ss") else w


def words(text: object) -> set[str]:
    return {stem(w) for w in re.findall(r"[A-Za-z]{4,}", str(text))}


def plain(text: object) -> str:
    """Spec text without the inline marks and without `code`, which is never a citation."""
    t = re.sub(r"`[^`]*`", " ", str(text))
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    return t.replace("**", "")


def plate_texts(p: dict) -> list[tuple[str, str]]:
    """Every sentence a plate asserts, as (kind, text)."""
    out = [("claim", p.get("claim", "")), ("finding", p.get("finding", "")), ("caption", p.get("caption", ""))]
    th = p.get("thesis")
    if th:
        th = th if isinstance(th, dict) else {"is": th}
        out += [("thesis", th.get("is", "")), ("thesis", th.get("gloss", ""))]
    fig = p.get("figure") or {}
    out += [("band", b.get("label", "")) for b in fig.get("bands", [])]
    out += [("node", " · ".join([n.get("title", "")] + list(n.get("lines", [])))) for n in fig.get("nodes", [])]
    out += [("prose", x) for x in p.get("prose", [])]
    out += [("step", f"{s.get('title', '')}: {s.get('text', '')} Fails: {s.get('fail', '')}") for s in p.get("steps", [])]
    for layer in p.get("layers", []):
        out.append(("layer", layer.get("label", "")))
        out += [("card", f"{c.get('title', '')}: {c.get('desc', '')}") for c in layer.get("cards", [])]
    out += [("card", f"{c.get('title', '')}: {c.get('desc', '')}") for c in p.get("cards", [])]
    for t in p.get("tables", []):
        out.append(("table", t.get("title", "")))
        for row in t.get("rows", []):
            row = row["cells"] if isinstance(row, dict) else row
            out.append(("row", " | ".join(re.sub(r"^@\w+(?::[\w.-]+)?!?\s*", "", str(c)) for c in row)))
    c = p.get("callout")
    if c:
        c = c if isinstance(c, dict) else {"text": c}
        out += [("callout", x) for x in (c["text"] if isinstance(c["text"], list) else [c["text"]])]
    return [(k, t) for k, t in out if t]


def lint_counts(p: dict, rep: Report, where: str) -> None:
    """A count written in words must equal the rows, cards or steps beneath it."""
    tables = p.get("tables", [])
    cands: list[tuple[set[str], int, str]] = []
    if p.get("steps"):
        cands.append((STEP_WORD | words(p.get("title", "")), len(p["steps"]), "steps"))
    for t in tables:
        keys = words(t.get("title", "")) | words(t["head"][0] if t.get("head") else "")
        if len(tables) == 1 and not p.get("steps") and not p.get("layers"):
            keys |= words(p.get("title", ""))
        cands.append((keys, len(t.get("rows", [])), "table rows"))
    layers = p.get("layers", [])
    for layer in layers:
        cands.append((words(layer.get("label", "")), len(layer.get("cards", [])), "cards in its layer"))
    if layers and not tables and not p.get("steps"):
        cands.append((words(p.get("title", "")), sum(len(x.get("cards", [])) for x in layers), "cards"))
    pills: dict[str, int] = {}
    for t in tables:
        for row in t.get("rows", []):
            for c in (row["cells"] if isinstance(row, dict) else row):
                m = PILL.match(str(c))
                if m:
                    pills[m.group(1)] = pills.get(m.group(1), 0) + 1
    for kind, text in plate_texts(p):
        if kind in ("row", "card", "step", "callout"):
            continue  # a value inside a row is data, not a count of the rows
        for m in NUM.finditer(plain(text)):
            raw = m.group(1).lower()
            n = WORDNUM.get(raw, int(raw) if raw.isdigit() else -1)
            if n < 2:
                continue
            for w in re.findall(r"[A-Za-z][\w-]*", m.group(2)):
                s = stem(w)
                if w.lower() in STATE_WORD and pills:
                    have = pills.get(STATE_WORD[w.lower()], 0)
                    if have != n:
                        rep.warn(where, f"{kind} says {m.group(1)} {w}, the tables below hold {have} {STATE_WORD[w.lower()]} pills")
                    break
                hit = [(have, what) for keys, have, what in cands if s in keys]
                if hit:
                    if all(have != n for have, _ in hit):
                        rep.warn(where, f"{kind} says “{m.group(0).strip()}”, the plate shows {hit[0][0]} {hit[0][1]}")
                    break


def lint_ids(spec: dict, rep: Report) -> None:
    """One prefix numbers one list, every id that is cited is printed, and few schemes."""
    homes: dict[str, dict[str, set[str]]] = {}  # prefix -> home -> numbers

    def declare(label: object, home: str) -> None:
        m = LABEL.match(str(label or ""))
        if m:
            homes.setdefault(m.group(1).upper(), {}).setdefault(home, set()).add(m.group(2).lstrip("0") or "0")

    texts: list[tuple[str, str]] = []
    for t in spec.get("tabs", []):
        for p in t.get("plates", []):
            pid = p.get("id", "?")
            declare(p.get("num"), "plate numbers")
            for li, layer in enumerate(p.get("layers", [])):
                for c in layer.get("cards", []):
                    declare(c.get("code"), f"cards “{layer.get('label', li + 1)}” on #{pid}")
            for c in p.get("cards", []):
                declare(c.get("code"), f"cards on #{pid}")
            for ti, tb in enumerate(p.get("tables", [])):
                for row in tb.get("rows", []):
                    home = f"rows of “{tb.get('title') or p.get('title', pid)}” on #{pid}"
                    if isinstance(row, dict) and row.get("id"):
                        declare(row["id"], home)
                    cells = row["cells"] if isinstance(row, dict) else row
                    if cells:  # an id typed into the first cell is printed too
                        declare(str(cells[0]).strip(), home)
            texts += [(f"plate {pid}", plain(x)) for _, x in plate_texts(p)]
        texts += [(f"tab {t.get('id')}", plain(x)) for x in [t.get("title", "")]
                  + (t["lead"] if isinstance(t.get("lead"), list) else [t.get("lead", "")])]
    for prefix, by_home in sorted(homes.items()):
        if len(by_home) > 1:
            name = f"prefix {prefix!r}" if prefix else "a bare number"
            rep.warn("ids", f"{name} numbers {len(by_home)} different lists ({'; '.join(sorted(by_home))}); "
                            "give each list its own prefix, or drop the codes a reader never has to cite")
    lettered = sorted(k for k in homes if k)
    if len(lettered) > 3:
        rep.warn("ids", f"{len(lettered)} lettered id schemes on one page ({', '.join(lettered)}), plus plate numbers; "
                        "a reader holds three at most. Keep ids for things that are cited from elsewhere")
    cited: dict[str, dict[str, str]] = {}
    for where, text in texts:
        for m in CITE.finditer(text):
            cited.setdefault(m.group(1), {}).setdefault(m.group(2).lstrip("0") or "0", where)
    for prefix, nums in sorted(cited.items()):
        known = set().union(*homes[prefix].values()) if prefix in homes else None
        if known is not None:
            for n, where in sorted(nums.items()):
                if n not in known:
                    rep.warn(where, f"cites {prefix}{n}, and no row or card on the page carries that id")
        elif len(nums) >= 2:
            first = next(iter(nums.values()))
            rep.warn(first, f"{', '.join(prefix + n for n in sorted(nums, key=int))} read as ids, and nothing on the page "
                            f"declares a {prefix!r} list; give the rows those ids or say it in words")


def lint_page(spec: dict, rep: Report) -> None:
    tabs = spec.get("tabs", [])
    for t in tabs:
        for p in t.get("plates", []):
            lint_counts(p, rep, f"plate {p.get('id', '?')}")
            fig = p.get("figure") or {}
            for b in fig.get("bands", []):
                if not NO_MODEL.search(str(b.get("label", ""))):
                    continue
                inside = [n for n in fig.get("nodes", []) if (n.get("tone") == "model")
                          and b.get("c0", 0) <= n.get("c", 0) <= b.get("c1", 0) and b.get("r0", 0) <= n.get("r", 0) <= b.get("r1", 0)]
                if inside:
                    rep.warn(f"plate {p.get('id')}", f"band {b.get('label')!r} holds a node with tone 'model' ({inside[0]['id']})")
        if NO_MODEL.search(str(t.get("title", ""))):
            for p in t.get("plates", []):
                hot = [n["id"] for n in (p.get("figure") or {}).get("nodes", []) if n.get("tone") == "model"]
                hot += [s.get("title", "?") for s in p.get("steps", []) if s.get("tone") == "model"]
                if hot:
                    rep.warn(f"tab {t.get('id')}", f"the title says no model, plate {p.get('id')} draws {hot[0]!r} with tone 'model'")
    lint_ids(spec, rep)
    roles: dict[str, list[str]] = {}
    for t in tabs:
        for p in t.get("plates", []):
            for r in ([p["role"]] if isinstance(p.get("role"), str) else p.get("role", [])):
                if r not in ROLES:
                    rep.err(f"plate {p.get('id')}", f"role {r!r} is not one of {', '.join(ROLES)}")
                roles.setdefault(r, []).append(p.get("id", "?"))
    omits = spec.get("omits", {})
    for r, why in omits.items():
        if r not in ROLES:
            rep.err("page", f"omits names {r!r}, which is not a role")
        elif not str(why).strip():
            rep.err("page", f"omits {r!r} needs the reason the page has no such plate")
        elif r in roles:
            rep.err("page", f"role {r!r} is both omitted and on plate {roles[r][0]}")
    if rep.strict:
        for r, what in ROLES.items():
            if r not in roles and r not in omits:
                rep.warn("page", f"no plate has role {r!r}: {what}. Add the plate, or say why not in `omits`")
        for r in ("trust", "rules", "data", "lifecycle", "requirements"):
            for pid in roles.get(r, []):
                p = next(p for t in tabs for p in t.get("plates", []) if p.get("id") == pid)
                if not (p.get("tables") or p.get("figure") or p.get("cards") or p.get("layers")):
                    rep.warn(f"plate {pid}", f"role {r!r} is carried by a table or a figure, not by prose")


def claims_of(spec: dict) -> list[dict]:
    """Every sentence on the page that a counter-example in the code could break."""
    out = []
    for t in spec.get("tabs", []):
        head = [t.get("title", "")] + (t["lead"] if isinstance(t.get("lead"), list) else [t.get("lead", "")])
        out += [{"tab": t["id"], "plate": None, "kind": "tab", "text": x, "code": []} for x in head if x and ABSOLUTE.search(plain(x))]
        for p in t.get("plates", []):
            code = p.get("code") or []
            code = [code] if isinstance(code, str) else code
            for kind, text in plate_texts(p):
                if kind in ("table", "layer") or not ABSOLUTE.search(plain(text)):
                    continue
                out.append({"tab": t["id"], "plate": p.get("id"), "kind": kind, "text": text, "code": code})
    return out


class _Text(__import__("html.parser").parser.HTMLParser):
    BLOCK = {"p", "li", "tr", "figcaption", "h1", "h2", "h3", "h4", "div", "section", "figure", "header", "footer", "text"}

    def __init__(self) -> None:
        super().__init__()
        self.out: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        a = dict(attrs)
        if tag in ("script", "style", "nav", "aside", "defs"):
            self.skip += 1
        elif tag == "div" and "tab-panel" in (a.get("class") or ""):
            self.out.append(f"\n\n======== TAB: {a.get('id', '')[4:]} ========\n")
        elif tag == "section":
            self.out.append(f"\n\n--- plate #{a.get('id', '')} ---\n")
        elif tag == "svg":
            self.out.append(f"\n[FIGURE: {a.get('aria-label', '')}]\n  boxes and arrow labels, in drawing order:")
        elif tag in ("td", "th"):
            self.out.append(" | ")
        elif tag in self.BLOCK:
            self.out.append("\n" + ("#" * int(tag[1]) + " " if tag[0] == "h" and len(tag) == 2 else ""))

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "nav", "aside", "defs"):
            self.skip -= 1
        elif tag == "svg":
            self.out.append("\n[END FIGURE]\n")

    def handle_data(self, data: str) -> None:
        if not self.skip and data.strip():
            self.out.append(re.sub(r"\s+", " ", data))


def page_text(page: str) -> str:
    """The page as a reader meets it: no markup, no spec keys, tabs in order."""
    t = _Text()
    t.feed(page)
    return re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", "".join(t.out)).strip() + "\n"



def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("spec", type=Path)
    ap.add_argument("-o", "--out", type=Path, default=None)
    ap.add_argument("--check", action="store_true", help="run the checks, write nothing")
    ap.add_argument("--text", type=Path, default=None, help="also write the page as plain text, for the cold reader")
    ap.add_argument("--claims", type=Path, default=None, help="also write the page's checkable claims as JSON")
    a = ap.parse_args()
    spec = json.loads(a.spec.read_text(encoding="utf-8"))
    rep = Report()
    page = page_html(spec, a.spec.resolve().parent, rep, a.spec.name)
    if re.search(r"""(?:href|src)=["'](?:https?:)?//""", page):
        rep.err("page", "an href or src points off the page")
    lint_page(spec, rep)
    if a.text:
        a.text.write_text(page_text(page), encoding="utf-8")
    if a.claims:
        a.claims.write_text(json.dumps(claims_of(spec), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    out = a.out or a.spec.with_name(a.spec.name.replace(".spec.json", "") + ".html")
    if not a.check:
        out.write_text(page, encoding="utf-8")
    for w in rep.warnings:
        print(f"warning: {w}", file=sys.stderr)
    for e in rep.errors:
        print(f"ERROR: {e}", file=sys.stderr)
    plates = sum(len(t.get("plates", [])) for t in spec.get("tabs", []))
    figs = sum(1 for t in spec.get("tabs", []) for p in t.get("plates", []) if p.get("figure"))
    print(f"{'checked' if a.check else 'wrote ' + str(out)}: {plates} plates, {figs} figures, "
          f"{len(rep.ids)} anchors, {len(rep.links)} links, {len(rep.warnings)} warnings, {len(rep.errors)} errors")
    return 1 if rep.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
