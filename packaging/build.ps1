[CmdletBinding()]
param(
    [switch]$Installer,
    [switch]$SkipChecks
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root

try {
    if (-not $SkipChecks) {
        Write-Host "Running tests..."
        python -m pytest -q
        if ($LASTEXITCODE -ne 0) {
            throw "Tests failed with exit code $LASTEXITCODE"
        }

        Write-Host "Running Ruff..."
        python -m ruff check src tests
        if ($LASTEXITCODE -ne 0) {
            throw "Ruff failed with exit code $LASTEXITCODE"
        }

        Write-Host "Running mypy..."
        python -m mypy
        if ($LASTEXITCODE -ne 0) {
            throw "mypy failed with exit code $LASTEXITCODE"
        }
    }

    Write-Host "Building FileOrganizerStealth with PyInstaller..."
    python -m PyInstaller --noconfirm --clean --distpath dist --workpath build packaging\FileOrganizerStealth.spec
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed with exit code $LASTEXITCODE"
    }

    $exe = Join-Path $root "dist\FileOrganizerStealth\FileOrganizerStealth.exe"
    if (-not (Test-Path $exe)) {
        throw "Expected executable was not created: $exe"
    }
    Write-Host "Built $exe"

    if ($Installer) {
        $isccCandidates = @(
            "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
            "C:\Program Files\Inno Setup 6\ISCC.exe"
        )
        $iscc = $isccCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
        if (-not $iscc) {
            $iscc = (Get-Command iscc -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source)
        }
        if (-not $iscc) {
            throw "Inno Setup 6 was not found. Install it or run without -Installer."
        }

        Write-Host "Compiling installer with Inno Setup..."
        & $iscc "packaging\FileOrganizerStealth.iss"
        if ($LASTEXITCODE -ne 0) {
            throw "Inno Setup failed with exit code $LASTEXITCODE"
        }
        Write-Host "Installer written to dist\installer"
    }
}
finally {
    Pop-Location
}
