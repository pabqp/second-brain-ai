@echo off
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python no encontrado en PATH. Instala Python 3.11+ primero.
    pause
    exit /b 1
)

echo ========================================================
echo   SECOND BRAIN AI - Iniciando servidor local
echo ========================================================
echo   Configuracion: config.json
echo   Si falta algun dato, se abrira el formulario web automaticamente.
echo   Pulsa Ctrl+C para detener el servidor.
echo ========================================================
echo.

python -B main.py
pause
