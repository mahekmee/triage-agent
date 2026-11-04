# Wrapper for chat agents / automation on Windows.
#
# Usage:
#   .\scripts\run_triage.ps1 "checkout error rate 35%"

param(
    [Parameter(Position = 0)]
    [string]$Alert
)

$ErrorActionPreference = "Stop"

if ([string]::IsNullOrWhiteSpace($Alert)) {
    [Console]::Error.WriteLine('Usage: .\scripts\run_triage.ps1 "<alert text>"')
    exit 1
}

$RepoRoot = Split-Path -Parent $PSScriptRoot
$Activate = Join-Path $RepoRoot ".venv\Scripts\Activate.ps1"

if (-not (Test-Path -LiteralPath $Activate)) {
    [Console]::Error.WriteLine(
        "Virtual environment not found at '$RepoRoot\.venv'. Create it with: py -m venv .venv"
    )
    exit 1
}

Push-Location $RepoRoot
try {
    . $Activate

    # Work even when the package was not installed with `pip install -e .`.
    $pythonPath = Join-Path $RepoRoot "src"
    if ($env:PYTHONPATH) {
        $pythonPath = "$pythonPath;$env:PYTHONPATH"
    }
    $env:PYTHONPATH = $pythonPath

    python -m triage_agent --format markdown --quiet $Alert
    if ($LASTEXITCODE -eq 0) {
        exit 0
    }
    exit 1
}
catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
finally {
    Pop-Location
}
