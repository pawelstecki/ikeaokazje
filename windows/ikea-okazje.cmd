@echo off
rem Jedno uruchomienie ikea_okazje.py pod Windows (Harmonogram zadan).
rem Opis w docs/zaawansowane.md, sekcja "Windows: Harmonogram zadan".
rem
rem Harmonogram zadan nie zapisuje wyjscia programu, wiec ten plik dopisuje
rem stdout i stderr do logu. Kod wyjscia skryptu (0, 1, 2, 78) trafia do
rem kolumny "Wynik ostatniego uruchomienia" (78 = 0x4E, blad konfiguracji).
rem
rem Zmienne do nadpisania (opcjonalnie, w ustawieniach zadania albo systemu):
rem   IKEA_OKAZJE_PYTHON - sciezka do python.exe; domyslnie .venv z repo,
rem                        a bez niego launcher "py -3"
rem   IKEA_OKAZJE_LOG    - plik logu; domyslnie %USERPROFILE%\ikea_okazje.log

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
