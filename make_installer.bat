@echo off
setlocal EnableExtensions
title Gigarow - make installer
cd /d "%~dp0"
if not exist "dist\Gigarow\Gigarow.exe" (
    echo Gigarow.exe has not been built yet. Run build_exe_windows.bat first.
    goto :end
)
call :find_iscc
if not defined ISCC (
    echo Inno Setup ^(free^) is needed to make the installer.
    choice /c YN /m "Download and install Inno Setup 7.1.1 from GitHub now (about 7 MB)"
    if errorlevel 2 goto :end
    echo Downloading Inno Setup...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; $ProgressPreference='SilentlyContinue'; Invoke-WebRequest -UseBasicParsing -Uri 'https://github.com/jrsoftware/issrc/releases/download/is-7_1_1/innosetup-7.1.1-x64.exe' -OutFile '%TEMP%\innosetup.exe'"
    if not exist "%TEMP%\innosetup.exe" (
        echo Download failed. Install Inno Setup by hand from https://jrsoftware.org/isdl.php and run this file again.
        goto :end
    )
    echo Installing Inno Setup ^(about 30 seconds^)...
    "%TEMP%\innosetup.exe" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CURRENTUSER
    call :find_iscc
)
if not defined ISCC (
    echo Inno Setup was not found after installing. Install it by hand from https://jrsoftware.org/isdl.php
    goto :end
)
echo Using %ISCC%
echo Creating the installer...
"%ISCC%" packaging\installer.iss
if errorlevel 1 (
    echo.
    echo ERROR: the installer could not be created. Please send a screenshot of the lines above.
    goto :end
)
echo.
echo ============================================================
echo  DONE.  Installer: %CD%\Output
echo ============================================================
explorer "%CD%\Output"
goto :end

:find_iscc
set "ISCC="
for %%I in (7 6) do (
    if not defined ISCC if exist "%ProgramFiles%\Inno Setup %%I\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup %%I\ISCC.exe"
    if not defined ISCC if exist "%ProgramFiles(x86)%\Inno Setup %%I\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup %%I\ISCC.exe"
    if not defined ISCC if exist "%LOCALAPPDATA%\Programs\Inno Setup %%I\ISCC.exe" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup %%I\ISCC.exe"
)
goto :eof

:end
pause
