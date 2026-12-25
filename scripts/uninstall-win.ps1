$ErrorActionPreference = "Stop"

$MaxonAppData = Join-Path $env:APPDATA "Maxon"

Write-Host "========================================" -ForegroundColor Cyan
Write-Host "   C4D AI Copilot - Windows 一键卸载" -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan

$Removed = 0
if (Test-Path $MaxonAppData) {
    Get-ChildItem -Path $MaxonAppData -Directory | ForEach-Object {
        $destDir = Join-Path $_.FullName "plugins\c4d_ai_copilot"
        if (Test-Path $destDir) {
            Remove-Item -Path $destDir -Recurse -Force
            Write-Host "[已卸载] $destDir" -ForegroundColor Green
            $Removed++
        }
    }
}

if ($Removed -eq 0) {
    Write-Host "[提示] 未在任何 Cinema 4D 插件目录中发现 c4d_ai_copilot。" -ForegroundColor Yellow
} else {
    Write-Host ""
    Write-Host "卸载完成！已从 $Removed 个 Cinema 4D 版本中移除插件。" -ForegroundColor Green
    Write-Host "（你的本地配置与历史聊天记录仍保留在 ~/.c4d-ai-copilot/，如需彻底清空可手动删除该文件夹。）" -ForegroundColor DarkGray
}
