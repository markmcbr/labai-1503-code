"""
lab_start.py - the setup checklist for people doing the lab.

Start it from the repo root with:   .\\lab.cmd start
                                     python scripts/lab_start.py

It shows the setup steps with a status for each. Press Enter to run the next one, or
type a step number. The ACI fabric bootstrap takes several minutes, so it starts in the
background as soon as the ACI password has been tested, and its progress shows on this
screen while you do the other steps. Nothing on the screen ever shows a secret.

The steps live in lab_setup_core.py; this file only draws them. The full test menu
(.\\lab.cmd) is for troubleshooting.
"""
from __future__ import annotations

import getpass
import os
import sys
from pathlib import Path

try:
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table
except ImportError:
    print("This needs the 'rich' package. Run:  powershell -ExecutionPolicy Bypass -File scripts\\setup.ps1")
    sys.exit(1)

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lab_setup_core as core  # noqa: E402
from lab_setup_core import BLOCKED, DONE, FAILED, PENDING, RUNNING, Status, Step  # noqa: E402

console = Console(highlight=False)

HIDDEN_INPUT = ("APIC_PASSWORD",)   # typed without echo; the ND API key shows so a paste can be checked

MARKS = {DONE: ("DONE", "green"), RUNNING: ("RUNNING", "cyan"), FAILED: ("FAILED", "red"),
         PENDING: ("TO DO", "yellow"), BLOCKED: ("WAIT", "yellow")}


def clear_screen() -> None:
    """Wipe the screen. Rich's own clear leaves old text behind in some Windows terminals."""
    sys.stdout.flush()
    os.system("cls" if os.name == "nt" else "clear")


def ask(prompt: str, default: str = "") -> str:
    shown = f" [dim]({default})[/]" if default else ""
    console.print(f"[bold]{prompt}[/]{shown}: ", end="")
    try:
        return input().strip() or default
    except (EOFError, KeyboardInterrupt):
        return "q"


def pause() -> None:
    console.print("\n[dim]Press Enter to go back to the checklist[/]", end="")
    try:
        input()
    except (EOFError, KeyboardInterrupt):
        pass


def default_choice(steps: list[Step], statuses: list[Status]) -> str:
    """What Enter does: the first step that still needs doing. The bootstrap and the final
    check come last, because the bootstrap starts itself and the check needs the fabric up."""
    by_id = {s.id: st for s, st in zip(steps, statuses)}
    number = {s.id: str(i) for i, s in enumerate(steps, 1)}
    for s in steps:
        if s.id not in ("bootstrap", "lab_check") and by_id[s.id].state in (PENDING, FAILED):
            return number[s.id]
    boot = by_id.get("bootstrap")
    if boot and (boot.state == FAILED or (boot.state == PENDING and by_id["aci_password"].state == DONE)):
        return number["bootstrap"]
    if boot and boot.state == RUNNING:
        return "r"                       # the fabric is still being built: refresh to see progress
    if by_id["lab_check"].state in (PENDING, FAILED):
        return number["lab_check"]
    return "q"


def draw(steps: list[Step], statuses: list[Status], default: str, notice: str = "") -> None:
    clear_screen()
    console.print(Panel("[bold]AI DC Agent Lab - setup[/]\n[dim]Work down the list. The ACI fabric builds itself "
                        "in the background while you do the other steps.[/]", style="cyan", expand=False))
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False, padding=(0, 2))
    for col in ("#", "Step", "Status", "Detail"):
        table.add_column(col, overflow="fold", vertical="top")
    for i, (s, st) in enumerate(zip(steps, statuses), 1):
        label, color = MARKS[st.state]
        manual = " [dim](by hand)[/]" if s.manual else ""
        table.add_row(str(i), s.title + manual, f"[bold {color}]{label}[/]", st.detail)
    console.print(table)
    if notice:
        console.print(f"\n{notice}")
    nxt = next((s for i, s in enumerate(steps, 1) if str(i) == default), None)
    console.print()
    if nxt:
        console.print(f"[bold]Next:[/] {nxt.title}\n[dim]{nxt.how}[/]")
    elif default == "r":
        console.print("[bold]Waiting for the ACI fabric.[/] [dim]Press Enter to refresh the progress.[/]")
    else:
        console.print("[bold green]Everything is done. You are ready for Task 1.[/]")


def run_step(step: Step) -> None:
    console.print()
    console.rule(f"[bold]{step.title}")
    if step.edit_needed() and step.env_key:
        # Ask for the value here instead of opening an editor (nano over SSH is slow).
        console.print(f"{step.how}\n")
        hidden = step.env_key in HIDDEN_INPUT
        shown_note = "Nothing shows as you type." if hidden else "The value shows as you paste it."
        console.print(f"Type or paste the value for [bold]{step.env_key}[/] and press Enter. "
                      f"{shown_note} Leave it empty to skip.")
        try:
            value = getpass.getpass("Value: ") if hidden else input("Value: ")
        except (EOFError, KeyboardInterrupt):
            return
        if value.strip():
            try:
                size = core.set_env_value(step.env_key, value)
            except ValueError as exc:
                console.print(f"[red]{exc}[/]")
                pause()
                return
            console.print(f"Saved {step.env_key} to .env ({size} characters).")
        else:
            return
    elif step.edit_needed():
        console.print(f"{step.how}\n")
        console.print("Opening [bold].env[/] in VS Code. Make the change, save the file, then come back here.")
        core.open_in_editor(core.ENV)
        try:
            input("\nPress Enter when you have saved .env: ")
        except (EOFError, KeyboardInterrupt):
            return
    with console.status("Working..."):
        result = step.action()
    label, color = MARKS[result.state]
    console.print(f"\n[bold {color}]{label}[/]  {result.detail}")
    for line in result.lines:
        console.print(f"  {line}")
    pause()


def main() -> None:
    if os.name == "nt":
        os.system("")                      # ANSI colors in older Windows consoles
    if not core.ENV.exists():
        console.print("There is no .env yet. Run:  powershell -ExecutionPolicy Bypass -File scripts\\setup.ps1")
        sys.exit(1)
    while True:
        steps = core.steps()
        statuses = [s.status() for s in steps]
        default = default_choice(steps, statuses)
        draw(steps, statuses, default)
        choice = ask("\nStep number to run, r to refresh, q to quit", default).lower()
        if choice in ("q", "quit", "exit"):
            break
        if choice == "r":
            continue
        if choice.isdigit() and 1 <= int(choice) <= len(steps):
            run_step(steps[int(choice) - 1])
    boot = core.bootstrap_status()
    if boot.state == RUNNING:
        console.print("\n[cyan]The ACI fabric is still being built in the background.[/] "
                      "Run [bold].\\lab.cmd start[/] again to see its progress.")


if __name__ == "__main__":
    main()
