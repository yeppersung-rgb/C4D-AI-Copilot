$ErrorActionPreference = "Stop"

$RootDir = Split-Path -Parent $PSScriptRoot
$SourcePlugin = Join-Path $RootDir "c4d_ai_copilot"
$MaxonAppData = Join-Path $env:APPDATA "Maxon"

Write-Host "========================================" -ForegroundColor Cyan
Write-Host "   C4D AI Copilot - Windows 一键安装" -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan

if (-not (Test-Path $SourcePlugin)) {
    Write-Host "[错误] 未找到插件目录: $SourcePlugin" -ForegroundColor Red
    exit 1
}

if (-not (Test-Path $MaxonAppData)) {
    Write-Host "[错误] 未检测到 Cinema 4D 配置目录（$MaxonAppData）。" -ForegroundColor Red
    Write-Host "请先运行一次 Cinema 4D（R25 / S26 / 2023 / 2024 / 2025+），或手动将 c4d_ai_copilot 文件夹复制到 C4D 的 plugins 目录。" -ForegroundColor Yellow
    exit 1
}

# Match Python 3 Cinema 4D GUI preference folders (R25, S26, 2023, 2024, 2025, 2026...), skipping _w/_x helpers and Python 2.7 R21
$TargetDirs = Get-ChildItem -Path $MaxonAppData -Directory | Where-Object {
    $_.Name -match '^Maxon Cinema 4D (R2[5-9]|S2[6-9]|20[2-9]\d)_[0-9A-Fa-f]+$'
}

$LegacyDirs = Get-ChildItem -Path $MaxonAppData -Directory | Where-Object {
    $_.Name -match '^Maxon Cinema 4D R(1\d|2[0-4])_'
}
if ($LegacyDirs.Count -gt 0) {
    Write-Host "[提示] 检测到旧版 Cinema 4D（Python 2.7，如 R21），已自动跳过：" -ForegroundColor DarkYellow
    foreach ($ld in $LegacyDirs) {
        Write-Host "       - $($ld.Name)" -ForegroundColor DarkYellow
    }
}

if ($TargetDirs.Count -eq 0) {
    Write-Host "[错误] 未找到支持的 Cinema 4D（R25 / S26 / 2023 / 2024 / 2025+）用户配置目录。" -ForegroundColor Red
    exit 1
}

foreach ($c4dDir in $TargetDirs) {
    $pluginsDir = Join-Path $c4dDir.FullName "plugins"
    $destDir = Join-Path $pluginsDir "c4d_ai_copilot"
    New-Item -ItemType Directory -Path $pluginsDir -Force | Out-Null
    if (Test-Path $destDir) {
        Remove-Item -Path $destDir -Recurse -Force
    }
    Copy-Item -Path $SourcePlugin -Destination $destDir -Recurse -Force
    Get-ChildItem -Path $destDir -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    Write-Host "[已安装] $($c4dDir.Name) -> $destDir" -ForegroundColor Green
}

Write-Host ""
Write-Host "安装完成！" -ForegroundColor Green
Write-Host "重启 Cinema 4D 后，点击顶部菜单「扩展 (Extensions) -> C4D AI Copilot」即可打开并停靠到界面任意位置。" -ForegroundColor White
