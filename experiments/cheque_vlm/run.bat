@echo off
REM Usage: run.bat "C:\path\to\image.jpg" ["second image" ...]
"%~dp0venv\Scripts\python.exe" "%~dp0cheque_vlm.py" %*
