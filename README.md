# PdfPiston

**English** | [Español](README.es.md)

<a href="https://ko-fi.com/guillermovidal"><img src="https://storage.ko-fi.com/cdn/kofi3.png" alt="Buy me a coffee on Ko-fi" height="40"></a>

![The PdfPiston window on Windows](Screenshot.png)

A PDF compressor with a user interface that my colleagues defined as "Soviet".

It pushes the boundaries of what is technically possible when compressing PDFs, using every trick available to make your PDF
as tiny as it can be.

In my tests against other PDF compressors it has given around **30% more compression**:

| | Size |
|---|---|
| Original PDF | 120 MB |
| Other compressors | 30 MB |
| **PdfPiston** | **20 MB** |

The piston animation gives an extra 0.1% 😏

If I discover more compression tricks, I'll keep adding them. For now, I'd say the result is pretty impressive.

Enjoying PdfPiston? [Buy me a coffee](https://ko-fi.com/guillermovidal), thank you!

## How it works
Drop a PDF on the window (or on the .exe icon) and get `name.pistoned.pdf` next to it: the same pages, much smaller.
The original is never touched.

It merges byte-identical streams, slims embedded fonts, turns repeated page text into shared blocks, re-encodes 1-bit masks
losslessly (CCITT G4), shrinks images to their printed size (this step is lossy, and each image is checked against a quality and
colour bar) and finishes with a stronger deflate encoder. See the header of `squeeze.py` for the details.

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

## License
PdfPiston is free software under the [GNU General Public License v3.0](LICENSE). The bundled third-party parts keep their own
licences.
