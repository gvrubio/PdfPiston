@echo off
rem Builds PdfPiston for Windows. Needs Python 3.12 or newer from python.org (with "tcl/tk" ticked, the default).
rem   build_windows.bat            -> dist\PdfPiston\PdfPiston.exe  (portable folder), PdfPiston-windows.zip
rem                                   and, if NSIS (https://nsis.sourceforge.io) is installed, dist\PdfPiston-Setup.exe
rem   build_windows.bat onefile    -> dist\PdfPiston.exe            (one file; unpacks itself on every start, so it opens slower)
setlocal
cd /d "%~dp0"
if not exist .venv ( python -m venv .venv || goto :fail )
call .venv\Scripts\activate || goto :fail
python -m pip install --upgrade pip || goto :fail
pip install -r requirements.txt || goto :fail
python make_icon.py || goto :fail
python squeeze.py --selftest || goto :fail
set MODE=--onedir
if /i "%1"=="onefile" set MODE=--onefile
pyinstaller --noconfirm --clean --windowed %MODE% --name PdfPiston --icon piston.ico --add-data "piston.ico;." ^
  --collect-all tkinterdnd2 --hidden-import squeeze --hidden-import fontTools.ttLib --hidden-import fontTools.subset --hidden-import zopfli.zlib ^
  pdfpiston.py || goto :fail
set OUT=dist\PdfPiston
if /i "%1"=="onefile" set OUT=dist
python bundle_extras.py %OUT% || goto :fail
if /i "%1"=="onefile" (
  echo Done: dist\PdfPiston.exe
) else (
  powershell -NoProfile -Command "Compress-Archive -Force -Path dist\PdfPiston -DestinationPath PdfPiston-windows.zip" || goto :fail
  echo Done: dist\PdfPiston\PdfPiston.exe and PdfPiston-windows.zip
)
if /i "%1"=="onefile" exit /b 0
set "NSIS=%ProgramFiles(x86)%\NSIS\makensis.exe"
if not exist "%NSIS%" set "NSIS=makensis"
where /q "%NSIS%" 2>nul || if not exist "%NSIS%" goto :nonsis
"%NSIS%" /V2 installer.nsi || goto :fail
echo Done: dist\PdfPiston-Setup.exe
exit /b 0
:nonsis
echo NSIS not found: installer skipped.
exit /b 0
:fail
echo BUILD FAILED
exit /b 1
