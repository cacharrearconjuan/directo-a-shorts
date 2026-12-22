# Autorizar YouTube para directo-a-shorts (se hace UNA vez, en tu PC con Windows).
# Pide el Client ID y el Client secret de Google Cloud, abre el navegador para que entres con la
# cuenta del canal Directo con Juan y deja el token de refresco en el portapapeles para GitHub.
# Permisos que pide: subir vídeos (youtube.upload) y ver el canal (youtube.readonly).
# Con -Principal autoriza el canal Cacharrear con Juan (Shorts de los vídeos largos) y el token va a
# YT_REFRESH_TOKEN_PRINCIPAL; sin él, Directo con Juan y YT_REFRESH_TOKEN, como siempre.
# Nunca pide editar vídeos (youtube.force-ssl): Juan no da ese permiso. Las horas de los Shorts ya
# programados las cambia él en Studio; el bot solo avisa.
param([switch]$Principal)
$ErrorActionPreference = 'Stop'
# Ojo: en PowerShell las variables no distinguen mayúsculas (por eso el canal esperado no se llama $canal, que pisaría la respuesta)
$canalEsperado = 'UCK4h49E7Bol5DD-szyOgFgQ'   # Directo con Juan
$nombreEsperado = 'Directo con Juan'
$secreto = 'YT_REFRESH_TOKEN'
if ($Principal) { $canalEsperado = 'UC6efY3r4Oiy0ns4ZEAVw4_A'; $nombreEsperado = 'Cacharrear con Juan'; $secreto = 'YT_REFRESH_TOKEN_PRINCIPAL' }
# PowerShell 5.1 en algunos equipos no usa TLS 1.2 por defecto, y Google lo exige
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

Write-Host ''
Write-Host '== Autorizar YouTube para directo-a-shorts ==' -ForegroundColor Cyan
# Si en Descargas (o en esta carpeta) está el JSON que da Google Cloud al crear el cliente o un
# secreto («Descargar JSON»), se usa ese y no hay que pegar nada.
$clientId = $null; $clientSecret = $null
$json = @(Get-ChildItem -Path (Join-Path $env:USERPROFILE 'Downloads'), $PSScriptRoot, (Split-Path $PSScriptRoot) `
          -Filter 'client_secret*.json' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending)
foreach ($f in $json) {
  try {
    $c = Get-Content -Raw -Encoding UTF8 $f.FullName | ConvertFrom-Json
    $d = if ($c.installed) { $c.installed } else { $c.web }
    if ($d.client_id -and $d.client_secret) {
      $clientId = $d.client_id; $clientSecret = $d.client_secret
      Write-Host "Uso el archivo $($f.Name) que hay en $($f.DirectoryName)." -ForegroundColor Green
      break
    }
  } catch { }
}
# Si no, pide los dos datos hasta que tengan buena pinta (pegados al revés o cortados dan «invalid_client»)
while (-not $clientId) {
  $leido = ((Read-Host 'Pega el ID de cliente (acaba en .apps.googleusercontent.com)') -replace '\s', '')
  if ($leido -match '^[0-9]+-[a-z0-9]+\.apps\.googleusercontent\.com$') { $clientId = $leido; break }
  if ($leido -like 'GOCSPX-*') { Write-Host 'Eso es el SECRETO, no el ID. Pega primero el ID de cliente.' -ForegroundColor Red }
  else { Write-Host "Eso no es un ID de cliente (tiene $($leido.Length) caracteres). Cópialo con el botón de copiar de Google Cloud." -ForegroundColor Red }
}
while (-not $clientSecret) {
  $clientSecret = ((Read-Host 'Pega el secreto del cliente (empieza por GOCSPX-)') -replace '\s', '')
  if ($clientSecret -like 'GOCSPX-*') { break }
  $clientSecret = $null
  Write-Host 'Eso no es el secreto: tiene que empezar por GOCSPX-.' -ForegroundColor Red
}
Write-Host "ID de cliente: $clientId" -ForegroundColor DarkGray
if (-not $clientId -or -not $clientSecret) { throw 'Faltan el Client ID o el Client secret.' }

function Base64Url([byte[]]$b) { [Convert]::ToBase64String($b).TrimEnd('=').Replace('+', '-').Replace('/', '_') }
$aleatorio = New-Object byte[] 32
[Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($aleatorio)
$verifier = Base64Url $aleatorio
$challenge = Base64Url ([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::ASCII.GetBytes($verifier)))
$state = [guid]::NewGuid().ToString('N')
$puerto = Get-Random -Minimum 49200 -Maximum 64900
$scope = 'https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly'
$necesarios = @('youtube.upload', 'youtube.readonly')

# Escucha la vuelta de Google en este PC. Si 127.0.0.1 da «acceso denegado» (pasa en algunos
# Windows sin permisos de administrador), se usa localhost: Google acepta los dos.
$listener = $null
foreach ($anfitrion in @('127.0.0.1', 'localhost')) {
  $redirect = "http://${anfitrion}:$puerto/"
  $listener = New-Object System.Net.HttpListener
  $listener.Prefixes.Add($redirect)
  try { $listener.Start(); break } catch [System.Net.HttpListenerException] { $listener = $null }
}
if (-not $listener) { throw 'No se pudo abrir el puerto local para la respuesta de Google.' }

$url = 'https://accounts.google.com/o/oauth2/v2/auth' +
  '?client_id=' + [uri]::EscapeDataString($clientId) +
  '&redirect_uri=' + [uri]::EscapeDataString($redirect) +
  '&response_type=code&access_type=offline&prompt=select_account%20consent' +
  '&scope=' + [uri]::EscapeDataString($scope) +
  '&code_challenge=' + $challenge + '&code_challenge_method=S256&state=' + $state

Write-Host ''
Write-Host "Se abre el navegador. ELIGE la cuenta del canal $nombreEsperado (o «Usar otra cuenta») y acepta." -ForegroundColor Yellow
Write-Host 'Si sale «Google no ha verificado esta aplicación»: Configuración avanzada > Ir a ... (no seguro).'
Start-Process $url
$ctx = $listener.GetContext()
$consulta = @{}
foreach ($par in $ctx.Request.Url.Query.TrimStart('?').Split('&')) {
  if ($par -match '^([^=]+)=(.*)$') { $consulta[$Matches[1]] = [uri]::UnescapeDataString($Matches[2].Replace('+', ' ')) }
}
$html = '<html><head><meta charset="utf-8"></head><body style="font-family:sans-serif;padding:40px">' +
        '<h2>Listo. Cierra esta pestaña y vuelve a la ventana de PowerShell.</h2></body></html>'
$bytes = [Text.Encoding]::UTF8.GetBytes($html)
$ctx.Response.ContentType = 'text/html; charset=utf-8'
$ctx.Response.OutputStream.Write($bytes, 0, $bytes.Length)
$ctx.Response.Close()
$listener.Stop()

if ($consulta['state'] -ne $state) { throw 'Respuesta inesperada (state distinto). Vuelve a empezar.' }
if (-not $consulta['code']) { throw ('Google no dio permiso: ' + $consulta['error']) }

$tok = Invoke-RestMethod -Method Post -Uri 'https://oauth2.googleapis.com/token' -Body @{
  code = $consulta['code']; client_id = $clientId; client_secret = $clientSecret
  redirect_uri = $redirect; grant_type = 'authorization_code'; code_verifier = $verifier
}
if (-not $tok.refresh_token) {
  throw 'Google no devolvió token de refresco. Quita el acceso de la app en myaccount.google.com/permissions y repite.'
}
# Google deja desmarcar permisos al aceptar: sin todos, el token no sirve para lo que tiene que hacer
foreach ($permiso in $necesarios) {
  if (-not ("$($tok.scope)" -match [regex]::Escape($permiso))) {
    throw "Falta el permiso $permiso. Repite y deja marcadas TODAS las casillas al aceptar."
  }
}
$respuesta = Invoke-RestMethod -Uri 'https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true' `
  -Headers @{ Authorization = 'Bearer ' + $tok.access_token }
$id = $respuesta.items[0].id
$nombre = $respuesta.items[0].snippet.title
Write-Host ''
$valido = $id -eq $canalEsperado   # (por el id exacto del canal, nunca por el nombre)
if (-not $valido) {
  Write-Host "OJO: has autorizado el canal «$nombre» ($id), que NO es $nombreEsperado." -ForegroundColor Red
  Write-Host "Repite y, al entrar, elige la cuenta o el canal de $nombreEsperado. No guardes este token." -ForegroundColor Red
  exit 1
}
Set-Clipboard -Value $tok.refresh_token
Write-Host "Canal autorizado: $nombre" -ForegroundColor Green
Write-Host 'El token de refresco ya está en el portapapeles.' -ForegroundColor Green
Write-Host 'Pégalo en GitHub > directo-a-shorts > Settings > Secrets and variables > Actions > New repository secret,'
Write-Host "con el nombre $secreto. No lo pegues en ningún chat."
Write-Host ''
Read-Host 'Cuando lo hayas guardado en GitHub, pulsa Intro para vaciar el portapapeles' | Out-Null
Set-Clipboard -Value ' '
Write-Host 'Portapapeles vaciado.' -ForegroundColor Green
