# WhimNote v0.6.0 local backend launcher (run by the 'WhimNote' logon scheduled task).
# ASCII-only so Windows PowerShell 5.1 can parse it regardless of file encoding.
$ErrorActionPreference = 'Stop'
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
