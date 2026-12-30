@echo off
setlocal
pushd "%~dp0" || exit /b 1
chcp 65001 >nul
python.exe -I -B -X utf8 "%~dp0harness-team\install.py" --skill-only
set "rc=%errorlevel%"
popd
if not "%rc%"=="0" echo Local Team command failed. See details above.
if /I not "%~1"=="--quiet" pause
exit /b %rc%
