@echo off
setlocal
cd /d "%~dp0"

echo ========================================================
echo   SECOND BRAIN AI - Instalador (Windows)
echo ========================================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python no encontrado en PATH. Instala Python 3.11+ primero.
    pause
    exit /b 1
)

echo [1/3] Instalando dependencias en Python del sistema...
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Error instalando dependencias.
    pause
    exit /b 1
)

echo [2/3] Comprobando archivo config.json...
if not exist "config.json" (
    python -B -c "from config import Config; Config.load()"
    echo Archivo config.json inicializado con valores por defecto.
) else (
    echo Archivo config.json listo.
)

echo [3/3] Verificando soporte SQLite FTS5...
python -B -c "import sqlite3; c=sqlite3.connect(':memory:'); c.execute('CREATE VIRTUAL TABLE t USING fts5(x)'); print('SQLite FTS5 OK')"
if errorlevel 1 (
    echo [AVISO] SQLite FTS5 no esta disponible en este Python.
)

echo.
echo Instalacion completada. Ejecuta start.bat para iniciar SECOND BRAIN AI.
echo Si falta algun dato en config.json, se abrira el formulario de configuracion automaticamente.
pause
