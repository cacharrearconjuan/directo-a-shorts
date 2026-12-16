@echo off
rem Autoriza a directo-a-shorts a subir a YouTube (una sola vez).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0herramientas\autorizar_youtube.ps1"
pause
