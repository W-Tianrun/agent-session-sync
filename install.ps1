# agent-session-sync installer (Windows PowerShell 5.1+)
#
#   powershell -ExecutionPolicy Bypass -File install.ps1
#   powershell -ExecutionPolicy Bypass -File install.ps1 -DataRepo D:\path\to\repo -InstallHook
param(
    [string]$ToolDir = '',
    [string]$DataRepo = '',
    [switch]$InstallHook,
    [switch]$InstallMcpBundle
)

$ErrorActionPreference = 'Stop'
if ([string]::IsNullOrWhiteSpace($ToolDir)) {
    $ToolDir = Join-Path $env:USERPROFILE '.memsync\tool'
}
$source = $PSScriptRoot

$python = Get-Command python.exe -ErrorAction SilentlyContinue
if (-not $python) { throw 'python.exe not found on PATH (need Python 3.9+)' }
Write-Host ('python = ' + $python.Source)

New-Item -ItemType Directory -Force -Path $ToolDir | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $env:USERPROFILE '.memsync\bin') | Out-Null

foreach ($item in 'memsync', 'memsync.py', 'memsync_hook.py', 'mcp_server.py', 'mcp-bundle', 'plugin', 'hooks', 'docs', 'tests') {
    $src = Join-Path $source $item
    if (Test-Path -LiteralPath $src) {
        Copy-Item -LiteralPath $src -Destination $ToolDir -Recurse -Force
    }
}
Get-ChildItem -LiteralPath $ToolDir -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue |
    ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force }
Write-Host ('tool installed to ' + $ToolDir)

$shim = Join-Path $env:USERPROFILE '.memsync\bin\memsync.cmd'
$shimText = "@echo off`r`nset PYTHONIOENCODING=utf-8`r`npython `"$ToolDir\memsync.py`" %*`r`n"
[System.IO.File]::WriteAllText($shim, $shimText)
Write-Host ('shim: ' + $shim)

if ($DataRepo) {
    if (-not (Test-Path -LiteralPath (Join-Path $DataRepo '.git'))) {
        throw ('not a git repository: ' + $DataRepo)
    }
    $configPath = Join-Path $env:USERPROFILE '.memsync\config.json'
    @{ repo = (Resolve-Path -LiteralPath $DataRepo).Path } | ConvertTo-Json |
        Set-Content -LiteralPath $configPath -Encoding UTF8
    Write-Host ('data repo recorded in ' + $configPath)

    if ($InstallHook) {
        $hookDir = Join-Path $DataRepo '.githooks'
        New-Item -ItemType Directory -Force -Path $hookDir | Out-Null
        Copy-Item -LiteralPath (Join-Path $source 'hooks\pre-commit') -Destination (Join-Path $hookDir 'pre-commit') -Force
        git -C $DataRepo config core.hooksPath .githooks
        Write-Host ('hook installed: ' + (Join-Path $hookDir 'pre-commit'))
    }
}

if ($InstallMcpBundle) {
    $bundleSrc = Join-Path $source 'mcp-bundle'
    $bundleDst = Join-Path $env:USERPROFILE '.memsync\dsh-bundle\memsync-mcp'
    New-Item -ItemType Directory -Force -Path $bundleDst | Out-Null
    Copy-Item -Path (Join-Path $bundleSrc '*') -Destination $bundleDst -Recurse -Force
    $templatePath = Join-Path $bundleDst 'cordis.patch.yml.template'
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    $template = [System.IO.File]::ReadAllText($templatePath, $utf8)
    $pythonPath = ((Get-Command python.exe).Source).Replace('\', '/')
    $serverPath = (Join-Path $ToolDir 'mcp_server.py').Replace('\', '/')
    $patch = $template.Replace('__PYTHON__', $pythonPath).Replace('__MCP_SERVER__', $serverPath)
    [System.IO.File]::WriteAllText((Join-Path $bundleDst 'cordis.patch.yml'), $patch, $utf8)
    Remove-Item -LiteralPath $templatePath -Force
    Write-Host ('MCP bundle ready: ' + $bundleDst)
    Write-Host '  DSH: Plugins -> Add plugin -> pick that folder, or plugin_manager install_bundle'
}

Write-Host ''
Write-Host 'Next:'

Write-Host '  1. install age and create a key (see docs/age-install.md)'
Write-Host '  2. register this machine public key in data/machines.json'
Write-Host '  3. DSH: Plugins -> Add plugin -> pick the plugin/ folder (memory_export)'
Write-Host ('  4. sync: ' + $shim + ' push')