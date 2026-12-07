@echo off
setlocal EnableExtensions
title Gigarow - build
cd /d "%~dp0"
echo ============================================================
echo  Gigarow - building the Windows program
echo  Folder: %CD%
echo ============================================================

if not exist "app.py" (
    echo.
    echo ERROR: app.py was not found next to this file.
    echo Extract the whole Gigarow.zip first ^(right-click ^> Extract All^), then run this file
    echo from the extracted folder - not from inside the zip.
    goto :fail
)

echo.
echo [1/6] Looking for Python...
call "%~dp0find_python.bat"
if not defined PY goto :fail
echo       Using %PY%

if not exist ".venv\Scripts\python.exe" (
    echo.
    echo [2/6] Creating a private Python environment in .venv ...
    "%PY%" -m venv .venv
    if errorlevel 1 ( echo ERROR: could not create .venv & goto :fail )
) else (
    echo [2/6] Python environment already exists.
)
set "VPY=%~dp0.venv\Scripts\python.exe"

echo.
echo [3/6] Installing libraries ^(first time: 3-10 minutes, about 400 MB^)...
"%VPY%" -m pip install --upgrade pip --disable-pip-version-check -q
"%VPY%" -m pip install -r requirements-dev.txt --disable-pip-version-check
if errorlevel 1 ( echo ERROR: library installation failed - check your internet connection. & goto :fail )

echo.
echo [4/6] Running the automated tests...
"%VPY%" -m pytest -q
if errorlevel 1 (
    echo WARNING: some tests failed. Please send a screenshot of the lines above.
    choice /c YN /m "Continue building anyway"
    if errorlevel 2 goto :fail
)

echo.
echo [5/6] Building Gigarow.exe ^(2-5 minutes^)...
"%VPY%" -m PyInstaller packaging\Gigarow.spec --noconfirm
if errorlevel 1 ( echo ERROR: PyInstaller failed. & goto :fail )
"dist\Gigarow\Gigarow.exe" --selftest
if errorlevel 1 ( echo ERROR: the built program failed its self-test. & goto :fail )

echo.
echo [6/6] Creating the installer...
call :find_iscc
if not defined ISCC (
    choice /c YN /m "Inno Setup (free) makes the installer. Download and install it now (about 7 MB)"
    if not errorlevel 2 (
        echo Downloading Inno Setup...
        powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; $ProgressPreference='SilentlyContinue'; Invoke-WebRequest -UseBasicParsing -Uri 'https://github.com/jrsoftware/issrc/releases/download/is-7_1_1/innosetup-7.1.1-x64.exe' -OutFile '%TEMP%\innosetup.exe'"
        if exist "%TEMP%\innosetup.exe" "%TEMP%\innosetup.exe" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CURRENTUSER
        call :find_iscc
    )
)
if not defined ISCC set "ISCC=none"
if exist "%ISCC%" (
    "%ISCC%" /Q packaging\installer.iss
    if errorlevel 1 ( echo WARNING: the installer could not be created. ) else ( echo       Installer: %CD%\Output )
) else (
    echo       Skipped: Inno Setup is not installed. The program itself is ready.
)

echo.
echo ============================================================
echo  DONE.  Program: %CD%\dist\Gigarow\Gigarow.exe
echo ============================================================
explorer "%CD%\dist\Gigarow"
pause
exit /b 0

:find_iscc
set "ISCC="
for %%I in (7 6) do (
    if not defined ISCC if exist "%ProgramFiles%\Inno Setup %%I\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup %%I\ISCC.exe"
    if not defined ISCC if exist "%ProgramFiles(x86)%\Inno Setup %%I\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup %%I\ISCC.exe"
    if not defined ISCC if exist "%LOCALAPPDATA%\Programs\Inno Setup %%I\ISCC.exe" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup %%I\ISCC.exe"
)
goto :eof

:fail
echo.
echo The build stopped. Scroll up to see the message, or send a screenshot of this window.
pause
exit /b 1
