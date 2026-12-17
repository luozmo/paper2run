[CmdletBinding()]
param(
    [string]$PythonPath = "",
    [string]$NodePath = $env:PAPER2RUN_NODE_BIN,
    [switch]$SkipPythonInstall
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

function Write-Step([string]$Message) {
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Resolve-Python {
    if ($PythonPath) {
        if (-not (Test-Path -LiteralPath $PythonPath)) { throw "PythonPath not found: $PythonPath" }
        return (Resolve-Path -LiteralPath $PythonPath).Path
    }
    $python = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($python) { return $python.Source }
    $py = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($py) { return $py.Source }
    return $null
}

Write-Step "Preparing Python environment"
$venvDir = Join-Path $RepoRoot ".venv"
$venvPython = Join-Path $venvDir "Scripts\python.exe"
if (-not (Test-Path -LiteralPath $venvPython)) {
    $python = Resolve-Python
    if (-not $python) { throw "Python was not found. Install Python 3.10+ first." }
    & $python -m venv $venvDir
    if ($LASTEXITCODE -ne 0) { throw "Failed to create Python virtual environment." }
}

if (-not $SkipPythonInstall) {
    & $venvPython -m pip install -e ".[dev]"
    if ($LASTEXITCODE -ne 0) { throw "Failed to install Python dependencies." }
}

Write-Step "Preparing Node and DSH runtime"
$setupDsh = Join-Path $PSScriptRoot "setup_dsh.ps1"
if (-not (Test-Path -LiteralPath $setupDsh)) { throw "Missing setup script: $setupDsh" }
if ($NodePath) {
    & $setupDsh -NodePath $NodePath
} else {
    & $setupDsh
}
if ($LASTEXITCODE -ne 0) { throw "DSH runtime setup failed." }

Write-Step "Checking Git and Docker"
$git = Get-Command git.exe -ErrorAction SilentlyContinue
if ($git) {
    Write-Host "Git: $($git.Source)"
} else {
    Write-Warning "Git was not found. Install Git before repository discovery."
}

$dockerCandidates = @("docker.exe")
if ($env:ProgramFiles) {
    $dockerCandidates += (Join-Path $env:ProgramFiles "Docker\Docker\resources\bin\docker.exe")
}
$docker = $null
foreach ($candidate in $dockerCandidates) {
    $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
    if ($cmd) { $docker = $cmd.Source; break }
    if (Test-Path -LiteralPath $candidate) { $docker = $candidate; break }
}
if ($docker) {
    Write-Host "Docker: $docker"
} else {
    Write-Warning "Docker was not found. Install Docker Desktop before environment builds."
}

Write-Host ""
Write-Host "Paper2Run runtime setup completed." -ForegroundColor Green
Write-Host "Python: $venvPython"
Write-Host "Node:   $(Join-Path $RepoRoot 'artifacts\dsh-runtime\node\node.exe')"
Write-Host "DSH:    $(Join-Path $RepoRoot 'artifacts\dsh-runtime\node_modules\.bin\dsh.cmd')"
Write-Host ""
Write-Host "Run Paper2Run with the explicit Python path:"
Write-Host "  .\.venv\Scripts\python.exe scripts\run_paper.py path\to\paper.pdf --job-id demo"
