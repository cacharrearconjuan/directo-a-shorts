@echo off
rem Autoriza a directo-a-shorts en el canal principal, Cacharrear con Juan: subir Shorts y cambiarles la hora
rem (regla: a las 19:00, o 2 horas antes de un vídeo de ese día). Se repite solo si se cambian los permisos.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0herramientas\autorizar_youtube.ps1" -Principal
pause
