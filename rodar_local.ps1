$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
$OutputEncoding = [Console]::OutputEncoding
$env:PYTHONUTF8 = '1'

$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$pythonPackages = ''
if (-not (Test-Path -LiteralPath $python)) {
    $python = (Get-Command python -ErrorAction Stop).Source
    $pythonPackages = Join-Path $PSScriptRoot 'python_packages'
}
$env:PYTHONPATH = $pythonPackages
$env:VANTAGEM_DB = Join-Path $PSScriptRoot 'data\vantagem.sqlite3'
$env:VANTAGEM_SECRET = [guid]::NewGuid().ToString('N')
$env:VANTAGEM_USER = 'local@vantagem.test'
$env:COOKIE_SECURE = '0'
$env:PORT = '8001'

& $python -c 'import flask, playwright, requests'
if ($LASTEXITCODE -ne 0) {
    throw 'Dependências locais indisponíveis. Verifique Python e a pasta python_packages.'
}
$hash = & $python -c 'from werkzeug.security import generate_password_hash; print(generate_password_hash(chr(79)+chr(102)+chr(101)+chr(114)+chr(116)+chr(97)+chr(115)+chr(50)+chr(48)+chr(50)+chr(54)+chr(33)))'
if ($LASTEXITCODE -ne 0 -or -not $hash) { throw 'Não consegui preparar o login local.' }
$env:VANTAGEM_PASSWORD_HASH = ($hash | Out-String).Trim()

& $python (Join-Path $PSScriptRoot 'database.py')
if ($LASTEXITCODE -ne 0) { throw 'Não consegui preparar/migrar o banco SQLite local.' }

$collectorJob = Start-Job -ArgumentList $PSScriptRoot, $python, $pythonPackages, $env:VANTAGEM_DB -ScriptBlock {
    param($Root, $Python, $PythonPackages, $DatabasePath)
    Set-Location -LiteralPath $Root
    $env:PYTHONPATH = $PythonPackages
    $env:VANTAGEM_DB = $DatabasePath
    $log = Join-Path $Root 'data\coleta-local.log'
    while ($true) {
        $started = Get-Date
        "=== Início da coleta: $($started.ToString('yyyy-MM-dd HH:mm:ss')) ===" | Out-File -FilePath $log -Append -Encoding utf8
        & $Python (Join-Path $Root 'coletar_bancos.py') *>&1 | Out-File -FilePath $log -Append -Encoding utf8
        "Código de saída: $LASTEXITCODE" | Out-File -FilePath $log -Append -Encoding utf8
        $remaining = [int](3600 - ((Get-Date) - $started).TotalSeconds)
        if ($remaining -gt 0) { Start-Sleep -Seconds $remaining }
    }
}

Write-Host 'Vantagem local: http://localhost:8001/login'
Write-Host 'E-mail: local@vantagem.test'
Write-Host 'Senha: Ofertas2026!'
Write-Host 'A coleta roda agora e depois a cada hora. Log: data\coleta-local.log'
Write-Host 'Mantenha esta janela aberta. Ctrl+C encerra o servidor e a coleta horária.'
try {
    & $python (Join-Path $PSScriptRoot 'server.py')
} finally {
    Stop-Job -Job $collectorJob -ErrorAction SilentlyContinue
    Remove-Job -Job $collectorJob -Force -ErrorAction SilentlyContinue
}
