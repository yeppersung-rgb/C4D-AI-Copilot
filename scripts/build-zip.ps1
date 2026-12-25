$ErrorActionPreference = "Stop"

$RootDir = Split-Path -Parent $PSScriptRoot
$SourcePlugin = Join-Path $RootDir "c4d_ai_copilot"
$OutZip = Join-Path $RootDir "c4d_ai_copilot.zip"

if (-not (Test-Path $SourcePlugin)) {
    Write-Host "[错误] 未找到插件目录: $SourcePlugin" -ForegroundColor Red
    exit 1
}

$TmpStage = Join-Path ([System.IO.Path]::GetTempPath()) ("c4d_ai_copilot_pkg_" + [Guid]::NewGuid().ToString("N").Substring(0, 8))
$StagePlugin = Join-Path $TmpStage "c4d_ai_copilot"
New-Item -ItemType Directory -Path $TmpStage -Force | Out-Null

try {
    Copy-Item -Path $SourcePlugin -Destination $StagePlugin -Recurse -Force
    Get-ChildItem -Path $StagePlugin -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    Get-ChildItem -Path $StagePlugin -Recurse -File -Filter "*.pyc" -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue

    if (Test-Path $OutZip) {
        Remove-Item -Path $OutZip -Force
    }
    Compress-Archive -Path $StagePlugin -DestinationPath $OutZip -CompressionLevel Optimal
    Write-Host "[打包成功] $OutZip" -ForegroundColor Green
} finally {
    if (Test-Path $TmpStage) {
        Remove-Item -Path $TmpStage -Recurse -Force -ErrorAction SilentlyContinue
    }
}
