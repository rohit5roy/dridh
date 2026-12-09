#!/usr/bin/env python3
"""The website's animations, from recordings of the real apps (./scripts/test-local.sh site-media runs it in Docker).

    site_media.py tui   --recording tui-recording.jsonl --steps steps.json --segments A:B[,C:D] --out feature-tui.gif
    site_media.py video --video desktop.mp4 --steps steps.json --segments A:B[,C:D] --out feature-desktop.gif

A segment runs from the step named A to the step named B (inclusive: a little after B is kept so its screen shows).
Steps come from the recording's own steps.json ("at": seconds into the recording). Each frame is shown for as long as
it was on screen, within limits, so the animation keeps the pace of the run without its waits. Nothing is staged: the
terminal frames are the screens tmux showed, the desktop frames the screens the app drew.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dridh/tests/e2e"))

SHORTEST, LONGEST = 1.5, 2.5  # seconds a screen stays: long enough to read, never a long wait
ASPECT = 1.6  # every animation the desktop app's shape (1280 x 800): the terminal's taller frames are cut at the bottom
AFTER_LAST = 2.5  # seconds kept after a segment's last step, so its screen is seen


def steps_at(path: Path) -> dict[str, float]:
    data = json.loads(path.read_text())
    steps = data["steps"] if isinstance(data, dict) else data
    return {s.get("step") or s.get("name"): float(s["at"]) for s in steps if "at" in s}


def windows(spec: str, at: dict[str, float]) -> list[tuple[float, float]]:
    found = []
    for part in spec.split(","):
        first, last = part.split(":")
        missing = [name for name in (first, last) if name not in at]
        if missing:
            raise SystemExit(f"no time recorded for step(s) {missing}; recorded: {sorted(at)}")
        found.append((at[first] - 1.0, at[last] + AFTER_LAST))
    return found


def paced(frames: list[tuple[float, Path]], spans: list[tuple[float, float]], gap: float = 0.0) -> list[tuple[Path, float]]:
    """The frames inside the spans, each with how long it shows: until the next frame, within SHORTEST..LONGEST. With a
    gap, frames closer than that to the one kept before are left out (a spinner or a smooth scroll: every frame differs)."""
    shown: list[tuple[Path, float]] = []
    for start, end in spans:
        inside: list[tuple[float, Path]] = []
        for t, f in frames:
            if start <= t <= end and (not inside or t - inside[-1][0] >= gap):
                inside.append((t, f))
        for (t, frame), (following, _) in zip(inside, [*inside[1:], (end, None)]):
            shown.append((frame, min(LONGEST, max(SHORTEST, following - t))))
    if not shown:
        raise SystemExit("no frames in the chosen segments")
    shown[-1] = (shown[-1][0], 3.0)  # the last screen stays a moment before the loop starts again
    return shown


def assemble(shown: list[tuple[Path, float]], out: Path, width: int, work: Path) -> None:
    listing = work / "frames.txt"
    lines = []
    for frame, seconds in shown:
        lines += [f"file '{frame}'", f"duration {seconds:.3f}"]
    lines.append(f"file '{shown[-1][0]}'")  # the concat demuxer ignores the last duration without this
    listing.write_text("\n".join(lines) + "\n")
    palette = work / "palette.png"
    scale = f"crop=iw:'min(ih,trunc(iw/{ASPECT}/2)*2)':0:0,scale={width}:-2:flags=lanczos"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(listing),
                    "-vf", f"{scale},palettegen=max_colors=128:stats_mode=diff", str(palette)], check=True)
    raw = work / "raw.gif"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(listing), "-i", str(palette),
                    "-lavfi", f"{scale}[x];[x][1:v]paletteuse=dither=none:diff_mode=rectangle", "-vsync", "vfr", str(raw)],
                   check=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    if shutil.which("gifsicle"):
        subprocess.run(["gifsicle", "-O3", "--lossy=30", "--loopcount=forever", str(raw), "-o", str(out)], check=True)
    else:
        shutil.copyfile(raw, out)
    total = sum(seconds for _, seconds in shown)
    print(f"{out.name}: {len(shown)} frames, {total:.0f} s, {out.stat().st_size / 1e6:.1f} MB")


# ------------------------------------------------------------------------------------------------- terminal


def render_cells(ansi: str, path: Path, columns: tuple[int, int], rows: int | tuple[int, int], size: int = 15) -> None:
    """One terminal frame, drawn cell by cell at the size it is read at (no scaling of text)."""
    from PIL import Image, ImageDraw, ImageFont
    from tui_smoke import DEFAULT_BG, parse_ansi

    top_row, rows = (0, rows) if isinstance(rows, int) else rows
    mono = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
    regular, bold = ImageFont.truetype(mono, size), ImageFont.truetype(mono.replace(".ttf", "-Bold.ttf"), size)
    sans = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    braille = ImageFont.truetype(str(sans), size) if sans.is_file() else regular
    cell_w, cell_h, pad = round(regular.getlength("M")), round(size * 1.3), 12
    emoji_path = Path("/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf")  # a colour bitmap font: drawn at 109 px, scaled
    emoji_font = ImageFont.truetype(str(emoji_path), 109) if emoji_path.is_file() else None
    first, last = columns
    image = Image.new("RGB", ((last - first) * cell_w + 2 * pad, (rows - top_row) * cell_h + 2 * pad), DEFAULT_BG)
    draw = ImageDraw.Draw(image)
    for y, row in enumerate(parse_ansi(ansi)[top_row:rows]):
        x = -1
        for ch, fg, bg, is_bold in row:
            x += 1
            wide = ord(ch) > 0xFFFF  # an emoji (the robot of Dridh's own decisions) covers two cells
            if x < first or x >= last:
                x += wide
                continue
            left, top = pad + (x - first) * cell_w, pad + y * cell_h
            if wide:
                x += 1
                if emoji_font is not None:
                    box = emoji_font.getbbox(ch)
                    glyph = Image.new("RGBA", (box[2] - box[0], box[3] - box[1]), (0, 0, 0, 0))
                    ImageDraw.Draw(glyph).text((-box[0], -box[1]), ch, font=emoji_font, embedded_color=True)
                    side = min(cell_w * 2, cell_h) - 2
                    glyph = glyph.resize((side, round(side * glyph.height / glyph.width)))
                    image.paste(glyph, (left, top + (cell_h - glyph.height) // 2), glyph)
                    continue
                ch = "●"
            if bg != DEFAULT_BG:
                draw.rectangle([left, top, left + cell_w - 1, top + cell_h - 1], fill=bg)
            if ch in "█▀▄":
                half = {"█": (0, cell_h), "▀": (0, cell_h // 2), "▄": (cell_h // 2, cell_h)}[ch]
                draw.rectangle([left, top + half[0], left + cell_w - 1, top + half[1] - 1], fill=fg)
            elif not ch.isspace():
                face = braille if "\u2800" <= ch <= "\u28ff" else bold if is_bold else regular
                draw.text((left, top + (cell_h - size) // 2), ch, font=face, fill=fg)
    image.save(path)


def tui(args: argparse.Namespace) -> None:
    from tui_smoke import HEIGHT, PANEL_HEADER, WIDTH

    spans = windows(args.segments, steps_at(Path(args.steps)))
    half = WIDTH // 2
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        frames: list[tuple[float, Path]] = []
        with Path(args.recording).open(encoding="utf-8") as lines:
            for n, line in enumerate(lines):
                record = json.loads(line)
                if not any(start <= record["t"] <= end for start, end in spans):
                    continue
                text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", record["ansi"])
                # Dridh's panel (the right half) while it is open; the left half while Dridh has the terminal for a typed
                # confirmation. Screens between them (the test closing the panel to type its next command) are left out:
                # the frame before stays until the next one, so the panel goes from view to view.
                if PANEL_HEADER.search(text):
                    columns = (half, WIDTH)
                elif "Type exactly" in text:
                    columns = (0, half)
                else:
                    continue
                frame = work / f"{n:06d}.png"
                render_cells(record["ansi"], frame, columns, HEIGHT)
                frames.append((record["t"], frame))
        assemble(paced(frames, spans), Path(args.out), args.width, work)


def still(args: argparse.Namespace) -> None:
    """A screenshot for the site from a saved terminal screen (.ansi): Dridh's panel, or the whole terminal (--whole),
    drawn at twice the size and scaled to --width; blank rows at the bottom are left out."""
    from PIL import Image
    from tui_smoke import WIDTH

    ansi = Path(args.ansi).read_text(encoding="utf-8")
    if args.recording:  # the panel a few seconds after the step: notices that pop up when it opens have gone
        from tui_smoke import PANEL_HEADER

        at = steps_at(Path(args.steps))[Path(args.ansi).stem] + args.later
        with Path(args.recording).open(encoding="utf-8") as frames:
            shown = [r for r in map(json.loads, frames) if r["t"] <= at
                     and PANEL_HEADER.search(re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", r["ansi"]))]
        if shown:
            ansi = shown[-1]["ansi"]
    lines = [re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", line) for line in ansi.splitlines()]
    start = 0 if args.whole else min((line.find("Dridh ") for line in lines[:4] if "Dridh " in line and "Overview" in line), default=WIDTH // 2)
    window = (max(0, start - 1), WIDTH)
    # long runs of blank rows (the space above the panel's pinned next step) become one
    kept, blank = [], 0
    for line in ansi.splitlines():
        blank = blank + 1 if not re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", line)[window[0]:].strip() else 0
        if blank <= 1:
            kept.append(line)
    ansi = "\n".join(kept)
    lines = [re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", line) for line in kept]
    used = [n for n, line in enumerate(lines) if line[window[0]:].strip()]
    rows = (0, min(len(lines), (used[-1] + 2) if used else len(lines), args.rows or len(lines)))
    with tempfile.TemporaryDirectory() as tmp:
        drawn = Path(tmp) / "still.png"
        render_cells(ansi, drawn, window, rows, size=30)
        image = Image.open(drawn)
        out = Path(args.out)
        image.resize((args.width, round(image.height * args.width / image.width)), Image.LANCZOS).save(out, optimize=True)
        print(f"{out.name}: {args.width}x{round(image.height * args.width / image.width)}, from {Path(args.ansi).name}")


# -------------------------------------------------------------------------------------------------- desktop


def video(args: argparse.Namespace) -> None:
    spans = windows(args.segments, steps_at(Path(args.steps)))
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        frames: list[tuple[float, Path]] = []
        for index, (start, end) in enumerate(spans):
            folder = work / f"span{index}"
            folder.mkdir()
            # the frames that differ from the one before, with the time each was drawn
            # showinfo reports each frame's time at the info level
            probe = subprocess.run(["ffmpeg", "-loglevel", "info", "-nostats", "-ss", f"{max(0.0, start):.2f}", "-to", f"{end:.2f}",
                                    "-copyts", "-i", args.video, "-vf", "mpdecimate=hi=768:lo=320:frac=0.1,showinfo",
                                    "-vsync", "vfr", "-frame_pts", "1", str(folder / "%d.png")],
                                   capture_output=True, text=True, check=True)
            times = [float(part.split("pts_time:")[1].split()[0]) for part in probe.stderr.splitlines() if "pts_time:" in part]
            pictures = sorted(folder.glob("*.png"), key=lambda p: int(p.stem))
            frames += list(zip(times, pictures, strict=False))
        assemble(paced(frames, spans, gap=args.gap), Path(args.out), args.width, work)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="kind", required=True)
    each = sub.add_parser("still")
    each.add_argument("--ansi", required=True)
    each.add_argument("--out", required=True)
    each.add_argument("--width", type=int, default=1400)
    each.add_argument("--whole", action="store_true", help="the whole terminal, not only Dridh's panel")
    each.add_argument("--recording", help="tui-recording.jsonl: take the screen --later seconds after the step instead")
    each.add_argument("--steps", help="steps.json with the steps' times (with --recording)")
    each.add_argument("--later", type=float, default=6.0)
    each.add_argument("--rows", type=int, help="at most this many terminal rows, from the top (a long document's view)")
    for kind in ("tui", "video"):
        each = sub.add_parser(kind)
        each.add_argument("--recording" if kind == "tui" else "--video", required=True)
        each.add_argument("--steps", required=True)
        each.add_argument("--segments", required=True)
        each.add_argument("--out", required=True)
        each.add_argument("--width", type=int, default=1000)
        each.add_argument("--gap", type=float, default=SHORTEST if kind == "video" else 0.0,
                          help="least seconds between frames kept (a recording's smooth scrolling becomes one screen per step)")
    args = parser.parse_args()
    {"tui": tui, "video": video, "still": still}[args.kind](args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
