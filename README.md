# PdfPiston

Drop a PDF on the window (or on the .exe icon) and get `name.pistoned.pdf` next to it: the same pages, much smaller.
The original is never touched.

Enjoying PdfPiston? [Buy me a coffee](https://ko-fi.com/guillermovidal), thank you!

What it does to a PDF: merges byte-identical streams, slims embedded fonts, turns repeated page text into shared blocks, re-encodes
1-bit masks losslessly (CCITT G4), shrinks photos to their printed size (checked against a quality and colour bar, per image) and
finishes with a stronger deflate encoder. See the header of `squeeze.py` for the details and the measured numbers.

## Use
* **Windows:** unzip `PdfPiston-windows.zip` anywhere (a USB stick is fine) and run `PdfPiston.exe`. Nothing is installed.
  Drop PDFs on the window, or on the `.exe` icon. Several files are queued. Press **D** for the technical view.
* **From source (any OS):** `pip install -r requirements.txt`, then `python pdfpiston.py [files]` (window) or
  `python squeeze.py in.pdf out.pdf` (terminal, with a piston progress bar; no arguments prints every default).

## Install
`PdfPiston-Setup.exe` installs for the current user or, run by an administrator, for all users. Silent: `/S /CurrentUser` or
`/S /AllUsers`. The zip needs no installation.

## Build the Windows app
* On a Windows PC with Python 3.12+: `build_windows.bat` (add `onefile` for a single .exe that opens more slowly).
* Without a Windows PC: push this folder to GitHub and run the *build-windows* workflow (Actions tab); the zip is its artifact.

## Notes
* **Extra squeeze** (the last step) uses 7-Zip's encoder (the Windows build ships `7za.exe`; from source, any `7z` on the PATH),
  otherwise `zopfli` (slower, about 1% less effective). Untick it in the window to skip the step.
* The Windows build adds `7za.exe` and a `licenses` folder (`bundle_extras.py`). Keep that folder when you pass the app on.
  7-Zip is licensed under the GNU LGPL, https://www.7-zip.org
* Self-check: `python squeeze.py --selftest`.
* The terminal tool is `squeeze.py`.
