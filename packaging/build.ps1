[CmdletBinding()]
param(
    [switch]$Installer,
    [switch]$SkipChecks,
    [string]$CertificateThumbprint = "",
    [string]$TimestampServer = "http://timestamp.digicert.com"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root

function Invoke-NativeCommand {
    param(
        [Parameter(Mandatory = $true)][scriptblock]$Command,
        [Parameter(Mandatory = $true)][string]$Description
    )
    # Windows PowerShell 5.1 turns native stderr output into a terminating
    # error when ErrorActionPreference is Stop, even for successful commands.
    # Merge the streams and check the real exit code instead.
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        # Stringify error records produced from native stderr, otherwise
        # PowerShell prints them as red NativeCommandError blocks even when
        # the command succeeds and exits with 0.
        & $Command 2>&1 | ForEach-Object { "$_" } | Out-Host
    }
    finally {
        $ErrorActionPreference = $previous
    }
    if ($LASTEXITCODE -ne 0) {
        throw "$Description failed with exit code $LASTEXITCODE"
    }
}

function Get-SignTool {
    $command = Get-Command signtool.exe -ErrorAction SilentlyContinue
    if ($command) {
        return $command.Source
    }
    $kitRoot = if (${env:ProgramFiles(x86)}) {
        Join-Path ${env:ProgramFiles(x86)} "Windows Kits\10\bin"
    } else {
        $null
    }
    if (-not $kitRoot -or -not (Test-Path $kitRoot)) {
        return $null
    }
    return Get-ChildItem -Path $kitRoot -Recurse -Filter signtool.exe -File -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -match '\\x64\\signtool.exe$' } |
        Sort-Object FullName -Descending |
        Select-Object -First 1 -ExpandProperty FullName
}

function Invoke-CodeSign {
    param([Parameter(Mandatory = $true)][string]$Path)
    if (-not $CertificateThumbprint) {
        return
    }
    $signTool = Get-SignTool
    if (-not $signTool) {
        throw "signtool.exe was not found. Install the Windows SDK or add signtool.exe to PATH."
    }
    Write-Host "Signing $Path..."
    Invoke-NativeCommand {
        & $signTool sign /sha1 $CertificateThumbprint /fd sha256 /tr $TimestampServer /td sha256 $Path
    } "Code signing"
}

try {
    if (-not $SkipChecks) {
        Write-Host "Running tests..."
        Invoke-NativeCommand { python -m pytest -q } "Tests"

        Write-Host "Running Ruff..."
        Invoke-NativeCommand { python -m ruff check src tests } "Ruff"

        Write-Host "Running mypy..."
        Invoke-NativeCommand { python -m mypy } "mypy"
    }

    Write-Host "Building FileOrganizer with PyInstaller..."
    Invoke-NativeCommand {
        python -m PyInstaller --noconfirm --clean --distpath dist --workpath build packaging\FileOrganizer.spec
    } "PyInstaller"

    $exe = Join-Path $root "dist\FileOrganizer\FileOrganizer.exe"
    if (-not (Test-Path $exe)) {
        throw "Expected executable was not created: $exe"
    }
    Invoke-CodeSign $exe
    Write-Host "Built $exe"

    if ($Installer) {
        $isccCandidates = @(
            "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
            "C:\Program Files\Inno Setup 6\ISCC.exe",
            (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe")
        )
        $iscc = $isccCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
        if (-not $iscc) {
            $iscc = (Get-Command iscc -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source)
        }
        if (-not $iscc) {
            throw "Inno Setup 6 was not found. Install it or run without -Installer."
        }

        Write-Host "Compiling installer with Inno Setup..."
        Invoke-NativeCommand { & $iscc "packaging\FileOrganizer.iss" } "Inno Setup"
        $installerPath = Join-Path $root "dist\installer\FileOrganizer-Setup.exe"
        Invoke-CodeSign $installerPath
        Write-Host "Installer written to dist\installer"
    }
}
finally {
    Pop-Location
}
