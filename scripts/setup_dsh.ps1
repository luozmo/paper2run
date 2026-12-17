[CmdletBinding()]
param(
    [string]$InstallDir = "artifacts\dsh-runtime",
    [string]$DshHome = "artifacts\dsh-home-sdk",
    [string]$WorkspaceDir = "artifacts\dsh-workspace",
    [string]$Version = "0.2.1-rc.5",
    [string]$NodePath = $env:PAPER2RUN_NODE_BIN,
    [string]$NodeVersion = "24.9.0"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$InstallPath = if ([System.IO.Path]::IsPathRooted($InstallDir)) { $InstallDir } else { Join-Path $RepoRoot $InstallDir }
$DshHomePath = if ([System.IO.Path]::IsPathRooted($DshHome)) { $DshHome } else { Join-Path $RepoRoot $DshHome }
$WorkspacePath = if ([System.IO.Path]::IsPathRooted($WorkspaceDir)) { $WorkspaceDir } else { Join-Path $RepoRoot $WorkspaceDir }

function Write-Step([string]$Message) {
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Resolve-Executable([string]$Name, [string[]]$Fallbacks = @()) {
    $command = Get-Command $Name -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    foreach ($candidate in $Fallbacks) {
        if ($candidate -and (Test-Path -LiteralPath $candidate)) { return $candidate }
    }
    return $null
}

function Copy-NodeRuntime([string]$SourceNode, [string]$DestinationDir) {
    $sourcePath = (Resolve-Path -LiteralPath $SourceNode).Path
    if ([System.IO.Path]::GetFileName($sourcePath) -ne "node.exe") {
        throw "NodePath must point to node.exe: $SourceNode"
    }
    $sourceDir = Split-Path -Parent $sourcePath
    $destinationNode = Join-Path $DestinationDir "node.exe"
    if ($sourcePath -ieq $destinationNode) { return }

    New-Item -ItemType Directory -Force -Path $DestinationDir | Out-Null
    Get-ChildItem -LiteralPath $sourceDir -Force |
        Copy-Item -Destination $DestinationDir -Recurse -Force
}

Write-Step "Creating local runtime directories"
New-Item -ItemType Directory -Force -Path $InstallPath | Out-Null
New-Item -ItemType Directory -Force -Path $DshHomePath | Out-Null
New-Item -ItemType Directory -Force -Path $WorkspacePath | Out-Null

$NodeInstallDir = Join-Path $InstallPath "node"
$ProjectNode = Join-Path $NodeInstallDir "node.exe"

if ($NodePath) {
    Write-Step "Copying Node runtime from $NodePath"
    Copy-NodeRuntime -SourceNode $NodePath -DestinationDir $NodeInstallDir
}

if (-not (Test-Path -LiteralPath $ProjectNode)) {
    $nodeCandidates = @()
    if ($env:ProgramFiles) {
        $nodeCandidates += (Join-Path $env:ProgramFiles "nodejs\node.exe")
    }
    if ($env:LOCALAPPDATA) {
        $nodeCandidates += (Join-Path $env:LOCALAPPDATA "Programs\nodejs\node.exe")
    }
    $systemNode = Resolve-Executable "node.exe" $nodeCandidates
    if ($systemNode) {
        Write-Step "Copying system Node runtime"
        Copy-NodeRuntime -SourceNode $systemNode -DestinationDir $NodeInstallDir
    }
}

if (-not (Test-Path -LiteralPath $ProjectNode)) {
    Write-Step "Downloading Node.js v$NodeVersion"
    $zipUrl = "https://nodejs.org/dist/v$NodeVersion/node-v$NodeVersion-win-x64.zip"
    $tempDir = Join-Path $env:TEMP ("paper2run-node-" + [Guid]::NewGuid().ToString("N").Substring(0, 8))
    New-Item -ItemType Directory -Force -Path $tempDir | Out-Null
    try {
        $zipPath = Join-Path $tempDir "node.zip"
        Invoke-WebRequest -Uri $zipUrl -OutFile $zipPath -UseBasicParsing
        Expand-Archive -LiteralPath $zipPath -DestinationPath $tempDir -Force
        $extracted = Get-ChildItem -LiteralPath $tempDir -Directory |
            Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName "node.exe") } |
            Select-Object -First 1
        if (-not $extracted) { throw "Downloaded Node archive did not contain node.exe" }
        New-Item -ItemType Directory -Force -Path $NodeInstallDir | Out-Null
        Get-ChildItem -LiteralPath $extracted.FullName -Force |
            Copy-Item -Destination $NodeInstallDir -Recurse -Force
    } finally {
        Remove-Item -LiteralPath $tempDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

if (-not (Test-Path -LiteralPath $ProjectNode)) {
    throw "Node.js runtime was not configured. Install Node.js 24.9+ or pass -NodePath."
}

$env:Path = "$NodeInstallDir;$env:Path"
$nodeVersionText = (& $ProjectNode --version).Trim()
$versionParts = $nodeVersionText.TrimStart("v").Split("-")[0].Split(".")
$nodeMajor = [int]$versionParts[0]
$nodeMinor = [int]$versionParts[1]
if ($nodeMajor -lt 24 -or ($nodeMajor -eq 24 -and $nodeMinor -lt 9)) {
    throw "Node.js 24.9 or newer is required. Found $nodeVersionText."
}
Write-Host "Using project Node: $ProjectNode ($nodeVersionText)"

$dshBin = Join-Path $InstallPath "node_modules\.bin\dsh.cmd"
$needsDshInstall = $true
if (Test-Path -LiteralPath $dshBin) {
    $currentDshVersion = (& $dshBin --version 2>$null)
    if ($LASTEXITCODE -eq 0 -and ($currentDshVersion -join "`n").Trim() -eq $Version) {
        Write-Step "DSH $Version is already installed"
        $needsDshInstall = $false
    }
}

if ($needsDshInstall) {
    $pnpmCommand = $null
    $pnpmBaseArgs = @()
    $pnpm = Resolve-Executable "pnpm.cmd" @((Join-Path $NodeInstallDir "pnpm.cmd"))
    if ($pnpm) {
        $pnpmCommand = $pnpm
    } else {
        $corepack = Resolve-Executable "corepack.cmd" @((Join-Path $NodeInstallDir "corepack.cmd"))
        if ($corepack) {
            Write-Step "Enabling pnpm through corepack"
            & $corepack prepare pnpm@11.28.5 --activate
            if ($LASTEXITCODE -ne 0) { throw "Failed to activate pnpm through corepack." }
            $pnpmCommand = $corepack
            $pnpmBaseArgs = @("pnpm")
        } else {
            $npx = Resolve-Executable "npx.cmd" @((Join-Path $NodeInstallDir "npx.cmd"))
            if (-not $npx) { throw "pnpm, corepack and npx were not found." }
            $pnpmCommand = $npx
            $pnpmBaseArgs = @("--yes", "pnpm@11.28.5")
        }
    }

    function Invoke-Pnpm([string[]]$Arguments) {
        $effectiveArgs = @($pnpmBaseArgs) + $Arguments
        & $pnpmCommand @effectiveArgs
        if ($LASTEXITCODE -ne 0) { throw "pnpm command failed: $($Arguments -join ' ')" }
    }

    $packagePath = Join-Path $InstallPath "package.json"
    @{ private = $true; type = "module" } |
        ConvertTo-Json |
        Set-Content -LiteralPath $packagePath -Encoding utf8

    $pnpmWorkspacePath = Join-Path $InstallPath "pnpm-workspace.yaml"
    @(
        "allowBuilds:"
        "  '@deepseek-ai/dsh-subprocess-local': true"
        "  '@google/genai': true"
        "  koffi: true"
        "  node-pty: true"
        "  protobufjs: true"
    ) -join "`n" | Set-Content -LiteralPath $pnpmWorkspacePath -Encoding utf8

    Push-Location $InstallPath
    try {
        Write-Step "Installing @deepseek-ai/dsh@$Version"
        Invoke-Pnpm -Arguments @("add", "@deepseek-ai/dsh@$Version")
        Write-Step "Rebuilding native dependencies"
        Invoke-Pnpm -Arguments @("rebuild")
    } finally {
        Pop-Location
    }
}

if (-not (Test-Path -LiteralPath $dshBin)) {
    throw "DSH executable was not created: $dshBin"
}

Write-Step "Checking installed DSH version with project Node"
$env:DSH_HOME = $DshHomePath
$installedVersion = (& $dshBin --version).Trim()
if ($LASTEXITCODE -ne 0) { throw "DSH version check failed." }
if ($installedVersion -ne $Version) {
    throw "Unexpected DSH version. Expected $Version, found $installedVersion."
}

Write-Host ""
Write-Host "DSH setup completed successfully." -ForegroundColor Green
Write-Host "Node runtime: $ProjectNode"
Write-Host "DSH binary:   $dshBin"
Write-Host "DSH home:     $DshHomePath"
Write-Host "Workspace:    $WorkspacePath"
Write-Host "DSH version:  $installedVersion"
Write-Host ""
Write-Host "Next: create $DshHomePath\.credentials.yaml if it does not exist."
