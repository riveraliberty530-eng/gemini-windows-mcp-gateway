# Build a standalone single-file Windows executable using PyInstaller
param(
    [string]$PythonExe = "python"
)

$ErrorActionPreference = "Stop"

& $PythonExe -m PyInstaller `
    --onefile `
    --name gemini-mcp-gateway `
    --paths src `
    --clean `
    --noconfirm `
    scripts/pyinstaller_entry.py
if ($LASTEXITCODE -ne 0) {
    Write-Error "PyInstaller failed with exit code $LASTEXITCODE"
    exit $LASTEXITCODE
}
if (-not (Test-Path -LiteralPath "dist/gemini-mcp-gateway.exe")) {
    Write-Error "Build reported success but dist/gemini-mcp-gateway.exe is missing"
    exit 1
}

$hash = (Get-FileHash -Algorithm SHA256 -LiteralPath "dist/gemini-mcp-gateway.exe").Hash.ToLowerInvariant()
Set-Content -LiteralPath "dist/gemini-mcp-gateway.exe.sha256" -Value "$hash  gemini-mcp-gateway.exe" -Encoding ascii
Write-Host "Build completed: dist/gemini-mcp-gateway.exe (sha256 $hash)"
