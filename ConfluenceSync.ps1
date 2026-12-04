$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv/Scripts/python.exe'
if (!(Test-Path -LiteralPath $python)) {
    $python = 'python'
}
& $python (Join-Path $PSScriptRoot 'confluence_sync.py') @args
exit $LASTEXITCODE
