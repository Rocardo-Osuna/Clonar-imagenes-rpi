@echo off
setlocal
cd /d "%~dp0"
echo ============================================================
echo  Constructor de vigia_sd_clone.exe  (PyInstaller)
echo ============================================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] No se encontro Python en el PATH.
    echo         Instala Python desde https://python.org y vuelve a intentarlo.
    pause
    exit /b 1
)

echo [1/4] Verificando PyInstaller...
python -c "import PyInstaller" >nul 2>nul
if errorlevel 1 (
    echo       instalando pyinstaller (primera vez, necesita internet)...
    python -m pip install --upgrade pyinstaller
    if errorlevel 1 (
        echo [ERROR] fallo el pip install de pyinstaller.
        pause
        exit /b 1
    )
)

echo [2/4] Limpiando artefactos anteriores...
if exist build rmdir /s /q build
if exist dist  rmdir /s /q dist
del /q vigia_sd_clone.spec 2>nul

echo [3/4] Compilando (onefile + ventana + UAC admin + pishrink embebido)...
python -m PyInstaller --noconfirm --onefile --windowed --uac-admin ^
    --name vigia_sd_clone ^
    --add-data "pishrink.sh;." ^
    vigia_sd_clone.py
if errorlevel 1 (
    echo [ERROR] fallo PyInstaller - revisa los errores de arriba.
    pause
    exit /b 1
)

echo [4/4] Resultado:
if exist dist\vigia_sd_clone.exe (
    for %%F in (dist\vigia_sd_clone.exe) do echo       dist\vigia_sd_clone.exe  -  %%~zF bytes
    echo.
    echo  LISTO. Copia ese UN archivo a la PC destino y dale doble clic.
    echo  - No necesita Python.
    echo  - Primera vez: el preflicht te guiara si falta WSL2/Ubuntu.
    echo  - Requiere Windows10/11 y aceptar el UAC.
) else (
    echo [ERROR] no se genero el archivo.
    pause
    exit /b 1
)
echo.
pause
