@echo off
setlocal
cd /d "%~dp0"
title Atlas Paper - IBKR simulation
set "PYTHONUTF8=1"
set "PY=.venv\Scripts\python.exe"
if exist "%PY%" goto packages
for %%V in (3.13 3.12 3.11) do (
    py -%%V -c "import sys" >nul 2>nul
    if not errorlevel 1 (
        py -%%V -m venv .venv
        if exist "%PY%" goto packages
    )
)
python -c "import sys; assert (3,11) <= sys.version_info[:2] < (3,14)" >nul 2>nul
if errorlevel 1 goto missing
python -m venv .venv
if errorlevel 1 goto failed
:packages
if exist ".venv\atlas-v200.ready" goto selectport
echo Installing Atlas Paper into a local Python environment...
"%PY%" -m pip install --disable-pip-version-check -e .
if errorlevel 1 goto failed
"%PY%" -c "import atlas.cli"
if errorlevel 1 goto failed
echo ready>".venv\atlas-v200.ready"
:selectport
if /i "%~1"=="--demo" (
    "%PY%" -m atlas --demo
    exit /b
)
echo.
echo    1   Trader Workstation Paper  7497
echo    2   IB Gateway Paper          4002
echo    D   Offline demo              No account
choice /c 12D /n /m "Choose the paper app or demo [1/2/D] "
if errorlevel 4 exit /b 1
if errorlevel 3 (
    "%PY%" -m atlas --demo
    goto selectport
)
set "CFG="
if exist costs.local.json set "CFG=--config costs.local.json"
set "PORT=7497"
if errorlevel 2 set "PORT=4002"
:menu
echo.
echo    ATLAS PAPER     Daily strategy research     Port %PORT%
echo.
echo    1   Test paper connection
echo    2   Read-only scan and report
echo    3   Open last report
echo    4   Start paper bot with live countdown
echo    5   Halt new entries
echo    6   Clear a halt after checking TWS
echo    7   Change paper app
echo    Q   Quit this menu
echo.
choice /c 1234567Q /n /m "Select [1-7/Q] "
if errorlevel 8 exit /b 0
if errorlevel 7 goto selectport
if errorlevel 6 goto resume
if errorlevel 5 goto halt
if errorlevel 4 goto paper
if errorlevel 3 goto report
if errorlevel 2 goto scan
"%PY%" -m atlas doctor --port %PORT%
goto menu
:scan
"%PY%" -m atlas scan --port %PORT% --open %CFG%
goto menu
:report
if exist "reports\latest.html" (start "" "reports\latest.html") else (echo Run a scan first.)
goto menu
:paper
echo This can submit simulated orders. Monitor the paper account and both exit orders.
echo Keep this window and TWS open. Press Ctrl+C to stop. Orders remain in TWS.
choice /c NY /n /m "Enable paper entries [N/Y]? "
if errorlevel 3 goto menu
if errorlevel 2 "%PY%" -m atlas paper --port %PORT% --loop %CFG%
goto menu
:halt
"%PY%" -m atlas halt
goto menu
:resume
"%PY%" -m atlas resume
goto menu
:missing
echo Install 64-bit Python 3.13 with the Python launcher, then reopen Start.cmd.
pause
exit /b 1
:failed
echo Setup failed. Check the message above and your Python installation or internet access.
pause
exit /b 1
