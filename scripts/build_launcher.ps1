$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Csc = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $Csc)) {
    throw "C# compiler not found at $Csc"
}

$OutExe = Join-Path $Root "PDFAnnotationCloner.exe"
$SourceCs = Join-Path $Root "packaging\launcher.cs"
$IconPath = Join-Path $Root "src\pdf_cloner\assets\app_icon.ico"
if (-not (Test-Path $IconPath)) {
    throw "Icon not found at $IconPath"
}

& $Csc /nologo /target:winexe /optimize+ /win32icon:"$IconPath" /reference:System.Windows.Forms.dll /out:"$OutExe" "$SourceCs"
if ($LASTEXITCODE -ne 0) {
    throw "csc.exe failed with exit code $LASTEXITCODE"
}

$Info = Get-Item $OutExe
$SizeKB = [Math]::Round($Info.Length / 1KB, 2)
Write-Host "Built root launcher: $OutExe ($SizeKB KB)"
