@echo off
rem Starter Windows 10/11 Startup launcher template for Not Another POS.
rem Copy this file (or a shortcut to it) into:
rem   %APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\
rem
rem Keep NAPOS_DATA_DIR inside the till user's private profile directory.
rem Never store database passwords or key file paths in this script.

setlocal
if "%NAPOS_DATA_DIR%"=="" set "NAPOS_DATA_DIR=%LOCALAPPDATA%\napos\till"
if "%NAPOS_EXE%"=="" set "NAPOS_EXE=%LOCALAPPDATA%\napos\venv\Scripts\napos-gui.exe"
rem A final dot preserves the directory and keeps a backslash from escaping the closing quote.
set "NAPOS_DATA_ARG=%NAPOS_DATA_DIR%\."

if exist "%NAPOS_EXE%" (
    start "" "%NAPOS_EXE%" --trial "%NAPOS_DATA_ARG%" --fullscreen
) else (
    start "" napos-gui --trial "%NAPOS_DATA_ARG%" --fullscreen
)
endlocal
