# DWG Converter

A small, offline Windows tool that batch-converts AutoCAD `.dwg` drawings to PDF.
Drop your drawings into a folder, run the script (or the `.exe`), and collect the PDFs.

It uses the [ODA File Converter](https://www.opendesign.com/guestfiles/oda_file_converter) to turn DWG into DXF,
then [ezdxf](https://ezdxf.mozman.at/) and [matplotlib](https://matplotlib.org/) to render each DXF to PDF.

> **Privacy first:** everything runs locally. No files are uploaded anywhere and no network access is used.

## Features

- Batch conversion of every `.dwg` in `input_folder/` in a single ODA run
- Parallel PDF rendering across CPU cores
- Intermediate DXF files are kept in a private temp folder and deleted when the run ends, even after errors or Ctrl+C
- ODA is launched without a shell, with a timeout and exit-code checking
- Input safety checks: oversized files (over 500 MB) and symlinks are skipped, and DXFs are audited before rendering
- Live progress in the terminal, with a summary of failed or skipped files
- Can be packaged as a double-click `.exe` with PyInstaller

## Requirements

- Windows
- Python 3.9 or newer
- [ODA File Converter](https://www.opendesign.com/guestfiles/oda_file_converter) installed locally (separate download, not included in this repo)

## Setup

```bash
git clone https://github.com/AshrafHassan95/dwg_converter.git
cd dwg_converter

python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

Create the data folders next to `main.py`. They are intentionally not tracked by git:

```
dwg_converter/
├── main.py
├── requirements.txt
├── input_folder/     <- put your .dwg files here
└── output_folder/    <- PDFs appear here (created automatically)
```

### ODA path

By default the script looks for:

```
C:\Program Files\ODA\ODAFileConverter 27.10.0\ODAFileConverter.exe
```

If your version or location differs, set the `ODA_EXE` environment variable instead of editing the code:

```bat
set ODA_EXE=C:\Program Files\ODA\ODAFileConverter 26.5.0\ODAFileConverter.exe
python main.py
```

## Usage

1. Copy your `.dwg` files into `input_folder/`.
2. Run:

   ```bash
   python main.py
   ```

3. Collect the PDFs from `output_folder/`.

Example output:

```
Step 1: Converting DWG -> DXF locally via ODA...
Step 2: Rendering 2 file(s) to PDF using 4 worker(s)...
 -> drawing-001.dxf: OK
 -> drawing-002.dxf: OK

Done. 0 failed/skipped. PDFs are in: C:\...\output_folder
```

## Build a standalone .exe (optional)

```bash
pip install pyinstaller
pyinstaller --clean --onefile --console --name DWG_Converter ^
  --collect-submodules ezdxf ^
  --hidden-import matplotlib.backends.backend_pdf ^
  main.py
```

The executable is created at `dist\DWG_Converter.exe`.

- Copy it to a permanent folder (for example `C:\dwg_converter\`) and create `input_folder` next to it. The `.exe` looks for `input_folder` and `output_folder` in its own folder.
- Create a desktop shortcut to the `.exe` for one-click use.
- The console window stays open at the end so you can read the results.
- ODA File Converter still needs to be installed on the machine.

## Security notes

- No network access; all processing is local.
- No `shell=True`, so file paths are never parsed by `cmd.exe`.
- Temporary DXFs are stored in an owner-only temp folder and removed after each run.
- Deleting a file is not a secure wipe on SSDs or journaled filesystems. For sensitive drawings, use full-disk encryption (BitLocker) and restrict folder permissions.
- Output PDFs are **not** encrypted.
- `.gitignore` excludes `input_folder/`, `output_folder/`, and all `*.dwg`, `*.dxf` and `*.pdf` files so drawings are not committed by accident.

## Limitations

- Only the **modelspace** is rendered. Paper space layouts are not included in the PDFs.
- Files with DXF structure errors that cannot be verified are skipped (see the `auditor.has_errors` check in `main.py`).
- Some text may render with slightly different sizing because ezdxf does not support relative point sizes.

## Troubleshooting

| Problem | Fix |
| --- | --- |
| `ODA File Converter not found` | Check the install path or set the `ODA_EXE` environment variable. |
| `Missing 'input_folder'` | Create `input_folder` next to `main.py` (or next to the `.exe`). |
| `No module named 'matplotlib.backends.backend_pdf'` in the `.exe` | Rebuild with `--hidden-import matplotlib.backends.backend_pdf`, or use `--collect-submodules matplotlib.backends`. |
| `generated new fontManager` | Harmless. matplotlib is building its font cache. |
| Antivirus flags the `.exe` | Unsigned PyInstaller builds can trigger false positives. Add an exclusion, or build with `--onedir`. |

## Disclaimer

This project is not affiliated with Open Design Alliance or Autodesk. ODA File Converter is subject to its own license terms. Please review them before use.

## License

Add your preferred license here (for example MIT) and include a `LICENSE` file.
