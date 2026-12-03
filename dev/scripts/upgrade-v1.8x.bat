@echo off
setlocal
set "HERE=%~dp0"
if "%~1"=="" (
  python "%HERE%upgrade_to_v1_8x.py"
  pause
) else (
  python "%HERE%upgrade_to_v1_8x.py" %*
)
