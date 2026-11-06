"""Capture actual subprocess output as asciicast v2, then render an MP4 and GIF.

Requires the project's Pillow dependency and an ffmpeg executable. No screen access,
cloud video service, or additional Python package is needed.
"""

import argparse
import json
import math
import os
import re
import selectors
import shlex
import shutil
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

WIDTH, HEIGHT = 1280, 800
COLS, ROWS = 104, 23
FPS = 8


def font_path():
    candidates = [
        "/System/Library/Fonts/Menlo.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationMono-Regular.ttf",
        "C:/Windows/Fonts/consola.ttf",
    ]
    return next((p for p in candidates if Path(p).exists()), None)


class Capture:
    def __init__(self, output):
        self.output = output
        self.started = time.monotonic()
        self.events = []
        self.chapters = []

    def emit(self, text):
        self.events.append([round(time.monotonic() - self.started, 4), "o", text])

    def command(self, title, command, hold):
        chapter = {
            "title": title,
            "start": round(time.monotonic() - self.started, 4),
            "command": command,
        }
        self.emit("\x1b[2J\x1b[H")
        self.emit(f"# {title}\r\n\r\n$ ")
        # Command echo is presented like a typed terminal command. Output is unmodified.
        for char in shlex.join(command):
            self.emit(char)
            time.sleep(0.008)
        self.emit("\r\n")
        env = {
            **os.environ,
            "PYTHONUNBUFFERED": "1",
            "NO_COLOR": "1",
            "TERM": "dumb",
            "PY_COLORS": "0",
        }
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env
        )
        assert process.stdout is not None
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while selector.get_map():
                for key, _ in selector.select(timeout=0.1):
                    data = os.read(key.fileobj.fileno(), 8192)
                    if data:
                        self.emit(data.decode("utf-8", errors="replace"))
                    else:
                        selector.unregister(key.fileobj)
        code = process.wait()
        chapter["exit_code"] = code
        chapter["completed"] = round(time.monotonic() - self.started, 4)
        self.emit(f"\r\n[command exited {code}]\r\n")
        self.chapters.append(chapter)
        print(f"Captured: {title} (exit {code})", flush=True)
        if code:
            self.save()
            raise RuntimeError(f"Demo command failed: {shlex.join(command)}")
        time.sleep(hold)

    def save(self):
        duration = round(time.monotonic() - self.started, 3)
        self.emit("")
        header = {
            "version": 2,
            "width": COLS,
            "height": ROWS,
            "timestamp": int(time.time()),
            "duration": duration,
            "title": "Secret Filter Eval - actual local demo",
            "env": {"TERM": "dumb", "SHELL": "scripted subprocess capture"},
        }
        path = self.output / "demo.cast"
        path.write_text(
            json.dumps(header)
            + "\n"
            + "".join(json.dumps(event, ensure_ascii=True) + "\n" for event in self.events)
        )
        manifest = {
            "captured_at": datetime.now(UTC).isoformat(),
            "duration_seconds": duration,
            "chapters": self.chapters,
            "capture_method": "Actual subprocess stdout/stderr, rendered as a terminal replay",
            "editing": (
                "Command echo and reading pauses added; command output and results unchanged"
            ),
            "source_commit": subprocess.check_output(
                ["git", "rev-parse", "HEAD"], text=True
            ).strip(),
            "working_tree_dirty": bool(
                subprocess.check_output(["git", "status", "--porcelain"], text=True).strip()
            ),
        }
        (self.output / "capture.json").write_text(json.dumps(manifest, indent=2) + "\n")
        return duration


class Terminal:
    def __init__(self):
        self.lines = [""]
        self.column = 0

    def feed(self, text):
        if "\x1b[2J\x1b[H" in text:
            self.lines, self.column = [""], 0
            text = text.rsplit("\x1b[2J\x1b[H", 1)[1]
        text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text)
        for char in text:
            if char == "\r":
                self.column = 0
            elif char == "\n":
                self.lines.append("")
                self.column = 0
            elif char == "\b":
                self.column = max(0, self.column - 1)
            elif ord(char) >= 32:
                if self.column >= COLS:
                    self.lines.append("")
                    self.column = 0
                line = self.lines[-1].ljust(self.column)
                self.lines[-1] = line[: self.column] + char + line[self.column + 1 :]
                self.column += 1
        self.lines = self.lines[-ROWS:]


def render(output: Path, duration: float):
    executable = shutil.which("ffmpeg")
    if not executable:
        raise RuntimeError("ffmpeg is required to render the recording")
    capture = json.loads((output / "capture.json").read_text())
    events = [json.loads(line) for line in (output / "demo.cast").read_text().splitlines()[1:]]
    face = font_path()
    normal = ImageFont.truetype(face, 18) if face else ImageFont.load_default(size=18)
    small = ImageFont.truetype(face, 14) if face else ImageFont.load_default(size=14)
    title = ImageFont.truetype(face, 26) if face else ImageFont.load_default(size=26)
    encoder = subprocess.Popen(
        [
            executable,
            "-y",
            "-loglevel",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{WIDTH}x{HEIGHT}",
            "-r",
            str(FPS),
            "-i",
            "pipe:0",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(output / "demo.mp4"),
        ],
        stdin=subprocess.PIPE,
    )
    terminal, cursor = Terminal(), 0
    try:
        for index in range(math.ceil(duration * FPS)):
            moment = index / FPS
            while cursor < len(events) and events[cursor][0] <= moment:
                terminal.feed(events[cursor][2])
                cursor += 1
            chapter_index = max(
                (i for i, c in enumerate(capture["chapters"]) if c["start"] <= moment), default=0
            )
            chapter = capture["chapters"][chapter_index]
            canvas = Image.new("RGB", (WIDTH, HEIGHT), "#080f1c")
            draw = ImageDraw.Draw(canvas)
            draw.text((42, 21), "SECRET FILTER EVAL", font=title, fill="#f1f5f9")
            draw.rounded_rectangle((915, 23, 1238, 56), radius=10, fill="#12372f")
            draw.text((933, 31), "ACTUAL LOCAL COMMAND OUTPUT", font=small, fill="#6ee7b7")
            draw.rounded_rectangle(
                (38, 82, 1242, 737), radius=14, fill="#101b2e", outline="#263750"
            )
            for x, color in [(61, "#fb7185"), (84, "#fbbf24"), (107, "#34d399")]:
                draw.ellipse((x, 99, x + 11, 110), fill=color)
            draw.text(
                (146, 96),
                "localhost only  |  synthetic fixtures  |  scripted model replies",
                font=small,
                fill="#94a3b8",
            )
            for row, line in enumerate(terminal.lines):
                color = "#d8e2f1"
                if line.startswith(("$ ", "# ")):
                    color = "#67e8f9"
                elif "PASS:" in line or "passed" in line or "[command exited 0]" in line:
                    color = "#6ee7b7"
                draw.text((61, 127 + row * 25), line, font=normal, fill=color)
            draw.text(
                (42, 752),
                f"{chapter_index + 1:02d}/04  {chapter['title']}",
                font=small,
                fill="#cbd5e1",
            )
            elapsed = f"{int(moment) // 60:02d}:{int(moment) % 60:02d}"
            total = f"{int(duration) // 60:02d}:{int(duration) % 60:02d}"
            draw.text((1110, 752), f"{elapsed} / {total}", font=small, fill="#94a3b8")
            draw.rectangle((0, HEIGHT - 5, int(WIDTH * moment / duration), HEIGHT), fill="#2dd4bf")
            assert encoder.stdin is not None
            encoder.stdin.write(canvas.tobytes())
    finally:
        if encoder.stdin:
            encoder.stdin.close()
        code = encoder.wait()
    if code:
        raise RuntimeError("Video encoding failed")
    subprocess.run(
        [
            executable,
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(output / "demo.mp4"),
            "-filter_complex",
            "fps=4,scale=960:-1:flags=lanczos,split[a][b];"
            "[a]palettegen=max_colors=64:stats_mode=diff[p];"
            "[b][p]paletteuse=dither=none:diff_mode=rectangle",
            "-loop",
            "0",
            str(output / "demo.gif"),
        ],
        check=True,
    )
    print(f"Rendered {duration:.1f}s MP4 and GIF at {output}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("docs/demo"))
    parser.add_argument("--render-only", action="store_true")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    if args.render_only:
        duration = json.loads((args.output / "capture.json").read_text())["duration_seconds"]
    else:
        if (args.output / "demo.cast").exists():
            parser.error("Recording already exists; use a new --output directory")
        run = Path("artifacts") / datetime.now(UTC).strftime("demo-%Y%m%dT%H%M%S%fZ")
        capture = Capture(args.output)
        capture.command(
            "Framework versions and experiment scope",
            [".venv/bin/python", "scripts/demo_evidence.py", "environment"],
            hold=5,
        )
        capture.command(
            "Run both real frameworks against the local mock",
            [
                ".venv/bin/secret-filter-eval",
                "run",
                "--config",
                "configs/smoke.toml",
                "--output",
                str(run),
            ],
            hold=6,
        )
        capture.command(
            "Inspect actual request bodies: block, leak, replacement",
            [
                ".venv/bin/python",
                "scripts/demo_evidence.py",
                "check",
                "--run",
                str(run),
                "--output",
                str(args.output / "evidence.json"),
            ],
            hold=12,
        )
        capture.command(
            "Run the automated verification suite",
            [
                ".venv/bin/python",
                "-m",
                "pytest",
                "-q",
                "--color=no",
            ],
            hold=7,
        )
        duration = capture.save()
    render(args.output, duration)


if __name__ == "__main__":
    main()
