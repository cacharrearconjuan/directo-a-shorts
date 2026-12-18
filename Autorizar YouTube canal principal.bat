@echo off
rem Autoriza a directo-a-shorts a subir Shorts al canal principal, Cacharrear con Juan (una sola vez).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0herramientas\autorizar_youtube.ps1" -Principal
pause
