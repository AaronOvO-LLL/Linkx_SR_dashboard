@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0workbench"
set "PYTHON_EXE="
set "PYTHON_ARGS="
if defined LINGSHI_PYTHON if exist "%LINGSHI_PYTHON%" set "PYTHON_EXE=%LINGSHI_PYTHON%"
if not defined PYTHON_EXE if exist ".venv\Scripts\python.exe" set "PYTHON_EXE=%CD%\.venv\Scripts\python.exe"
if not defined PYTHON_EXE (
    for /f "delims=" %%I in ('where python 2^>nul') do if not defined PYTHON_EXE set "PYTHON_EXE=%%I"
)
if not defined PYTHON_EXE (
    where py >nul 2>&1
    if not errorlevel 1 (
        set "PYTHON_EXE=py"
        set "PYTHON_ARGS=-3"
    )
)
if not defined PYTHON_EXE (
    echo [ERROR] Python not found. Set LINGSHI_PYTHON to python.exe.
    if /i not "%~1"=="--no-pause" pause
    exit /b 1
)
"%PYTHON_EXE%" %PYTHON_ARGS% tools\verify_project.py
set "VERIFY_RESULT=%ERRORLEVEL%"
echo.
if not "%VERIFY_RESULT%"=="0" echo [FAIL] Check the report path above for details.
if /i not "%~1"=="--no-pause" pause
exit /b %VERIFY_RESULT%
