$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Push-Location $Root
try {
    $Version = "0.1.0"
    $DistDir = Join-Path $Root "dist\PDFAnnotationCloner"
    $ZipPath = Join-Path $Root "dist\PDFAnnotationCloner-v$Version-win64-portable.zip"

    function Remove-PathWithRetry([string]$TargetPath) {
        if (-not (Test-Path $TargetPath)) { return }
        for ($attempt = 1; $attempt -le 5; $attempt++) {
            try {
                Remove-Item -Recurse -Force $TargetPath -ErrorAction Stop
                return
            }
            catch {
                if ($attempt -eq 5) { throw }
                Start-Sleep -Milliseconds 700
            }
        }
    }

    Write-Host "Cleaning previous build artifacts..."
    Remove-PathWithRetry (Join-Path $Root "build")
    Remove-PathWithRetry $DistDir
    Remove-PathWithRetry $ZipPath

    Write-Host "Running PyInstaller..."
    python -m PyInstaller --noconfirm (Join-Path $Root "packaging\pdf_cloner.spec")
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }

    Write-Host "Preparing portable directory..."
    Copy-Item (Join-Path $Root "README.md") (Join-Path $DistDir "README.md") -Force
    $ConfigDir = Join-Path $DistDir "config"
    New-Item -ItemType Directory -Force -Path $ConfigDir | Out-Null
    Set-Content -Path (Join-Path $ConfigDir ".keep") -Value "Portable settings (settings.json) are stored in this folder."

    Write-Host "Creating portable ZIP archive..."
    Compress-Archive -Path $DistDir -DestinationPath $ZipPath -Force

    $ZipInfo = Get-Item $ZipPath
    $SizeMB = [Math]::Round($ZipInfo.Length / 1MB, 2)
    $Hash = (Get-FileHash -Algorithm SHA256 $ZipPath).Hash

    Write-Host "Release built successfully:"
    Write-Host "  Path:   $ZipPath"
    Write-Host "  Size:   $SizeMB MB"
    Write-Host "  SHA256: $Hash"
}
finally {
    Pop-Location
}
