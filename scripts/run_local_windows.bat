@echo off
setlocal
cd /d "%~dp0\.."

echo.
echo ==========================================
echo   Cahngge - Local SSH Voice Cover Console
echo ==========================================
echo.

where py >nul 2>nul
if %errorlevel%==0 (
    py -3 -c "import sys; assert sys.version_info >= (3,10), 'Python 3.10 or newer is required'"
    if errorlevel 1 goto python_error
    if not exist ".venv-local\Scripts\python.exe" (
        py -3 -m venv .venv-local
        if errorlevel 1 goto install_error
    )
) else (
    python -c "import sys; assert sys.version_info >= (3,10), 'Python 3.10 or newer is required'"
    if errorlevel 1 goto python_error
    if not exist ".venv-local\Scripts\python.exe" (
        python -m venv .venv-local
        if errorlevel 1 goto install_error
    )
)

".venv-local\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto install_error
".venv-local\Scripts\python.exe" -m pip install -r requirements-local.txt
if errorlevel 1 goto install_error

echo.
echo Local console: http://127.0.0.1:8765
echo SSH credentials are not saved by this application.
echo Press Ctrl+C to stop the local console.
echo.
start "" http://127.0.0.1:8765
".venv-local\Scripts\python.exe" local_app.py
goto end

:python_error
echo ERROR: Python 3.10 or newer is required. Install Python and try again.
pause
exit /b 1

:install_error
echo ERROR: Local console dependency installation failed.
pause
exit /b 1

:end
endlocal
