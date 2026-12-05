@echo off
setlocal
cd /d "%~dp0"
echo Host 3 - instalando as bibliotecas necessarias...
where python >nul 2>nul
if errorlevel 1 (
  echo.
  echo Python nao foi encontrado.
  echo Instale em https://www.python.org/downloads/ marcando "Add python.exe to PATH"
  echo e depois rode este arquivo de novo.
  start https://www.python.org/downloads/
  pause
  exit /b 1
)
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
if errorlevel 1 (
  echo.
  echo Falhou. Veja a mensagem acima e abra uma issue se precisar de ajuda.
  pause
  exit /b 1
)
echo.
echo Pronto. Agora de dois cliques em ABRIR_HOST3.vbs
pause
