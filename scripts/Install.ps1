param(
    [string]$Python = 'py',
    [string]$RuntimeDirectory
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
if (-not $RuntimeDirectory) {
    $RuntimeDirectory = Join-Path $repo '.venv'
}
if (Test-Path -LiteralPath $RuntimeDirectory) {
    throw '运行环境已存在，保留原环境；请指定新的 -RuntimeDirectory。'
}
if ($Python -eq 'py') {
    & $Python -3 -m venv $RuntimeDirectory
} else {
    & $Python -m venv $RuntimeDirectory
}
if ($LASTEXITCODE -ne 0) {
    throw 'Python (>=3.11) 虚拟环境未创建成功，未继续安装。'
}
$runtime = Join-Path $RuntimeDirectory 'Scripts\python.exe'
& $runtime -m pip install $repo
if ($LASTEXITCODE -ne 0) {
    throw '安装未完成。'
}
Write-Output "已安装到 $RuntimeDirectory；未修改云盘同步映射或 AI 客户端配置。"
