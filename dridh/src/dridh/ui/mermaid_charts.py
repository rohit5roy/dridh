"""Text drawings of the Mermaid charts Dridh's research reports use, for terminal readers: ``xychart-beta`` (bars, lines,
horizontal), ``pie``, ``timeline``, ``gantt`` and ``quadrantChart``.

Each function takes the diagram's lines (the first names the type) and returns the drawing, or ``None`` when it does not
understand them, so the caller keeps the Mermaid source. The source in the document stays canonical: these are reading
aids. Only the syntax Dridh writes is parsed; anything else falls back to the source.
"""

from __future__ import annotations

import datetime as dt
import re

WIDTH = 40
GLYPHS = ("█", "▒", "░", "▓")


def _number(text: str) -> float:
    return float(text.strip())


def _list(text: str) -> list[str]:
    inner = text.strip()
    if not (inner.startswith("[") and inner.endswith("]")):
        raise ValueError(text)
    return [item.strip().strip('"') for item in inner[1:-1].split(",") if item.strip()]


def _title(line: str) -> str:
    return line.split(None, 1)[1].strip().strip('"') if len(line.split(None, 1)) > 1 else ""


# --------------------------------------------------------------------------- xychart-beta

def xychart(lines: list[str]) -> str | None:
    horizontal = "horizontal" in lines[0].split()
    title, categories, axis_name = "", [], ""
    series: list[tuple[str, list[float]]] = []
    for raw in lines[1:]:
        line = raw.strip()
        if line.startswith("title"):
            title = _title(line)
        elif line.startswith("x-axis"):
            categories = _list(line[len("x-axis"):])
        elif line.startswith("y-axis"):
            found = re.match(r'y-axis\s+"([^"]*)"', line)
            axis_name = found.group(1) if found else ""
        elif line.startswith(("bar", "line")):
            kind, values = line.split(None, 1)
            series.append((kind, [_number(v) for v in _list(values)]))
    if not categories or not series or any(len(values) != len(categories) for _, values in series):
        return None
    low = min(0.0, *(v for _, values in series for v in values))
    high = max(0.0, *(v for _, values in series for v in values))
    span = (high - low) or 1.0
    zero = round(WIDTH * (0 - low) / span)
    label = max(len(c) for c in categories)
    out = [title] if title else []
    if axis_name:
        out.append(f"({axis_name})")
    marks = [("·" if kind == "line" else GLYPHS[index % len(GLYPHS)]) for index, (kind, _) in enumerate(series)]
    for row, category in enumerate(categories):
        for index, (_kind, values) in enumerate(series):
            value = values[row]
            cells = round(WIDTH * abs(value) / span)
            if value >= 0:
                bar = " " * zero + marks[index] * cells
            else:
                bar = " " * (zero - cells) + marks[index] * cells
            name = category if index == 0 else ""
            out.append(f"{name.ljust(label)} │{bar.ljust(WIDTH)} {_shown(value)}")
        if len(series) > 1 and row < len(categories) - 1:
            out.append(f"{''.ljust(label)} │")
    if len(series) > 1:
        out.append("")
        out.append("   ".join(f"{marks[i]} {'line' if kind == 'line' else 'bar'} {i + 1}" for i, (kind, _) in enumerate(series)))
    if horizontal and low < 0:
        out.append("Bars left of the zero line are below zero.")
    return "\n".join(out)


def _shown(value: float) -> str:
    return f"{value:g}"


# --------------------------------------------------------------------------- pie

def pie(lines: list[str]) -> str | None:
    head = lines[0].strip()
    title = head[len("pie"):].strip()
    title = title[len("title"):].strip() if title.startswith("title") else title
    slices = []
    for raw in lines[1:]:
        found = re.match(r'\s*"([^"]+)"\s*:\s*([0-9.]+)\s*$', raw)
        if found:
            slices.append((found.group(1), float(found.group(2))))
        elif raw.strip().startswith("title"):
            title = _title(raw.strip())
    total = sum(v for _, v in slices)
    if not slices or total <= 0:
        return None
    label = max(len(n) for n, _ in slices)
    out = [title] if title else []
    for name, value in slices:
        share = value / total
        out.append(f"{name.ljust(label)} │{('█' * round(WIDTH * share)).ljust(WIDTH)} {_shown(value)} ({share:.0%})")
    return "\n".join(out)


# --------------------------------------------------------------------------- timeline

def timeline(lines: list[str]) -> str | None:
    title, events = "", []
    for raw in lines[1:]:
        line = raw.strip()
        if line.startswith("title"):
            title = _title(line)
        elif ":" in line:
            when, what = line.split(":", 1)
            events.append((when.strip(), what.strip()))
    if not events:
        return None
    width = max(len(w) for w, _ in events)
    out = [title] if title else []
    for index, (when, what) in enumerate(events):
        out.append(f"{when.rjust(width)} ●─ {what}")
        if index < len(events) - 1:
            out.append(f"{''.rjust(width)} │")
    return "\n".join(out)


# --------------------------------------------------------------------------- gantt

def gantt(lines: list[str]) -> str | None:
    title, tasks = "", []
    dated_axis = True
    for raw in lines[1:]:
        line = raw.strip()
        if line.startswith("title"):
            title = _title(line)
        elif line.startswith("axisFormat"):
            dated_axis = "%Y" in line
        elif line.startswith(("dateFormat", "section", "excludes")):
            continue
        elif ":" in line:
            name, spec = line.split(":", 1)
            parts = [p.strip() for p in spec.split(",")]
            if len(parts) != 3:
                return None
            tasks.append((name.strip(), parts[0], parts[1], parts[2]))
    if not tasks:
        return None
    spans: dict[str, tuple[dt.date, dt.date]] = {}
    for _name, task_id, start, length in tasks:
        if start.startswith("after "):
            begin = max(spans[ref][1] for ref in start.split()[1:])
        else:
            begin = dt.date.fromisoformat(start)
        if re.fullmatch(r"\d+d", length):
            end = begin + dt.timedelta(days=int(length[:-1]))
        else:
            end = dt.date.fromisoformat(length)
        spans[task_id] = (begin, end)
    first = min(b for b, _ in spans.values())
    last = max(e for _, e in spans.values())
    total = max(1, (last - first).days)
    label = max(len(name) for name, *_ in tasks)
    out = [title] if title else []
    for name, task_id, *_ in tasks:
        begin, end = spans[task_id]
        offset = round(WIDTH * (begin - first).days / total)
        cells = max(1, round(WIDTH * (end - begin).days / total))
        days = (end - begin).days
        out.append(f"{name.ljust(label)} │{(' ' * offset + '█' * cells).ljust(WIDTH)} {days} day{'s' if days != 1 else ''}")
    if dated_axis:
        out.append(f"{''.ljust(label)}  {first.isoformat()}{last.isoformat().rjust(WIDTH - 10)}")
    else:
        out.append(f"{''.ljust(label)}  day 0{('day ' + str(total)).rjust(WIDTH - 5)}")
    return "\n".join(out)


# --------------------------------------------------------------------------- quadrantChart

def quadrant(lines: list[str]) -> str | None:
    title, x_axis, y_axis, quadrants, items = "", ("", ""), ("", ""), {}, []
    for raw in lines[1:]:
        line = raw.strip()
        if line.startswith("title"):
            title = _title(line)
        elif line.startswith(("x-axis", "y-axis")):
            ends = line.split(None, 1)[1].split("-->")
            pair = (ends[0].strip(), ends[1].strip() if len(ends) > 1 else "")
            if line.startswith("x-axis"):
                x_axis = pair
            else:
                y_axis = pair
        elif re.match(r"quadrant-[1-4]\s", line):
            quadrants[int(line[9])] = line.split(None, 1)[1].strip()
        else:
            found = re.match(r"(.+?):\s*\[\s*([0-9.]+)\s*,\s*([0-9.]+)\s*\]", line)
            if found:
                items.append((found.group(1).strip(), float(found.group(2)), float(found.group(3))))
    if not items:
        return None
    cols, rows = 41, 15
    grid = [[" "] * cols for _ in range(rows)]
    for r in range(rows):
        grid[r][cols // 2] = "│"
    for c in range(cols):
        grid[rows // 2][c] = "┼" if c == cols // 2 else "─"
    for number, (_, x, y) in enumerate(items, start=1):
        c, r = min(cols - 1, round(x * (cols - 1))), min(rows - 1, round((1 - y) * (rows - 1)))
        mark = str(number) if number < 10 else "*"
        grid[r][c] = mark
    out = [title] if title else []
    corner = lambda n: quadrants.get(n, "")  # noqa: E731 - 1 top right, 2 top left, 3 bottom left, 4 bottom right
    out.append(f"  {y_axis[1]} ▲")
    out.append(f"  {corner(2)[:18].ljust(20)}{corner(1)[:20].rjust(cols - 20)}")
    out += ["  " + "".join(row) for row in grid]
    out.append(f"  {corner(3)[:18].ljust(20)}{corner(4)[:20].rjust(cols - 20)}")
    out.append(f"  {y_axis[0]} ▼   ◀ {x_axis[0]} · {x_axis[1]} ▶")
    out.append("")
    out += [f"  {n if n < 10 else '*'} {name} ({x:.2f}, {y:.2f})" for n, (name, x, y) in enumerate(items, start=1)]
    return "\n".join(out)


DRAWERS = {"xychart-beta": xychart, "pie": pie, "timeline": timeline, "gantt": gantt, "quadrantChart": quadrant}
