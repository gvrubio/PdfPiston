"""Run after PyInstaller (on Windows):  python bundle_extras.py <folder holding PdfPiston.exe>
Adds 7-Zip's 7za.exe next to the program and a licenses folder for it and for the bundled libraries."""
import hashlib, importlib.metadata as md, re, shutil, subprocess, sys, tempfile, urllib.request, zlib
from pathlib import Path

VERSION = "26.06"
BASE = f"https://github.com/ip7z/7zip/releases/download/{VERSION}/"
SHA256 = {  # pinned: the build never runs or ships a download that differs
    "7zr.exe": "e80db2dad715a6c5adabe292d31ed54e11f4e9b99ca349827b50573b175891bc",
    "7z2606-extra.7z": "396c180f12d2247c24b0b1fcd482c6fc2a2700f61211ffede1061dd971f5e104",
    "7z2606-src.7z": "e0364d39e8208557d939472c9a12d02ed1c12f45ca402e3b408bcaa63b36dd93",
}
PACKAGES = ["pikepdf", "pillow", "numpy", "fonttools", "zopfli", "tkinterdnd2", "lxml", "packaging", "pyinstaller", "setuptools"]
QPDF = "https://raw.githubusercontent.com/qpdf/qpdf/v12.4.2/"  # the qpdf inside pikepdf's wheel; its licence text isn't in the wheel
QPDF_SHA256 = {"LICENSE.txt": "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30", "NOTICE.md": "b207f65a9e5491195ded63b2941199b19a4d30148871f2742c88eae7bfc513a6"}

NOTICE = f"""PdfPiston includes software written by others. Their licences are in this folder.

7-Zip {VERSION}
PdfPiston uses 7za.exe from 7-Zip, unmodified, run as a separate program.
7-Zip is Copyright (C) Igor Pavlov and licensed under the GNU LGPL (see 7-Zip\\License.txt and 7-Zip\\LGPL-2.1.txt).
Website and source code: https://www.7-zip.org  -  the matching source archive is also included: 7-Zip\\7z2606-src.7z

qpdf (used through pikepdf): Apache License 2.0, see qpdf\\LICENSE.txt and qpdf\\NOTICE.md, https://qpdf.org
OpenSSL (libcrypto, libssl, shipped with Python): Apache License 2.0, the same text as qpdf\\LICENSE.txt, https://www.openssl.org

Python, Tcl/Tk and the Python packages: one folder each.
"""

def main(out):
    lic = out / "licenses"
    shutil.rmtree(lic, ignore_errors=True); (lic / "7-Zip").mkdir(parents=True)
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        for name, want in SHA256.items():
            data = urllib.request.urlopen(BASE + name, timeout=120).read()
            if hashlib.sha256(data).hexdigest() != want: sys.exit(f"{name}: checksum mismatch, not using it")
            (t / name).write_bytes(data)
        for arc in ("extra", "src"):
            subprocess.run([t / "7zr.exe", "x", t / f"7z2606-{arc}.7z", f"-o{t / arc}", "-y"], check=True, stdout=subprocess.DEVNULL)
        shutil.copy2(t / "extra" / "x64" / "7za.exe", out / "7za.exe")
        for src, dst in (("extra/License.txt", "License.txt"), ("src/DOC/License.txt", "License-source.txt"),
                         ("src/DOC/copying.txt", "LGPL-2.1.txt"), ("7z2606-src.7z", "7z2606-src.7z")):
            shutil.copy2(t / src, lic / "7-Zip" / dst)
    (lic / "qpdf").mkdir()
    for name, want in QPDF_SHA256.items():
        data = urllib.request.urlopen(QPDF + name, timeout=120).read()
        if hashlib.sha256(data).hexdigest() != want: sys.exit(f"qpdf {name}: checksum mismatch, not using it")
        (lic / "qpdf" / name).write_bytes(data)
    missing = []
    for pkg in PACKAGES:
        found = [f for f in md.files(pkg) or [] if re.search(r"(?i)(licen[sc]e|copying|notice)", f.name) and f.suffix not in (".py", ".pyc")]
        for f in found:
            dst = lic / pkg / "_".join(f.parts[-3:]); dst.parent.mkdir(exist_ok=True); shutil.copy2(f.locate(), dst)
        if not found: missing.append(pkg)
    base = Path(sys.base_prefix)
    (lic / "Python").mkdir(); shutil.copy2(base / "LICENSE.txt", lic / "Python" / "LICENSE.txt")
    for f in base.glob("tcl/*/license.terms"):
        (lic / "TclTk").mkdir(exist_ok=True); shutil.copy2(f, lic / "TclTk" / f"{f.parent.name}-license.terms")
    if not (lic / "TclTk").exists(): missing.append("Tcl/Tk")
    (lic / "THIRD-PARTY-NOTICES.txt").write_text(NOTICE, encoding="utf-8")
    shutil.copy2(Path(__file__).with_name("LICENSE"), lic / "PdfPiston-GPL-3.0.txt")
    # self-check: the shipped 7za must do what squeeze.py asks of it
    data = b"PdfPiston " * 500
    gz = subprocess.run([out / "7za.exe", "a", "-tgzip", "-mx=9", "-si", "-so", "x.gz"], input=data, capture_output=True, check=True).stdout
    assert zlib.decompress(gz, 31) == data, "bundled 7za.exe failed its round trip"
    print(f"added 7za.exe and licenses to {out}; no licence file found for: {', '.join(missing) or 'nothing'}")

if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
