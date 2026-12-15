# 重建桌面快捷方式：换盘、换机、改启动器后都只需要重跑这一个脚本。
# 目标固定为 powershell.exe 隐藏窗口 + tools\open-local-web.ps1，
# 因为本地控制台是"关页面即退出"的按需进程，不适合常驻。

param(
    [string]$Root = '',
    [string]$Name = 'AI员工项目',
    [string]$Launcher = '',
    [string]$IconPath = '',
    [string]$Description = '打开 AI 员工（Bandi）本地工作台',
    [string]$Desktop = '',
    [switch]$NoIcon
)

$ErrorActionPreference = 'Stop'

if ([string]::IsNullOrWhiteSpace($Root)) {
    $Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
} else {
    $Root = (Resolve-Path -LiteralPath $Root).Path
}
if ([string]::IsNullOrWhiteSpace($Launcher)) {
    $Launcher = Join-Path $Root 'tools\open-local-web.ps1'
}
if (-not (Test-Path -LiteralPath $Launcher)) {
    throw "Launcher not found: $Launcher"
}
if ([string]::IsNullOrWhiteSpace($Desktop)) {
    $Desktop = [Environment]::GetFolderPath('Desktop')
}
if (-not (Test-Path -LiteralPath $Desktop)) {
    throw "Desktop not found: $Desktop"
}
if ([string]::IsNullOrWhiteSpace($IconPath)) {
    $IconPath = Join-Path $Root 'var\assets\bandi.ico'
}

function New-BandiIcon([string]$Path) {
    Add-Type -AssemblyName System.Drawing
    $size = 256
    $bitmap = New-Object System.Drawing.Bitmap($size, $size)
    $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
    $graphics.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $graphics.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::AntiAliasGridFit
    $gold = [System.Drawing.Color]::FromArgb(212, 175, 55)
    $ink = [System.Drawing.Color]::FromArgb(17, 21, 28)

    $graphics.Clear([System.Drawing.Color]::Transparent)
    $shape = New-Object System.Drawing.Drawing2D.GraphicsPath
    $r = 44
    $w = $size - 1
    $shape.AddArc(0, 0, $r, $r, 180, 90)
    $shape.AddArc($w - $r, 0, $r, $r, 270, 90)
    $shape.AddArc($w - $r, $w - $r, $r, $r, 0, 90)
    $shape.AddArc(0, $w - $r, $r, $r, 90, 90)
    $shape.CloseFigure()
    $fill = New-Object System.Drawing.SolidBrush($ink)
    $graphics.FillPath($fill, $shape)
    $pen = New-Object System.Drawing.Pen($gold, 8)
    $graphics.DrawPath($pen, $shape)

    $font = New-Object System.Drawing.Font('Segoe UI Semibold', 104, [System.Drawing.FontStyle]::Bold, [System.Drawing.GraphicsUnit]::Pixel)
    $textBrush = New-Object System.Drawing.SolidBrush($gold)
    $format = New-Object System.Drawing.StringFormat
    $format.Alignment = [System.Drawing.StringAlignment]::Center
    $format.LineAlignment = [System.Drawing.StringAlignment]::Center
    $graphics.DrawString('AI', $font, $textBrush, (New-Object System.Drawing.RectangleF(0, 8, $size, 168)), $format)
    $bar = New-Object System.Drawing.SolidBrush($gold)
    $graphics.FillRectangle($bar, 88, 196, 80, 12)

    $graphics.Dispose()
    $png = New-Object System.IO.MemoryStream
    $bitmap.Save($png, [System.Drawing.Imaging.ImageFormat]::Png)
    $bitmap.Dispose()

    # ICO 容器 + 单张 PNG 负载：Vista 以后直接支持，省掉 BMP 掩码换算。
    $pngBytes = $png.ToArray()
    $stream = New-Object System.IO.MemoryStream
    $writer = New-Object System.IO.BinaryWriter($stream)
    $writer.Write([UInt16]0)
    $writer.Write([UInt16]1)
    $writer.Write([UInt16]1)
    $writer.Write([Byte]0)
    $writer.Write([Byte]0)
    $writer.Write([Byte]0)
    $writer.Write([Byte]0)
    $writer.Write([UInt16]1)
    $writer.Write([UInt16]32)
    $writer.Write([UInt32]$pngBytes.Length)
    $writer.Write([UInt32]22)
    $writer.Write($pngBytes)
    $writer.Flush()

    New-Item -ItemType Directory -Path (Split-Path -Parent $Path) -Force | Out-Null
    [IO.File]::WriteAllBytes($Path, $stream.ToArray())
    $writer.Dispose()
    $png.Dispose()

    return $Path
}

$iconReady = $false
if (-not $NoIcon) {
    if (-not (Test-Path -LiteralPath $IconPath)) {
        New-BandiIcon $IconPath | Out-Null
    }
    $iconReady = Test-Path -LiteralPath $IconPath
}

$powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$target = Join-Path $Desktop "$Name.lnk"
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($target)
$shortcut.TargetPath = $powershell
$shortcut.Arguments = '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}"' -f $Launcher
$shortcut.WorkingDirectory = $Root
$shortcut.Description = $Description
$shortcut.WindowStyle = 1
if ($iconReady) {
    $shortcut.IconLocation = "$IconPath,0"
}
$shortcut.Save()

[pscustomobject]@{
    shortcut = $target
    target = $powershell
    arguments = '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}"' -f $Launcher
    working_directory = $Root
    icon = $(if ($iconReady) { $IconPath } else { 'unchanged' })
    exists = (Test-Path -LiteralPath $target)
} | ConvertTo-Json -Depth 3