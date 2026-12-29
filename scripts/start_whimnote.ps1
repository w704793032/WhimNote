# WhimNote v0.6.0 local backend launcher - DEBUG ONLY (the WhimNote scheduled task is disabled since 2026-12-29).
# Do not re-register the task; run only for temporary local debugging. Production runs on the remote server.
# ASCII-only so Windows PowerShell 5.1 can parse it regardless of file encoding.
$ErrorActionPreference = 'Stop'
# If port 8000 is already listening (e.g. a previous wrapper was ended but its Python child
# survived), exit now instead of starting a duplicate.
$listening = $false
try {
    $client = New-Object System.Net.Sockets.TcpClient
    $iar = $client.BeginConnect('127.0.0.1', 8000, $null, $null)
    if ($iar.AsyncWaitHandle.WaitOne(800)) { $client.EndConnect($iar); $listening = $true }
    $client.Close()
} catch { }
if ($listening) { exit 0 }

$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$logDir = Join-Path $root 'backend\data\logs'
New-Item -ItemType Directory -Path $logDir -Force | Out-Null
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
$outLog = Join-Path $logDir 'whimnote-v06.out.log'
$errLog = Join-Path $logDir 'whimnote-v06.err.log'
try {
    $p = Start-Process -FilePath $python -ArgumentList @('-m', 'uvicorn', 'app.main:app', '--app-dir', 'backend', '--host', '127.0.0.1', '--port', '8000') -WorkingDirectory $root -WindowStyle Hidden -RedirectStandardOutput $outLog -RedirectStandardError $errLog -PassThru
    Wait-Process -Id $p.Id -ErrorAction SilentlyContinue
    exit $p.ExitCode
} catch {
    Add-Content -Path $errLog -Value ('[{0}] launcher error: {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $_.Exception.Message) -Encoding UTF8
    exit 1
}
