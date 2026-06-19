@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
title FinDash Pro - Monthly Audit

echo.
echo  =================================================
echo    FinDash Pro  ^|  Monthly Audit Suite
echo  =================================================
echo.

:: ── Step 1: Check Python ──────────────────────────
python --version >nul 2>&1
if errorlevel 1 (
    echo  [ERROR] Python not found.
    echo          Install Python 3.8+ from https://python.org
    echo          Tick "Add Python to PATH" during install.
    echo.
    pause
    exit /b 1
)
echo  [OK] Python found.

:: ── Step 2: Install / verify dependencies ─────────
python -c "import pdfplumber" >nul 2>&1
if errorlevel 1 (
    echo  [SETUP] Installing pdfplumber + requests ^(first-time only^)...
    python -m pip install --quiet pdfplumber requests
    if errorlevel 1 (
        echo  [ERROR] pip install failed. Check your internet connection.
        pause
        exit /b 1
    )
    echo  [OK] Dependencies installed.
) else (
    echo  [OK] Dependencies ready.
)

:: ── Step 3: Create resources folder if needed ─────
if not exist "resources\" (
    mkdir resources
    echo  [OK] Created 'resources' folder - drop your PDFs there.
)

:: ── Step 4: Parse any new PDF statements ──────────
echo.
echo  [1/3] Scanning resources\ for new PDFs...
python parse_mpesa.py
if errorlevel 1 (
    echo  [WARN] Parser had an issue. Dashboard may show stale data.
)
python analytics.py
if errorlevel 1 (
    echo  [WARN] Analytics had an issue. Insights may be missing.
)

:: ── Step 5: Kill any existing server on port 8000 ─
echo.
echo  [2/3] Freeing port 8000...
for /f "tokens=5" %%P in ('netstat -ano 2^>nul ^| findstr /R "[ :]8000[ ]"') do (
    taskkill /f /pid %%P >nul 2>&1
)

:: ── Step 6: Start the local server ────────────────
echo  [2/3] Starting local server on http://localhost:8000 ...
start "FinDash Server" /min cmd /c "python server.py"

:: ── Step 7: Open browser ──────────────────────────
echo.
echo  [3/3] Opening FinDash Pro in your default browser...
timeout /t 2 >nul
start "" "http://localhost:8000"

echo.
echo  =================================================
echo    FinDash Pro is now running!
echo    Close the "FinDash Server" window to stop.
echo  =================================================
echo.
timeout /t 5 >nul
