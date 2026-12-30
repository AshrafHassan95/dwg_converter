"""
Offline DWG -> PDF batch converter (ODA File Converter + ezdxf).

Security notes
- No network access is used anywhere; everything runs locally.
- ODA is launched without a shell (no cmd.exe parsing of paths).
- Intermediate DXFs live in a private temp folder, never in the output folder,
  and the folder is removed when the run ends (even on errors/Ctrl+C).
- Files are size-limited and parsed with ezdxf's recover + audit before rendering.

Reporting
- Every input DWG gets a status. A summary is printed at the end and a
  report_<timestamp>.csv is written to the output folder.
"""
import csv
import logging
import multiprocessing
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

# ---- Configuration ---------------------------------------------------------
# Override with an environment variable if ODA is installed elsewhere.
ODA_EXE = Path(os.environ.get(
    "ODA_EXE",
    r"C:\Program Files\ODA\ODAFileConverter 27.10.0\ODAFileConverter.exe",
))
ODA_TIMEOUT_SEC = 30 * 60          # kill ODA if it hangs
MAX_INPUT_BYTES = 500 * 1024**2    # skip DWGs larger than 500 MB
MAX_WORKERS = max(1, min(4, (os.cpu_count() or 2) - 1))
MAX_PROBLEMS_PRINTED = 50          # full list is always in the CSV report
# ----------------------------------------------------------------------------

# Statuses
OK = "OK"
SKIPPED_AUDIT = "SKIPPED_AUDIT"            # DXF structure could not be verified
RENDER_FAILED = "RENDER_FAILED"            # ezdxf/matplotlib raised an error
ODA_NO_OUTPUT = "ODA_NO_OUTPUT"            # ODA produced no DXF for this file
ODA_ERROR = "ODA_ERROR"                    # ODA crashed / timed out
SKIPPED_TOO_LARGE = "SKIPPED_TOO_LARGE"
SKIPPED_SYMLINK = "SKIPPED_SYMLINK"

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("converter")

_SKIP_RE = re.compile(r'skipped entity (\w+)\(#?[0-9A-Fa-f]+\)\. Reason: "(.*?)"')


class _CaptureHandler(logging.Handler):
    """Collects ezdxf log messages so they go into the report, not the console."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.skipped: Counter = Counter()
        self.notes: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage()
        match = _SKIP_RE.search(msg)
        if match:
            self.skipped[(match.group(1), match.group(2))] += 1
        elif record.levelno >= logging.WARNING and len(self.notes) < 3:
            self.notes.append(msg[:200])


def convert_dwg_to_dxf(input_dir: Path, temp_dir: Path) -> None:
    """Run ODA once for the whole folder. No shell, with timeout and error check."""
    # Args: input, output, output version, output type, recurse (0/1), audit (0/1)
    cmd = [str(ODA_EXE), str(input_dir), str(temp_dir),
           "ACAD2018", "DXF", "0", "1", "*.DWG"]
    subprocess.run(
        cmd,
        shell=False,
        check=True,
        timeout=ODA_TIMEOUT_SEC,
        stdin=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def render_one(key: str, dxf_path_str: str, pdf_path_str: str) -> dict:
    """Runs in a worker process. Returns a small picklable result dict."""
    # Imported here so each worker gets its own matplotlib state.
    from ezdxf import recover
    from ezdxf.addons.drawing import matplotlib as ezdxf_mpl

    capture = _CaptureHandler()
    ez_log = logging.getLogger("ezdxf")
    ez_log.addHandler(capture)
    ez_log.setLevel(logging.INFO)
    ez_log.propagate = False  # keep the console readable; details go to the report

    result = {"key": key, "status": OK, "detail": ""}
    try:
        doc, auditor = recover.readfile(dxf_path_str)
        if auditor.has_errors:
            result.update(status=SKIPPED_AUDIT,
                          detail="structure could not be verified")
        else:
            ezdxf_mpl.qsave(layout=doc.modelspace(), filename=pdf_path_str)
    except Exception as exc:  # noqa: BLE001 - report, don't crash the batch
        result.update(status=RENDER_FAILED, detail=str(exc)[:300])
    finally:
        ez_log.removeHandler(capture)

    result["skipped"] = [(t, r, n) for (t, r), n in sorted(capture.skipped.items())]
    result["notes"] = capture.notes
    return result


def _write_report(records: dict, output_dir: Path) -> Path:
    path = output_dir / f"report_{datetime.now():%Y%m%d_%H%M%S}.csv"
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:  # utf-8-sig: Excel-friendly
        writer = csv.writer(fh)
        writer.writerow(["file", "status", "detail", "content_dropped",
                         "skipped_entities", "notes"])
        for rec in sorted(records.values(), key=lambda r: r["file"].lower()):
            skipped = rec.get("skipped", [])
            dropped = any(reason != "invisible" for _, reason, _ in skipped)
            writer.writerow([
                rec["file"], rec["status"], rec["detail"],
                "yes" if dropped else "no",
                "; ".join(f"{t} ({r}) x{n}" for t, r, n in skipped),
                " | ".join(rec.get("notes", [])),
            ])
    return path


def _print_summary(records: dict, report_path: Path) -> int:
    counts = Counter(r["status"] for r in records.values())
    problems = sorted((r for r in records.values() if r["status"] != OK),
                      key=lambda r: r["file"].lower())
    dropped = sorted(
        r["file"] for r in records.values()
        if r["status"] == OK and any(reason != "invisible" for _, reason, _ in r.get("skipped", []))
    )

    log.info("\n" + "=" * 60)
    log.info("SUMMARY: %d input DWG file(s)", len(records))
    for status, n in counts.most_common():
        log.info("  %-18s %d", status, n)

    if problems:
        log.info("\nFiles with NO PDF (%d):", len(problems))
        for rec in problems[:MAX_PROBLEMS_PRINTED]:
            log.info("  - %s  [%s] %s", rec["file"], rec["status"], rec["detail"])
        if len(problems) > MAX_PROBLEMS_PRINTED:
            log.info("  ... and %d more (see the report)", len(problems) - MAX_PROBLEMS_PRINTED)

    if dropped:
        log.info("\nPDF created, but some content could not be drawn (e.g. embedded OLE objects): %d file(s)", len(dropped))
        for name in dropped[:MAX_PROBLEMS_PRINTED]:
            log.info("  - %s", name)
        if len(dropped) > MAX_PROBLEMS_PRINTED:
            log.info("  ... and %d more (see the report)", len(dropped) - MAX_PROBLEMS_PRINTED)

    log.info("\nFull report: %s", report_path)
    return len(problems)


def secure_batch_converter() -> int:
    # When packaged with PyInstaller, __file__ points to a temp folder, so use
    # the folder that contains the .exe instead.
    if getattr(sys, "frozen", False):
        base_dir = Path(sys.executable).resolve().parent
    else:
        base_dir = Path(__file__).resolve().parent
    input_dir = base_dir / "input_folder"
    output_dir = base_dir / "output_folder"

    if not ODA_EXE.is_file():
        log.error("ODA File Converter not found at: %s", ODA_EXE)
        return 1
    if not input_dir.is_dir():
        log.error("Missing 'input_folder'. Create it at: %s", input_dir)
        return 1

    # One record per top-level DWG, keyed by lowercase stem (ODA keeps the stem).
    records: dict[str, dict] = {}
    for p in sorted(input_dir.glob("*.dwg")):
        if p.is_dir():
            continue
        rec = {"file": p.name, "status": "", "detail": "", "skipped": [], "notes": []}
        if p.is_symlink():
            rec.update(status=SKIPPED_SYMLINK, detail="symlinks are not followed")
        elif p.stat().st_size > MAX_INPUT_BYTES:
            rec.update(status=SKIPPED_TOO_LARGE,
                       detail=f"larger than {MAX_INPUT_BYTES // 1024**2} MB")
        records[p.stem.lower()] = rec

    if not records:
        log.info("No DWG files found in %s", input_dir)
        return 0

    nested = sum(1 for p in input_dir.rglob("*.dwg") if p.parent != input_dir)
    if nested:
        log.warning("WARNING: %d DWG file(s) in subfolders of input_folder are NOT processed "
                    "(only the top level is read).", nested)

    queued = [k for k, r in records.items() if not r["status"]]
    output_dir.mkdir(exist_ok=True)

    # mkdtemp creates the folder with owner-only permissions.
    temp_dir = Path(tempfile.mkdtemp(prefix="dwg2pdf_"))
    try:
        oda_error = ""
        if queued:
            log.info("Step 1: Converting %d DWG file(s) to DXF locally via ODA...", len(queued))
            try:
                convert_dwg_to_dxf(input_dir, temp_dir)
            except subprocess.TimeoutExpired:
                oda_error = f"ODA timed out after {ODA_TIMEOUT_SEC} seconds"
            except subprocess.CalledProcessError as exc:
                oda_error = f"ODA failed with exit code {exc.returncode}"

        if oda_error:
            log.error(oda_error)
            for key in queued:
                records[key].update(status=ODA_ERROR, detail=oda_error)
        else:
            dxf_by_key = {p.stem.lower(): p for p in temp_dir.glob("*.dxf")}
            to_render = []
            for key in queued:
                if key in dxf_by_key:
                    to_render.append(key)
                else:
                    records[key].update(
                        status=ODA_NO_OUTPUT,
                        detail="ODA produced no DXF (file unreadable or unsupported)")

            log.info("Step 2: Rendering %d file(s) to PDF using %d worker(s)...",
                     len(to_render), MAX_WORKERS)
            if to_render:
                with ProcessPoolExecutor(max_workers=MAX_WORKERS) as pool:
                    futures = {
                        pool.submit(render_one, key, str(dxf_by_key[key]),
                                    str(output_dir / f"{dxf_by_key[key].stem}.pdf")): key
                        for key in to_render
                    }
                    done = 0
                    for fut in as_completed(futures):
                        key = futures[fut]
                        done += 1
                        try:
                            res = fut.result()
                        except Exception as exc:  # worker crashed hard
                            res = {"status": RENDER_FAILED, "detail": f"worker crashed: {exc}",
                                   "skipped": [], "notes": []}
                        records[key].update(status=res["status"], detail=res["detail"],
                                            skipped=res["skipped"], notes=res["notes"])
                        flag = ""
                        if any(r != "invisible" for _, r, _ in res["skipped"]):
                            flag = "  [some content not drawn]"
                        log.info(" [%d/%d] %s: %s%s", done, len(to_render),
                                 records[key]["file"], res["status"], flag)
    finally:
        # Remove all intermediate DXFs, whatever happened above.
        shutil.rmtree(temp_dir, ignore_errors=True)

    report_path = _write_report(records, output_dir)
    failed = _print_summary(records, report_path)
    return 1 if failed else 0


if __name__ == "__main__":  # required on Windows for multiprocessing
    multiprocessing.freeze_support()  # required for PyInstaller + worker processes
    exit_code = secure_batch_converter()
    if getattr(sys, "frozen", False):
        input("\nPress Enter to close this window...")  # keep window open
    sys.exit(exit_code)
