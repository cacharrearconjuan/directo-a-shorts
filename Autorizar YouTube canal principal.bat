@echo off
rem Autoriza a directo-a-shorts en el canal principal, Cacharrear con Juan: solo subir Shorts y leer el canal
rem (nunca editar vídeos ya subidos). Se repite solo si caduca o se quita el acceso.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0herramientas\autorizar_youtube.ps1" -Principal
pause
