@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>&1
if errorlevel 1 goto python
py -3 app.py
goto end
:python
where python >nul 2>&1
if errorlevel 1 goto missing
python app.py
goto end
:missing
echo Install Python 3.9 or newer from https://www.python.org/downloads/windows/
echo During installation, select Add Python to PATH.
:end
if errorlevel 1 pause
