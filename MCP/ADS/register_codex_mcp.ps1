param(
    [string]$Name = "keysight-ads",
    [string]$InstallRoot = "G:\Program Files\Keysight\ADS2026_Update1",
    [string]$Workspace = "",
    [string]$Token = ""
)

$ErrorActionPreference = "Stop"
$PackageRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$Python = Join-Path $PackageRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw "Project Python was not found: $Python. Create the .venv and install the package first."
}
if (-not $Workspace) {
    $Workspace = Join-Path $PackageRoot "workspace"
}
$RuntimeDirectory = Join-Path $PackageRoot ".runtime"
$RuntimeConfig = Join-Path $RuntimeDirectory "bridge_config.json"
New-Item -ItemType Directory -Path $RuntimeDirectory -Force | Out-Null
if (Test-Path -LiteralPath $RuntimeConfig -PathType Leaf) {
    $current = Get-Content -LiteralPath $RuntimeConfig -Raw | ConvertFrom-Json
    if (-not $Token) { $Token = [string]$current.token }
}
if (-not $Token) {
    $bytes = New-Object byte[] 32
    $generator = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $generator.GetBytes($bytes)
    }
    finally {
        $generator.Dispose()
    }
    $Token = ([BitConverter]::ToString($bytes) -replace '-', '').ToLowerInvariant()
}
$config = [ordered]@{
    host = "127.0.0.1"
    port = 48326
    token = $Token
    workspace_root = $Workspace
    timeout = 60
    max_message_bytes = 16777216
}
$configJson = $config | ConvertTo-Json
$utf8WithoutBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($RuntimeConfig, $configJson, $utf8WithoutBom)

$envArgs = @(
    "--env", "ADS_INSTALL_ROOT=$InstallRoot",
    "--env", "ADS_MCP_BRIDGE_CONFIG=$RuntimeConfig",
    "--env", "PYTHONUTF8=1"
)

& codex.cmd mcp remove $Name 2>$null
& codex.cmd mcp add $Name @envArgs -- $Python -m ads_mcp
if ($LASTEXITCODE -ne 0) {
    throw "codex mcp add failed with exit code $LASTEXITCODE"
}

Write-Host "Registered MCP: $Name"
Write-Host "Workspace: $Workspace"
Write-Host "Shared bridge configuration: $RuntimeConfig"
Write-Host "The ADS Addon and MCP server will read the same token from that file."
