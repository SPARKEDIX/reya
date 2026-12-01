@echo off
REM ============================================================
REM  Build REYA for Windows: GUI .exe, no CMD window.
REM  Output: dist\Reya\Reya.exe
REM ============================================================
setlocal
cd /d "%~dp0"

set PY=python
where python >nul 2>nul || set PY=py -3

echo [1/2] Ensuring pyinstaller is installed...
%PY% -m pip install pyinstaller -q

echo [2/2] Building with Reya.spec (windowed)...
%PY% -m PyInstaller --clean --noconfirm Reya.spec

if errorlevel 1 (
    echo.
    echo BUILD FAILED — see messages above.
    pause
    exit /b 1
)

echo.
echo Done! Run your app from:  dist\Reya\Reya.exe
echo (No CMD window will open — it is a GUI app now.)
pause
