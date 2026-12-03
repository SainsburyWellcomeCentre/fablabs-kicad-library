@echo off
rem Sets KiCad 10 up to use this library: double-click this file with KiCad closed.
rem It shows what it will change and asks before changing anything.
setlocal
set "PY=%ProgramFiles%\KiCad\10.0\bin\python.exe"
if not exist "%PY%" (
    echo KiCad 10 was not found in "%ProgramFiles%\KiCad\10.0".
    echo Install KiCad 10 from https://www.kicad.org/download/ and run this again.
    pause
    exit /b 1
)
"%PY%" "%~dp0tools\fablib" setup --confirm
pause
