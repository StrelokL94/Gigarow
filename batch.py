"""Run a recipe without opening the window – for scheduled tasks (Windows Task Scheduler) and scripts.

    Gigarow.exe --run-recipe monthly.json --input "C:\\data\\sales.csv" --output "C:\\out\\clean_{date}.xlsx"
    Gigarow.exe --run-recipe monthly.json --input "C:\\data\\monthly folder" --output result.csv

--input may be a file or a folder (all CSV / Parquet / Excel files are combined, with a Source.Name column).
{date} and {time} in --output are replaced by today's date / the current time.
Exit code 0 = done; details go to the log file (Help ▸ Open log folder).
"""
from __future__ import annotations

import argparse
import datetime as _dt
import logging
import os
import subprocess
import sys

log = logging.getLogger("Gigarow.batch")


def _open(path, large=None):
    from engine import Document
    if os.path.isdir(path):
        import getdata as G
        for kind in ("csv", "parquet", "excel"):
            files = G.folder_files(path, kind)
            if files:
                total = sum(os.path.getsize(f) for f in files)
                if kind in ("csv", "parquet") and (large or total > 2e9):
                    return G.combine_folder_large(files, kind, True)
                return Document(G.combine_folder(files, kind), title=os.path.basename(path))
        raise FileNotFoundError(f"No CSV, Parquet or Excel files in {path}")
    from excel_io import is_excel, read_sheets
    if is_excel(path):
        name, df = next(iter(read_sheets(path).items()))
        return Document(df, title=name)
    if large or os.path.getsize(path) > 2e9:
        from largefile import DiskDocument
        return DiskDocument.open(path)
    return Document.open(path)


def run(recipe_path, input_path, output_path, large=None) -> int:
    import recipes
    with open(recipe_path, encoding="utf-8") as f:
        steps = recipes.from_json(f.read())
    now = _dt.datetime.now()
    out = output_path.replace("{date}", now.strftime("%Y-%m-%d")).replace("{time}", now.strftime("%H%M"))
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    doc = _open(input_path, large)
    try:
        recipes.apply(doc, steps)
        doc.commit()
        n = doc.save(out, view_only=bool(doc.filter_text))
        log.info("batch: %s on %s -> %s (%s rows)", recipe_path, input_path, out, n)
        if getattr(doc, "save_note", ""):
            log.warning("batch: %s", doc.save_note)
        return 0
    finally:
        try:
            doc.close()
        except Exception:  # noqa: BLE001
            pass


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="Gigarow", description="Run a Gigarow recipe without the window.")
    p.add_argument("--run-recipe", required=True)
    p.add_argument("--input", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--large", action="store_true", help="use large-file mode")
    a = p.parse_args(argv)
    try:
        import crash
        crash.setup_logging()
    except Exception:  # noqa: BLE001
        logging.basicConfig(level=logging.INFO)
    try:
        return run(a.run_recipe, a.input, a.output, a.large or None)
    except Exception:  # noqa: BLE001
        log.exception("batch run failed")
        return 1


# ------------------------------------------------------------------ Windows Task Scheduler
def program_command() -> list[str]:
    """How to start this program from a scheduled task."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    exe = sys.executable
    if os.name == "nt" and exe.lower().endswith("python.exe"):
        exe = exe[:-10] + "pythonw.exe" if os.path.exists(exe[:-10] + "pythonw.exe") else exe
    return [exe, os.path.join(os.path.dirname(os.path.abspath(__file__)), "Gigarow.py")]


def schtasks_args(name, recipe, inp, out, when, day, time_, large=False) -> list[str]:
    """when: DAILY / WEEKLY / MONTHLY; day: MON..SUN for weekly, 1..31 for monthly; time_: HH:MM."""
    cmd = program_command() + ["--run-recipe", recipe, "--input", inp, "--output", out] + (["--large"] if large else [])
    tr_ = " ".join(f'"{c}"' if " " in c or not c else c for c in cmd)
    args = ["schtasks", "/Create", "/F", "/TN", f"Gigarow\\{name}", "/TR", tr_, "/SC", when, "/ST", time_]
    if when == "WEEKLY":
        args += ["/D", day]
    elif when == "MONTHLY":
        args += ["/D", str(day)]
    return args


def create_task(*a, **k) -> tuple[bool, str]:
    args = schtasks_args(*a, **k)
    if os.name != "nt":
        return False, "Scheduled tasks are created with Windows Task Scheduler:\n" + subprocess.list2cmdline(args)
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as e:  # noqa: BLE001
        return False, str(e)
    return r.returncode == 0, (r.stdout or r.stderr).strip()


if __name__ == "__main__":
    sys.exit(main())
