@echo off
rem vangogh launcher for Windows. From PowerShell:  & "<plugin root>\scripts\vangogh.cmd" <command>
rem Keep this file ASCII-only: cmd.exe parses batch files in the OEM code page.
rem Uses the interpreter recorded by the installer (VANGOGH_HOME\codex\python), else python on PATH.
setlocal
set "VANGOGH_PY=%VANGOGH_PYTHON%"
set "VANGOGH_STATE=%VANGOGH_HOME%"
if not defined VANGOGH_STATE set "VANGOGH_STATE=%USERPROFILE%\.vangogh"
if not defined VANGOGH_PY if exist "%VANGOGH_STATE%\codex\python" set /p VANGOGH_PY=<"%VANGOGH_STATE%\codex\python"
if defined VANGOGH_PY if not exist "%VANGOGH_PY%" set "VANGOGH_PY="
if not defined VANGOGH_PY set "VANGOGH_PY=python"
"%VANGOGH_PY%" "%~dp0vangogh_codex.py" %*
exit /b %ERRORLEVEL%
