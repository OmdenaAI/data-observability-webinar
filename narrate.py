"""
narrate.py
----------
Reads a presenter script (slides/part3-script.md / part4-script.md) ALOUD, so
you can hear the talk delivered like a person and rehearse against it.

It uses macOS's built-in `say` command — offline, no app, no account. It speaks
the narration paragraphs, prints the `>` stage directions on screen as cues (it
does NOT read those out), and announces each slide.

  python narrate.py slides/part4-script.md            # play the whole thing
  python narrate.py slides/part4-script.md --step      # pause for Enter at each slide
  python narrate.py slides/part3-script.md --voice Samantha --rate 165
  python narrate.py slides/part4-script.md --dry        # print only, don't speak
  python narrate.py slides/part4-script.md --list       # list the slides

Nice macOS voices to try:  Samantha, Alex, Daniel (British), Karen (Australian),
or any "(Enhanced)/(Premium)" voice you've downloaded in System Settings ▸
Accessibility ▸ Spoken Content ▸ System Voice ▸ Manage Voices.

Tip: `--step` is the rehearsal mode — it reads one slide, then waits for you to
press Enter, so you can practise advancing and speaking along with it.
"""

import argparse
import os
import shutil
import subprocess
import sys


def parse_blocks(path):
    """
    Turn a script file into an ordered list of blocks:
      ("slide", title)  — a new slide heading
      ("cue",   text)   — a stage direction (printed, not spoken)
      ("say",   text)   — a narration paragraph (spoken)

    Headings, the intro/how-to preamble, code fences and HTML comments are
    skipped so only the real narration is read.
    """
    blocks = []
    para = []
    in_code = False
    started = False  # skip the "How to use this file" preamble before slide 1

    def flush():
        if para:
            text = " ".join(para).strip()
            if text:
                blocks.append(("say", text))
            para.clear()

    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.rstrip("\n")
            stripped = line.strip()

            if stripped.startswith("```"):
                flush()
                in_code = not in_code
                continue
            if in_code:
                continue

            # Slide heading — everything before the first one is preamble.
            if stripped.startswith("## "):
                flush()
                title = stripped.lstrip("#").strip().lstrip("▸").strip()
                blocks.append(("slide", title))
                started = True
                continue

            if not started:
                continue  # still in the preamble / title block

            if stripped.startswith("#"):  # other headings — skip
                flush()
                continue
            if stripped.startswith(">"):  # stage direction — a printed cue
                flush()
                cue = stripped.lstrip(">").strip()
                if cue.startswith("🎬"):  # the narrator adds its own marker
                    cue = cue[1:].strip()
                if cue:
                    blocks.append(("cue", cue))
                continue
            if stripped == "---" or stripped.startswith("<!--"):
                flush()
                continue

            if not stripped:  # blank line ends a paragraph
                flush()
            else:
                para.append(stripped)
    flush()
    return blocks


def speak(text, voice, rate, dry):
    prefix = "  🗣  "
    print(prefix + text)
    if dry:
        return
    cmd = ["say"]
    if voice:
        cmd += ["-v", voice]
    if rate:
        cmd += ["-r", str(rate)]
    cmd.append(text)
    try:
        subprocess.run(cmd, check=False)
    except FileNotFoundError:
        sys.exit("`say` not found — narrate.py needs macOS. Read the script instead.")


def main():
    ap = argparse.ArgumentParser(description="Read a presenter script aloud (macOS say).")
    ap.add_argument("script", help="path to a *-script.md file")
    ap.add_argument("--voice", default=None, help="macOS voice name (e.g. Samantha)")
    ap.add_argument("--rate", type=int, default=165, help="words per minute (default 165)")
    ap.add_argument("--step", action="store_true", help="pause for Enter at each slide")
    ap.add_argument("--dry", action="store_true", help="print only, don't speak")
    ap.add_argument("--list", action="store_true", help="list the slides and exit")
    args = ap.parse_args()

    if not os.path.exists(args.script):
        sys.exit(f"No such script: {args.script}")
    if not args.dry and not shutil.which("say"):
        print("(no `say` command — running in --dry mode)")
        args.dry = True

    blocks = parse_blocks(args.script)

    if args.list:
        n = 0
        for kind, text in blocks:
            if kind == "slide":
                n += 1
                print(f"  {n:>2}. {text}")
        return

    slide_no = 0
    for kind, text in blocks:
        if kind == "slide":
            slide_no += 1
            print(f"\n{'─' * 60}\n  ▸ SLIDE {slide_no}: {text}\n{'─' * 60}")
            if args.step and slide_no > 1:
                try:
                    input("    [Enter] for this slide…")
                except (EOFError, KeyboardInterrupt):
                    print("\nStopped.")
                    return
        elif kind == "cue":
            print(f"  🎬 {text}")
        elif kind == "say":
            speak(text, args.voice, args.rate, args.dry)

    print("\n  ✓ End of script.")


if __name__ == "__main__":
    main()
