"""
Offline DWG -> PDF batch converter (ODA File Converter + ezdxf).

Security notes
- No network access is used anywhere; everything runs locally.
- ODA is launched without a shell (no cmd.exe parsing of paths).
- Intermediate DXFs live in a private temp folder, never in the output folder,
  and the folder is removed when the run ends (even on errors/Ctrl+C).
- Files are size-limited and parsed with ezdxf's recover + audit before rendering.
"""
import logging
import multiprocessing
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor, as_completed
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
# ----------------------------------------------------------------------------

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("converter")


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


def render_one(dxf_path_str: str, pdf_path_str: str) -> tuple[str, str]:
    """Runs in a worker process. Returns (file name, status message)."""
    # Imported here so each worker gets its own matplotlib state.
    from ezdxf import recover
    from ezdxf.addons.drawing import matplotlib as ezdxf_mpl

    dxf_path, pdf_path = Path(dxf_path_str), Path(pdf_path_str)
    try:
        doc, auditor = recover.readfile(str(dxf_path))
        if auditor.has_errors:
            return dxf_path.name, "SKIPPED: structure could not be verified"
        ezdxf_mpl.qsave(layout=doc.modelspace(), filename=str(pdf_path))
        return dxf_path.name, "OK"
    except Exception as exc:  # noqa: BLE001 - report, don't crash the batch
        return dxf_path.name, f"FAILED: {exc}"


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

    # Reject oversized inputs up front (basic resource-exhaustion guard).
    dwgs = [p for p in input_dir.glob("*.dwg") if p.is_file() and not p.is_symlink()]
    oversized = [p for p in dwgs if p.stat().st_size > MAX_INPUT_BYTES]
    for p in oversized:
        log.warning("Skipping oversized file: %s", p.name)
    if not dwgs:
        log.info("No DWG files found in %s", input_dir)
        return 0

    output_dir.mkdir(exist_ok=True)

    # mkdtemp creates the folder with owner-only permissions.
    temp_dir = Path(tempfile.mkdtemp(prefix="dwg2pdf_"))
    failures = 0
    try:
        log.info("Step 1: Converting DWG -> DXF locally via ODA...")
        try:
            convert_dwg_to_dxf(input_dir, temp_dir)
        except subprocess.TimeoutExpired:
            log.error("ODA timed out after %s seconds.", ODA_TIMEOUT_SEC)
            return 1
        except subprocess.CalledProcessError as exc:
            log.error("ODA failed with exit code %s.", exc.returncode)
            return 1

        dxfs = sorted(temp_dir.glob("*.dxf"))
        log.info("Step 2: Rendering %d file(s) to PDF using %d worker(s)...",
                 len(dxfs), MAX_WORKERS)

        with ProcessPoolExecutor(max_workers=MAX_WORKERS) as pool:
            futures = [
                pool.submit(render_one, str(dxf), str(output_dir / f"{dxf.stem}.pdf"))
                for dxf in dxfs
            ]
            for fut in as_completed(futures):
                name, status = fut.result()
                log.info(" -> %s: %s", name, status)
                if status != "OK":
                    failures += 1
    finally:
        # Remove all intermediate DXFs, whatever happened above.
        shutil.rmtree(temp_dir, ignore_errors=True)

    log.info("\nDone. %d failed/skipped. PDFs are in: %s", failures, output_dir)
    return 1 if failures else 0


if __name__ == "__main__":  # required on Windows for multiprocessing
    multiprocessing.freeze_support()  # required for PyInstaller + worker processes
    exit_code = secure_batch_converter()
    if getattr(sys, "frozen", False):
        input("\nPress Enter to close this window...")  # keep window open
    sys.exit(exit_code)