@echo off
REM Finds a real Python 3.10-3.13 (not the Microsoft Store shortcut).
REM If none is found, offers to download Python 3.12 from python.org and install it for this user (no admin needed).
REM Result: variable PY holds the full path to python.exe, or is empty on failure.
set "PY="
call :search
if defined PY goto :eof

echo.
echo No Python 3.10 - 3.13 found. A newer Python (3.14, 3.15) cannot be used: the build tools do not support it yet.
echo Python 3.12 will be installed next to your Python, which stays your default.
choice /c YN /m "Download and install Python 3.12 from python.org now (about 25 MB, no admin rights needed)"
if errorlevel 2 goto :manual

set "PYSETUP=%TEMP%\python-3.12.10-amd64.exe"
echo Downloading Python 3.12.10 ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; $ProgressPreference='SilentlyContinue'; Invoke-WebRequest -UseBasicParsing -Uri 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe' -OutFile '%PYSETUP%'"
if not exist "%PYSETUP%" (
    echo The download failed. Check the internet connection, or install Python by hand.
    goto :manual
)
echo Installing Python 3.12 for this user (about 1 minute, a progress window may appear)...
"%PYSETUP%" /passive InstallAllUsers=0 PrependPath=0 Include_test=0 Include_launcher=0 Shortcuts=0
call :search
if defined PY (
    call echo Python installed: %%PY%%
    del "%PYSETUP%" >nul 2>&1
    goto :eof
)
echo Python setup finished but python.exe was not found.

:manual
echo.
echo Please install Python 3.12 from https://www.python.org/downloads/windows/
echo and tick "Add python.exe to PATH" during setup. Then run this file again.
set "PY="
goto :eof

:search
for %%V in (3.13 3.12 3.11 3.10) do (
    if not defined PY (
        py -%%V -c "import sys" >nul 2>&1 && for /f "delims=" %%P in ('py -%%V -c "import sys;print(sys.executable)"') do set "PY=%%P"
    )
)
for %%D in (Python313 Python312 Python311 Python310) do (
    if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\%%D\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\%%D\python.exe"
    if not defined PY if exist "%ProgramFiles%\%%D\python.exe" set "PY=%ProgramFiles%\%%D\python.exe"
)
goto :eof
