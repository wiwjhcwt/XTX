param(
    [switch]$CheckOnly,
    [switch]$TestOnly,
    [int]$Port = 8765
)
$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Set-Location -LiteralPath $PSScriptRoot

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw 'Python 3.10+ is required. Install Python and add it to PATH.'
}
$versionCheck = & python -c 'import sys; print(sys.version); sys.exit(0 if sys.version_info >= (3,10) else 1)'
Write-Host $versionCheck
if ($LASTEXITCODE -ne 0) { throw 'Python 3.10+ is required.' }

$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    Write-Host 'Creating isolated Python environment...'
    & python -m venv (Join-Path $PSScriptRoot '.venv')
    if ($LASTEXITCODE -ne 0) { throw 'Could not create .venv. Check your Python installation.' }
}
if ($TestOnly) {
    & $python -m unittest discover -s tests -v
    if ($LASTEXITCODE -ne 0) { throw 'Tests failed.' }
    exit 0
}
Write-Host 'Checking local model and native tool calls...'
& $python agent.py --doctor
if ($LASTEXITCODE -ne 0) { throw 'Model check failed. Start the LM Studio server and load qwen/qwen3-4b-2507.' }
if ($CheckOnly) { exit 0 }
& $python server.py --port $Port
if ($LASTEXITCODE -ne 0) { throw 'Local demo stopped with an error.' }
