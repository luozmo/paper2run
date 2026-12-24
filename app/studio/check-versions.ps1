# Exercise the workbench against isolated snapshots. Existing files stay in place.
[CmdletBinding()]
param([string[]]$Revisions = @("838617a", "9192b3a", "c94cf8f"))
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$python = Join-Path $root '.venv/Scripts/python.exe'
$qa = Join-Path $root ('artifacts/versions/' + [guid]::NewGuid().ToString('N').Substring(0,8))
New-Item -ItemType Directory -Path $qa | Out-Null
foreach ($ref in $Revisions) {
    if ($ref -notmatch '^[a-f0-9]{7,40}$') { throw 'Expected a commit ID' }
    $commit = git -C $root rev-parse --verify "$ref^{commit}"
    if ($LASTEXITCODE) { throw "Missing commit $ref" }
    $dest = Join-Path $qa $ref
    $archive = Join-Path $qa "$ref.zip"
    git -C $root archive -o $archive $commit app scripts tests pyproject.toml
    if ($LASTEXITCODE) { throw 'git archive failed' }
    Expand-Archive -LiteralPath $archive -DestinationPath $dest
    Copy-Item -LiteralPath $PSScriptRoot -Destination (Join-Path $dest 'app/studio') -Recurse
    Copy-Item -Path "$root/tests/test_studio*.py" -Destination "$dest/tests/"
    Push-Location $dest
    try {
        Write-Output "$dest $commit"
        & $python -m app.studio.check_reference
        if ($LASTEXITCODE) { throw 'CPU verification failed' }
        $suite = Get-ChildItem -Path 'tests/test_studio*.py' | ForEach-Object { $_.FullName }
        & $python -m pytest -q $suite --tb=short | Tee-Object -FilePath (Join-Path $qa "$ref.txt")
        if ($LASTEXITCODE) { throw 'Version tests failed' }
    } finally {
        Pop-Location
    }
}
