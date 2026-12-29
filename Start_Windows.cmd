@echo off
setlocal
where py.exe >nul 2>nul
if errorlevel 1 goto python
py -3 -I "%~dp0panasonic_mdt.py" %*
goto end
:python
python -I "%~dp0panasonic_mdt.py" %*
:end
set "result=%ERRORLEVEL%"
if not "%result%"=="0" pause
exit /b %result%
