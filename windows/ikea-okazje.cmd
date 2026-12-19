@echo off
rem A single run of ikea_okazje.py on Windows (Task Scheduler).
rem Described in docs/advanced.md, section "Windows: Task Scheduler or WSL".
rem
rem Task Scheduler does not save program output, so this file appends
rem stdout and stderr to a log. The script's exit code (0, 1, 2, 78) goes to
rem the "Last Run Result" column (78 = 0x4E, configuration error).
rem
rem Variables you can override (optional, in the task or system settings):
rem   IKEA_OKAZJE_PYTHON - path to python.exe; default: .venv in the repo,
rem                        and without it the "py -3" launcher
rem   IKEA_OKAZJE_LOG    - log file; default: %USERPROFILE%\ikea_okazje.log

setlocal
set "REPO_DIR=%~dp0.."
set "PYTHONUNBUFFERED=1"
set "PYTHONUTF8=1"

if not defined IKEA_OKAZJE_LOG set "IKEA_OKAZJE_LOG=%USERPROFILE%\ikea_okazje.log"

if defined IKEA_OKAZJE_PYTHON (
    "%IKEA_OKAZJE_PYTHON%" "%REPO_DIR%\ikea_okazje.py" >> "%IKEA_OKAZJE_LOG%" 2>&1
) else if exist "%REPO_DIR%\.venv\Scripts\python.exe" (
    "%REPO_DIR%\.venv\Scripts\python.exe" "%REPO_DIR%\ikea_okazje.py" >> "%IKEA_OKAZJE_LOG%" 2>&1
) else (
    py -3 "%REPO_DIR%\ikea_okazje.py" >> "%IKEA_OKAZJE_LOG%" 2>&1
)
exit /b %ERRORLEVEL%
