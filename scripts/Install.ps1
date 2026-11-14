param([string]$Python = 'py', [string]$RuntimeDirectory)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
if (-not $RuntimeDirectory) { $RuntimeDirectory = Join-Path $repo '.venv' }
if (Test-Path -LiteralPath $RuntimeDirectory) { throw '运行环境已存在，保留它；请指定新的RuntimeDirectory。' }
if ($Python -eq 'py') { & $Python -3.12 -m venv $RuntimeDirectory }
else { & $Python -m venv $RuntimeDirectory }
if ($LASTEXITCODE -ne 0) { throw 'Python3.12环境未创建，未继续安装。' }
$runtime = Join-Path $RuntimeDirectory 'Scripts\python.exe'
& $runtime -m pip install $repo
if ($LASTEXITCODE -ne 0) { throw '安装未完成。' }
Write-Output "已安装到 $RuntimeDirectory；未修改云盘映射或AI配置。"
