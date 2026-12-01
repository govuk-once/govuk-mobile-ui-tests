#!/usr/bin/env python3
"""Checks the screens saved by run-accessibility.sh against WCAG 2.2 and builds
test-output/accessibility/report.html and accessibility.xml (JUnit).

Reads, from the folder given:
  screens.tsv                        number, screen name and flow for each screen
  screens/<number>/hierarchy.json    the screen's accessibility tree (maestro hierarchy)
  screens/<number>/screen.png        a screenshot of it

What it can check depends on what Maestro reports. On iOS that is each
element's label, text, value, link and position, but not its role (button,
heading, image). So tap targets are found from links and from the text our
flows tap on (flows/**/tapOn). What can't be checked automatically is listed
in the report for manual testing.

Account details from the environment (GOVUK_EMAIL, ...) are replaced with ****
in every text file of the folder before anything is read.

Called by run-accessibility.sh. Standard library only (Python 3.9+).
"""
import argparse
import html
import json
import math
import os
import re
import sys
from datetime import datetime

# WCAG 2.2 2.5.8 Target Size (Minimum), AA, in CSS pixels (= iOS points = Android dp)
MIN_TARGET = 24
# Platform guidance: Apple 44×44 pt, Android 48×48 dp (and WCAG 2.5.5, AAA: 44)
GUIDE_TARGET = {"ios": 44, "android": 48}
# iOS: elements entirely above this line are the system status bar
STATUS_BAR = 50
SECRETS = ("GOVUK_EMAIL", "GOVUK_PASSWORD", "GOVUK_TOTP_SECRET")
BOUNDS = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")
ANDROID_CONTROLS = ("Button", "CheckBox", "Switch", "RadioButton", "EditText", "Spinner", "SeekBar")
SEVERITIES = ("error", "warning", "advice")

CHECKS = [
    ("Screen exposes content", "1.3.1 Info and Relationships (A), 4.1.2 Name, Role, Value (A)",
     "The screen has at least one element a screen reader can read."),
    ("Accessible name", "4.1.2 Name, Role, Value (A)",
     "Every tap target has a name a screen reader can announce."),
    ("Target size", "2.5.8 Target Size (Minimum) (AA)",
     "Tap targets are at least 24×24, or spaced so a 24 circle around each doesn't touch another. "
     "Inline links in a sentence are exempt."),
    ("Target size guidance", "2.5.5 Target Size (Enhanced) (AAA); Apple and Android guidance",
     "Tap targets are at least 44×44 pt (iOS) or 48×48 dp (Android). Advice only."),
    ("Unique names", "2.4.4 Link Purpose (A), 2.4.6 Headings and Labels (AA)",
     "Tap targets on the same screen with the same name: check they do the same thing."),
    ("Label in name", "2.5.3 Label in Name (A)",
     "Android: a control's accessible name includes its visible text, so voice control works."),
    ("Focus not obscured", "2.4.11 Focus Not Obscured (Minimum) (AA)",
     "Tap targets that overlap, e.g. list rows under a sticky button: check the one underneath "
     "isn't hidden when it has focus. A warning when half or more of it is covered."),
    ("Text fits its control", "1.4.4 Resize Text (AA)",
     "Text inside a button or row stays inside it, e.g. with --large-text."),
]

MANUAL_CHECKS = [
    ("1.4.3 Contrast (Minimum), 1.4.11 Non-text Contrast", "Colours aren't in the accessibility tree. Check the screenshots with a contrast checker, in light and dark mode (--dark)."),
    ("1.3.1 Info and Relationships, 2.4.6 Headings", "Headings, buttons and images: iOS doesn't report roles to Maestro. Check with VoiceOver / TalkBack."),
    ("1.3.2 Meaningful Sequence, 2.4.3 Focus Order", "Swipe through each screen with VoiceOver / TalkBack and check the reading order."),
    ("1.4.4 Resize Text, 1.4.10 Reflow", "Run with --large-text, check that the journey still passes and that the screenshots show no cut-off or overlapping text."),
    ("1.3.4 Orientation", "Check the screens in landscape."),
    ("2.5.7 Dragging Movements", "Anything done by dragging can also be done with a single tap."),
    ("3.3.8 Accessible Authentication", "Sign-in (One Login, web): paste and password managers work, no memory test."),
]


def esc(text):
    return html.escape(str(text), quote=True)


def clean(text):
    return (text or "").replace("\xa0", " ").strip()


def mask_secrets(folder):
    values = [os.environ.get(name, "") for name in SECRETS]
    values = [v for v in values if len(v) >= 4]
    if not values:
        return
    for root, _, files in os.walk(folder):
        for name in files:
            if not name.endswith((".json", ".log", ".xml", ".txt", ".tsv", ".html")):
                continue
            path = os.path.join(root, name)
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError:
                continue
            masked = text
            for value in values:
                masked = masked.replace(value, "****")
            if masked != text:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(masked)


def tapped_texts(flows_dir):
    """Regexes of the text our flows tap on: these elements are tap targets."""
    found = set()
    for root, _, files in os.walk(flows_dir):
        for name in files:
            if not name.endswith(".yaml"):
                continue
            with open(os.path.join(root, name), encoding="utf-8") as f:
                text = f.read()
            found.update(re.findall(r'tapOn:[ \t]*"([^"]+)"', text))
            found.update(re.findall(r'tapOn:[ \t]*\n[ \t]+text:[ \t]*"([^"]+)"', text))
    patterns = []
    for text in sorted(found):
        if "${" in text:
            continue
        try:
            patterns.append(re.compile(text.replace("\\\\", "\\")))
        except re.error:
            patterns.append(re.compile(re.escape(text)))
    return patterns


def load_elements(path):
    with open(path, encoding="utf-8") as f:
        root = json.load(f)
    elements = []

    def walk(node, parent):
        a = node.get("attributes", {})
        m = BOUNDS.match(a.get("bounds") or "")
        rid = a.get("resource-id") or ""
        el = {
            "parent": parent,
            "children": [],
            # Android's status bar etc. (not the app), with everything inside it
            "system": rid.startswith("com.android.systemui")
                      or (parent is not None and elements[parent]["system"]),
            "box": tuple(int(v) for v in m.groups()) if m else (0, 0, 0, 0),
            "label": clean(a.get("accessibilityText")),
            "text": clean(a.get("text")),
            "title": clean(a.get("title")),
            "rid": rid,
            "clickable": a.get("clickable") == "true",
            "scrollable": a.get("scrollable") == "true",
            "cls": a.get("class") or "",
        }
        index = len(elements)
        elements.append(el)
        if parent is not None:
            elements[parent]["children"].append(index)
        for child in node.get("children", []):
            walk(child, index)

    walk(root, None)
    return elements


def name(el):
    return el["label"] or el["text"] or el["title"]


def area(box):
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1])


def contains(outer, inner):
    return outer[0] <= inner[0] and outer[1] <= inner[1] and outer[2] >= inner[2] and outer[3] >= inner[3]


def overlap_area(a, b):
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))


def descendant_name(elements, index):
    for child in elements[index]["children"]:
        found = name(elements[child]) or descendant_name(elements, child)
        if found:
            return found
    return ""


def distance_to_box(x, y, box):
    dx = max(box[0] - x, 0, x - box[2])
    dy = max(box[1] - y, 0, y - box[3])
    return math.hypot(dx, dy)


class Screen:
    def __init__(self, number, title, flow, folder, platform, scale, tap_patterns):
        self.number, self.title, self.flow = number, title, flow
        self.folder = folder
        self.platform, self.scale = platform, scale
        self.findings = []
        self.duplicate_of = None
        self.elements = []
        self.app = []
        self.targets = []
        self.width = self.height = 0
        self.error = ""
        path = os.path.join(folder, "hierarchy.json")
        try:
            self.elements = load_elements(path)
        except (OSError, ValueError) as e:
            self.error = f"Could not read the accessibility tree ({e.__class__.__name__}). See hierarchy.log."
            return
        self.width = max((el["box"][2] for el in self.elements), default=0)
        self.height = max((el["box"][3] for el in self.elements), default=0)
        self.app = [i for i, el in enumerate(self.elements) if self.on_screen(el)]
        self.targets = self.find_targets(tap_patterns)

    def on_screen(self, el):
        x1, y1, x2, y2 = el["box"]
        if area(el["box"]) == 0 or x2 <= 0 or y2 <= 0 or x1 >= self.width or y1 >= self.height:
            return False
        if el["system"]:
            return False
        return not (self.platform == "ios" and y2 <= STATUS_BAR)

    def signature(self):
        return tuple(sorted(name(self.elements[i]) for i in self.app if self.elements[i]["label"]))

    def find_targets(self, tap_patterns):
        found, controls = [], set()
        for i in self.app:
            el = self.elements[i]
            nm = name(el)
            link = el["rid"].startswith(("http://", "https://"))
            control = el["clickable"] or (self.platform == "android" and el["cls"].endswith(ANDROID_CONTROLS))
            tapped = bool(nm) and any(p.fullmatch(nm) for p in tap_patterns)
            if link or control:
                controls.add(i)
            if link or control or tapped:
                found.append(i)
        # A row and the text inside it can both match "Benefits.*": a tap on the
        # text lands on the row, so text inside a target is part of it. Links
        # and controls inside another target are targets of their own unless
        # they have the same name.
        # With large text, a button's text can spill outside the button, so
        # text with the button's name that overlaps it is part of it too.
        # `found` is in tree order, so a control comes before the text inside it.
        kept = []
        for i in found:
            el = self.elements[i]
            if any((contains(self.elements[k]["box"], el["box"])
                    and (i not in controls or not name(el) or name(self.elements[k]) == name(el)))
                   or (name(self.elements[k]) == name(el) and overlap_area(self.elements[k]["box"], el["box"]))
                   for k in kept):
                continue
            kept.append(i)
        return kept

    def spilling_text(self, index):
        """Labelled elements inside a target that stick out of it (cut-off text)."""
        outer = self.elements[index]["box"]
        stack, found = list(self.elements[index]["children"]), []
        while stack:
            j = stack.pop()
            inner = self.elements[j]["box"]
            if name(self.elements[j]) and area(inner) and not contains(outer, inner):
                found.append(j)
            stack.extend(self.elements[j]["children"])
        return found

    def is_inline_link(self, index):
        """A link inside a longer sentence (exempt from 2.5.8)."""
        el = self.elements[index]
        if not el["rid"].startswith(("http://", "https://")):
            return False
        own = name(el).lower()
        return any(j != index and own and own in name(other).lower() and len(name(other)) > len(own)
                   and contains(other["box"], el["box"])
                   for j, other in ((j, self.elements[j]) for j in self.app))

    def clipped(self, index):
        """Partly scrolled out of a list. Android then reports only the visible
        strip (e.g. 379×1 dp), so its size can't be judged on this screen."""
        box = self.elements[index]["box"]
        parent = self.elements[index]["parent"]
        while parent is not None:
            outer = self.elements[parent]
            if outer["scrollable"]:
                b = outer["box"]
                return not contains(b, box) or box[1] <= b[1] or box[3] >= b[3]
            parent = outer["parent"]
        return False

    def size(self, index):
        # Rounded, so 126 px at density 420 is 48 dp, not 47.99
        x1, y1, x2, y2 = self.elements[index]["box"]
        return round((x2 - x1) * self.scale, 1), round((y2 - y1) * self.scale, 1)

    def add(self, severity, check, message, index=None):
        element = ""
        if index is not None:
            element = name(self.elements[index]) or descendant_name(self.elements, index)
        self.findings.append({"severity": severity, "check": check, "message": message,
                              "element": element,
                              "box": self.elements[index]["box"] if index is not None else None})

    def audit(self):
        if self.error:
            self.add("error", "Screen could not be checked", self.error)
            return
        if not any(name(self.elements[i]) for i in self.app):
            self.add("error", "Screen exposes content",
                     "Nothing on this screen has a label or text, so a screen reader can't read it.")
            return
        unit = "pt" if self.platform == "ios" else "dp"
        guide = GUIDE_TARGET[self.platform]
        undersized = {i for i in self.targets if min(self.size(i)) < MIN_TARGET}
        for i in self.targets:
            el = self.elements[i]
            if not name(el) and not descendant_name(self.elements, i):
                self.add("error", "Accessible name",
                         "This tap target has no label or text, so a screen reader announces nothing useful.", i)
            if self.clipped(i):
                continue
            for j in self.spilling_text(i):
                self.add("warning", "Text fits its control",
                         f'"{name(self.elements[j])}" is bigger than the control it is in, so it is probably '
                         "cut off or overlapping. Check the screenshot.", i)
            if self.is_inline_link(i):
                continue
            w, h = self.size(i)
            size_text = f"{w:.0f}×{h:.0f} {unit}"
            if min(w, h) < MIN_TARGET:
                cx = (el["box"][0] + el["box"][2]) / 2
                cy = (el["box"][1] + el["box"][3]) / 2
                radius = MIN_TARGET / 2 / self.scale
                crowded = any(
                    distance_to_box(cx, cy, self.elements[j]["box"]) < radius
                    or (j in undersized and math.hypot(
                        cx - (self.elements[j]["box"][0] + self.elements[j]["box"][2]) / 2,
                        cy - (self.elements[j]["box"][1] + self.elements[j]["box"][3]) / 2) < 2 * radius)
                    for j in self.targets if j != i)
                if crowded:
                    self.add("error", "Target size",
                             f"{size_text}: smaller than 24×24 and too close to another target.", i)
                else:
                    self.add("warning", "Target size",
                             f"{size_text}: smaller than 24×24. Passes only through the spacing exception "
                             f"(nothing else within 12 {unit}); a larger target would be safer.", i)
            elif min(w, h) < guide:
                self.add("advice", "Target size guidance",
                         f"{size_text}: meets WCAG AA, but is under the {guide}×{guide} {unit} platform guidance.", i)
            if self.platform == "android" and el["text"] and el["label"] \
                    and el["text"].lower() not in el["label"].lower():
                self.add("warning", "Label in name",
                         f'Visible text "{el["text"]}" is not part of its accessible name "{el["label"]}".', i)
        by_name = {}
        for i in self.targets:
            nm = (name(self.elements[i]) or descendant_name(self.elements, i)).lower()
            if nm:
                by_name.setdefault(nm, []).append(i)
        for nm, group in by_name.items():
            if len(group) > 1:
                self.add("warning", "Unique names",
                         f"{len(group)} tap targets are called \"{name(self.elements[group[0]])}\". "
                         "Check they do the same thing, or give each a name that says where it goes.", group[0])
        # Targets that partly overlap, e.g. list rows under a sticky button.
        # The tree doesn't say which is on top, so this is for a person to check.
        for n, i in enumerate(self.targets):
            for j in self.targets[n + 1:]:
                a, b = self.elements[i]["box"], self.elements[j]["box"]
                shared = overlap_area(a, b)
                if not shared or contains(a, b) or contains(b, a):
                    continue
                # Later in the tree is drawn on top (e.g. sticky buttons after the list)
                under, over = (i, j) if i < j else (j, i)
                covered = shared / area(self.elements[under]["box"]) * 100
                self.add("warning" if covered >= 50 else "advice", "Focus not obscured",
                         f'{covered:.0f}% of it is under "{name(self.elements[over])}", so it is hidden there '
                         "and a tap on it may hit that instead. Check it can be scrolled clear, and isn't "
                         "hidden when it has focus (VoiceOver / TalkBack).", under)

    def counts(self):
        return {s: sum(1 for f in self.findings if f["severity"] == s) for s in SEVERITIES}


def read_screens(folder, platform, scale, tap_patterns):
    screens = []
    with open(os.path.join(folder, "screens.tsv"), encoding="utf-8") as f:
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 3:
                continue
            number, title, flow = parts[:3]
            screens.append(Screen(number, title, flow, os.path.join(folder, "screens", number),
                                  platform, scale, tap_patterns))
    previous = None
    for screen in screens:
        if previous is not None and not screen.error and not previous.error \
                and screen.signature() == previous.signature():
            screen.duplicate_of = previous.duplicate_of or previous.number
        else:
            screen.audit()
        previous = screen
    return screens


def failure_detail(folder):
    """Maestro's error and screenshot for the step that failed, from steps/."""
    message, shot = "", ""
    for root, _, files in os.walk(os.path.join(folder, "steps")):
        if "commands.json" in files:
            try:
                with open(os.path.join(root, "commands.json"), encoding="utf-8") as f:
                    for cmd in json.load(f):
                        error = (cmd.get("metadata") or {}).get("error") or {}
                        if error.get("message"):
                            message = error["message"]
            except (OSError, ValueError):
                pass
        for name in sorted(files):
            if name.endswith(".png") and os.path.basename(root) == "screenshots":
                shot = os.path.relpath(os.path.join(root, name), folder)
    return message, shot


def render_screen(screen):
    counts = screen.counts()
    head = f'<h2 id="s{esc(screen.number)}">{esc(screen.number)} {esc(screen.title)}</h2>' \
           f'<p class="muted">After {esc(screen.flow)}</p>'
    if screen.duplicate_of:
        return head + f'<p class="muted">Same as screen {esc(screen.duplicate_of)} (the app skipped a step for this account), so not checked again.</p>'
    boxes, rows = [], []
    for n, finding in enumerate(screen.findings, 1):
        if finding["box"] and screen.width and screen.height:
            x1, y1, x2, y2 = finding["box"]
            style = (f"left:{x1 / screen.width * 100:.2f}%;top:{y1 / screen.height * 100:.2f}%;"
                     f"width:{(x2 - x1) / screen.width * 100:.2f}%;height:{(y2 - y1) / screen.height * 100:.2f}%")
            boxes.append(f'<div class="box {finding["severity"]}" style="{style}"><span>{n}</span></div>')
        rows.append(f'<tr class="{finding["severity"]}"><td class="num">{n}</td>'
                    f'<td>{esc(finding["severity"].capitalize())}</td><td>{esc(finding["check"])}</td>'
                    f'<td>{esc(finding["element"])}</td><td>{esc(finding["message"])}</td></tr>')
    shot = os.path.join("screens", screen.number, "screen.png")
    picture = ""
    if os.path.exists(os.path.join(screen.folder, "screen.png")):
        picture = f'<div class="screen"><img class="shot" src="{esc(shot)}" alt="Screenshot of {esc(screen.title)}">{"".join(boxes)}</div>'
    if rows:
        table = ('<table><thead><tr><th>#</th><th>Severity</th><th>Check</th><th>Element</th><th>Detail</th></tr></thead>'
                 f'<tbody>{"".join(rows)}</tbody></table>')
    else:
        table = '<p class="pass">No problems found by the automated checks.</p>'
    summary = (f'<p class="muted">{len(screen.app)} elements on screen, {len(screen.targets)} tap targets · '
               f'{counts["error"]} errors, {counts["warning"]} warnings, {counts["advice"]} advice</p>')
    return head + summary + f'<div class="cols">{picture}<div class="findings">{table}</div></div>'


def build_html(screens, args, failing):
    totals = {s: sum(sc.counts()[s] for sc in screens) for s in SEVERITIES}
    checked = [s for s in screens if not s.duplicate_of]
    if args.failed_step or any(f["severity"] in failing for s in screens for f in s.findings):
        overall = "fail"
    elif totals["warning"]:
        overall = "warn"
    else:
        overall = "pass"
    overall_text = (f'{totals["error"]} errors, {totals["warning"]} warnings, {totals["advice"]} advice '
                    f'across {len(checked)} screens')
    rows = []
    for s in screens:
        c = s.counts()
        result = "Same as earlier screen" if s.duplicate_of else \
            f'{c["error"]} errors · {c["warning"]} warnings · {c["advice"]} advice'
        cls = "fail" if c["error"] else "warn" if c["warning"] else "skip" if s.duplicate_of else "pass"
        rows.append(f'<tr class="{cls}"><td><a href="#s{esc(s.number)}">{esc(s.number)} {esc(s.title)}</a></td>'
                    f'<td>{esc(result)}</td></tr>')
    failed = ""
    if args.failed_step:
        message, shot = failure_detail(args.folder)
        failed = (f'<div class="failure"><strong>The journey stopped:</strong> {esc(args.failed_step)} failed, '
                  'so later screens were not checked.'
                  + (f'<br>Maestro: {esc(message)}' if message else "")
                  + '<br><span class="muted">With accessibility settings on, this can be an accessibility problem '
                  "in itself (e.g. a control hidden or moved by large text). Maestro's output is in "
                  "steps/&lt;number&gt;/.</span>"
                  + (f'<br><img class="shot" src="{esc(shot)}" alt="Screenshot when the step failed">' if shot else "")
                  + "</div>")
    checks = "".join(f"<tr><td>{esc(c)}</td><td>{esc(w)}</td><td>{esc(d)}</td></tr>" for c, w, d in CHECKS)
    manual = "".join(f"<tr><td>{esc(w)}</td><td>{esc(d)}</td></tr>" for w, d in MANUAL_CHECKS)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Accessibility report</title>
<style>
body{{font-family:-apple-system,"Segoe UI",Arial,sans-serif;max-width:1100px;margin:24px auto;padding:0 16px;color:#1d2731;background:#fff;line-height:1.45}}
h1{{margin:0 0 4px}} h2{{margin:32px 0 2px;padding-top:16px;border-top:1px solid #d5dbe0}}
table{{border-collapse:collapse;width:100%;margin:8px 0}} th,td{{text-align:left;padding:6px 8px;border-bottom:1px solid #e3e7ea;vertical-align:top}}
th{{font-size:12px;text-transform:uppercase;color:#5b6670;letter-spacing:.04em}} .num{{text-align:right;white-space:nowrap;color:#5b6670}}
.pass{{color:#0b6b3a}} .fail{{color:#b3261e}} .warn{{color:#8a5a00}} .skip{{color:#8a949c}} .muted{{color:#6b757d;font-size:13px}}
tr.error td,tr.fail td{{background:#fdecea}} tr.warning td,tr.warn td{{background:#fff4dc}} tr.skip td{{color:#8a949c}}
.banner{{padding:12px 16px;border-radius:8px;font-weight:600;margin:12px 0}} .banner.pass{{background:#e6f4ec}} .banner.fail{{background:#fdecea}} .banner.warn{{background:#fff4dc}}
.failure{{background:#fdecea;border-left:4px solid #b3261e;padding:10px 12px;margin:8px 0}}
.cols{{display:flex;gap:20px;align-items:flex-start;flex-wrap:wrap}} .findings{{flex:1;min-width:300px}}
.screen{{position:relative;display:inline-block;line-height:0}} .shot{{width:300px;border:1px solid #d5dbe0;border-radius:8px}}
.box{{position:absolute;border:2px solid #8a949c;border-radius:3px;box-sizing:border-box}} .box span{{position:absolute;top:-10px;left:-10px;background:#8a949c;color:#fff;font-size:11px;line-height:18px;min-width:18px;text-align:center;border-radius:9px}}
.box.error{{border-color:#b3261e}} .box.error span{{background:#b3261e}} .box.warning{{border-color:#c77d00}} .box.warning span{{background:#c77d00}}
details summary{{cursor:pointer;color:#1d5f8a;margin:8px 0}}
</style></head><body>
<h1>Accessibility report</h1>
<p class="muted">{esc(datetime.now().strftime("%d %b %Y %H:%M"))} · {esc(args.platform)} · {esc(args.settings)} · {esc(args.journey)}</p>
<div class="banner {overall}">{esc(overall_text)}</div>
{failed}
<table><thead><tr><th>Screen</th><th>Result</th></tr></thead><tbody>{"".join(rows)}</tbody></table>
<details><summary>What the automated checks cover (WCAG 2.2)</summary>
<table><thead><tr><th>Check</th><th>WCAG</th><th>What it means</th></tr></thead><tbody>{checks}</tbody></table>
<p class="muted">Sizes are in iOS points / Android dp, which WCAG treats as CSS pixels. Only what is on screen is checked, not content further down a scrolling list.</p></details>
<details><summary>Still needs manual testing</summary>
<table><thead><tr><th>WCAG</th><th>How</th></tr></thead><tbody>{manual}</tbody></table></details>
{"".join(render_screen(s) for s in screens)}
</body></html>
"""


def build_junit(screens, args, failing):
    cases, failures = [], 0
    for s in screens:
        title = f"{s.number} {s.title}"
        bad = [f for f in s.findings if f["severity"] in failing]
        if s.duplicate_of:
            body = "<skipped/>"
        elif bad:
            failures += 1
            text = "\n".join(f'{f["severity"]}: {f["check"]}: {f["element"]}: {f["message"]}' for f in bad)
            body = f'<failure message="{esc(f"{len(bad)} accessibility problem(s)")}">{esc(text)}</failure>'
        else:
            body = ""
        cases.append(f'<testcase classname="accessibility" name="{esc(title)}" file="{esc(s.flow)}">{body}</testcase>')
    if args.failed_step:
        failures += 1
        cases.append(f'<testcase classname="accessibility" name="Journey" file="{esc(args.failed_step)}">'
                     f'<failure message="Step failed">{esc(args.failed_step)} failed</failure></testcase>')
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<testsuites><testsuite name="Accessibility" tests="{len(cases)}" failures="{failures}">'
            f'{"".join(cases)}</testsuite></testsuites>\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder")
    parser.add_argument("--platform", choices=("ios", "android"), default="ios")
    parser.add_argument("--scale", type=float, default=1.0, help="multiply positions by this to get pt/dp")
    parser.add_argument("--settings", default="Default settings")
    parser.add_argument("--journey", default="")
    parser.add_argument("--flows", default="flows")
    parser.add_argument("--failed-step", default="")
    args = parser.parse_args()

    fail_on = os.environ.get("A11Y_FAIL_ON", "error")
    failing = {"error": {"error"}, "warning": {"error", "warning"}}.get(fail_on, set())

    mask_secrets(args.folder)
    screens = read_screens(args.folder, args.platform, args.scale, tapped_texts(args.flows))

    with open(os.path.join(args.folder, "report.html"), "w", encoding="utf-8") as f:
        f.write(build_html(screens, args, failing))
    with open(os.path.join(args.folder, "accessibility.xml"), "w", encoding="utf-8") as f:
        f.write(build_junit(screens, args, failing))

    print("")
    print(f"=== Accessibility ({args.settings}) ===")
    for s in screens:
        if s.duplicate_of:
            print(f"  {s.number} {s.title}: same as screen {s.duplicate_of}")
            continue
        c = s.counts()
        print(f'  {s.number} {s.title}: {c["error"]} errors, {c["warning"]} warnings, {c["advice"]} advice')
        for f in s.findings:
            if f["severity"] != "advice":
                element = f' "{f["element"]}"' if f["element"] else ""
                print(f'      {f["severity"].upper()} {f["check"]}{element}: {f["message"]}')
    if args.failed_step:
        message = failure_detail(args.folder)[0]
        print(f"  Journey stopped: {args.failed_step} failed" + (f": {message}" if message else ""))
    bad = args.failed_step or any(f["severity"] in failing for s in screens for f in s.findings)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())