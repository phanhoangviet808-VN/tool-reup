# Tao bieu tuong "Tool Reup TikTok" ngoai Desktop. File nay chi dung chu khong dau (PowerShell cu doc sai chu co dau).
param([string]$Dir = [Environment]::GetFolderPath('Desktop'))
$ErrorActionPreference = 'Stop'
$name = 'Tool Reup TikTok.lnk'
$file = Join-Path $Dir $name
if (-not (Test-Path -LiteralPath $file)) { (New-Object -ComObject WScript.Shell).CreateShortcut($file).Save() }
# Shell.Application ghi dung duong dan co dau tieng Viet, WScript.Shell thi khong
$l = (New-Object -ComObject Shell.Application).NameSpace($Dir).ParseName($name).GetLink
$l.Path = "$env:LOCALAPPDATA\Tool-reup\.venv\Scripts\pythonw.exe"
$l.Arguments = '"' + (Join-Path $PSScriptRoot 'mo_app.pyw') + '"'
$l.WorkingDirectory = $PSScriptRoot
$l.Description = 'Cat video + Dang TikTok'
$l.SetIconLocation((Join-Path $PSScriptRoot 'static\app.ico'), 0)
$l.Save()
Write-Host "`n  Xong: da co bieu tuong 'Tool Reup TikTok' ngoai Desktop.`n"
