@echo off
setlocal
set "ROOT=%~dp0"
set "PYTHONPATH=%ROOT%;%PYTHONPATH%"
set "LOCAL_REDACTOR_CONFIG=%ROOT%rules\strict-gov.yaml"
"%ROOT%.venv\Scripts\python.exe" -m redactor %*
exit /b %ERRORLEVEL%
