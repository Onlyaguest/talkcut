# AI 剪辑台 · Windows 一键安装
# 用法：解压后双击 install-windows.bat（它会调用本文件）。
# 不需要管理员权限；所有东西装在一个文件夹里（默认 %LOCALAPPDATA%\talkcut-app），删掉它就卸载干净。
param([switch]$SkipModels, [switch]$SkipClaude, [switch]$ForcePortableGit, [string]$AppDir = "")

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
if ($env:TALKCUT_SKIP_MODELS -eq "1") { $SkipModels = $true }
if ($env:TALKCUT_SKIP_CLAUDE -eq "1") { $SkipClaude = $true }

$UV_VERSION = "0.13.8"
$GIT_URL = "https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.1/PortableGit-2.56.1-64-bit.7z.exe"
$Src = Split-Path -Parent $PSScriptRoot

function Say($m)  { Write-Host ""; Write-Host "▶ $m" -ForegroundColor Cyan }
function Ok($m)   { Write-Host "  ✔ $m" -ForegroundColor Green }
function Fail($m) { Write-Host ""; Write-Host "✘ $m" -ForegroundColor Red; Write-Host "把这个窗口截图发给帮你装的人。"; exit 1 }
function Run($exe, [string[]]$argv, $what) {
    & $exe @argv
    if ($LASTEXITCODE -ne 0) { Fail "$what 失败（退出码 $LASTEXITCODE）" }
}
# 梯子：很多梯子只开了「系统代理」，命令行下载工具看不到。读出系统代理，让下载也走梯子
function Use-SystemProxy {
    if ($env:HTTPS_PROXY -or $env:ALL_PROXY) { return }
    $is = Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings' -ErrorAction SilentlyContinue
    if (-not $is -or $is.ProxyEnable -ne 1 -or -not $is.ProxyServer) { return }
    $p = [string]$is.ProxyServer
    if ($p -match '=') {
        $pick = ($p -split ';' | Where-Object { $_ -like 'https=*' } | Select-Object -First 1)
        if (-not $pick) { $pick = ($p -split ';' | Where-Object { $_ -like 'http=*' } | Select-Object -First 1) }
        if (-not $pick) { return }
        $p = $pick -replace '^[a-z]+=', ''
    }
    if ($p -notmatch '^[a-z]+://') { $p = "http://$p" }
    $env:HTTPS_PROXY = $p; $env:HTTP_PROXY = $p
    $env:NO_PROXY = "localhost,127.0.0.1,modelscope.cn,.modelscope.cn,.aliyuncs.com"
    Write-Host "  · 用系统代理（梯子）：$p"
}

function IsAscii($s) { return ($s -match '^[\x20-\x7E]+$') }

# 安装位置：用户名带中文时 Python/torch 容易出怪问题，改装到 C:\talkcut-app
if ($AppDir) { $App = $AppDir }
elseif ($env:TALKCUT_HOME) { $App = $env:TALKCUT_HOME }
else {
    $App = Join-Path $env:LOCALAPPDATA "talkcut-app"
    if (-not (IsAscii $App)) { $App = "C:\talkcut-app" }
}

Write-Host "=============================================="
Write-Host "   AI 剪辑台 安装程序（大约 10–30 分钟，看网速）"
Write-Host "   安装位置：$App"
Write-Host "=============================================="

Use-SystemProxy
if (-not [Environment]::Is64BitOperatingSystem) { Fail "需要 64 位 Windows" }
$drive = (Get-Item $env:LOCALAPPDATA).PSDrive
$freeGB = [math]::Floor((Get-PSDrive $drive.Name).Free / 1GB)
if ($freeGB -lt 8) { Fail "硬盘剩余空间只有 ${freeGB}GB，至少要 8GB（素材另算）" }

try {
Say "1/7 复制程序文件"
New-Item -ItemType Directory -Force -Path $App, "$App\bin" | Out-Null
if ((Resolve-Path $Src).Path -ne (Resolve-Path $App).Path) {
    foreach ($item in "pyproject.toml", "uv.lock", ".python-version", "README.md", "给AI的开工说明.md", "src", "skill", "templates", "install", "docs") {
        $p = Join-Path $Src $item
        if (Test-Path $p) {
            $dst = Join-Path $App $item
            if (Test-Path $dst) { Remove-Item -Recurse -Force $dst }
            Copy-Item -Recurse -Force $p $dst
        }
    }
}
Ok "程序在 $App"

$env:UV_INSTALL_DIR = "$App\bin"
$env:UV_NO_MODIFY_PATH = "1"
$env:UV_PYTHON_INSTALL_DIR = "$App\python"
$env:UV_CACHE_DIR = "$App\cache\uv"
$env:UV_PYTHON_PREFERENCE = "only-managed"
$env:UV_LINK_MODE = "copy"
$env:MODELSCOPE_CACHE = "$App\models"
$env:TALKCUT_HOME = $App
$env:PYTHONUTF8 = "1"
$tmp = Join-Path $App "cache"
New-Item -ItemType Directory -Force -Path $tmp | Out-Null

Say "2/7 安装 uv（Python 环境管理工具 $UV_VERSION）"
$uv = "$App\bin\uv.exe"
$haveUv = (Test-Path $uv) -and ((& $uv --version) -match [regex]::Escape($UV_VERSION))
if (-not $haveUv) {
    $s = Join-Path $tmp "uv-install.ps1"
    Invoke-WebRequest -UseBasicParsing "https://astral.sh/uv/$UV_VERSION/install.ps1" -OutFile $s
    Run "powershell.exe" @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $s) "下载 uv（需要能上 github.com）"
}
Ok (& $uv --version)

Say "3/7 安装 Python 3.11 和剪辑用的库（按锁定版本，约 1.5GB）"
Push-Location $App
& $uv sync --frozen --no-dev
$code = $LASTEXITCODE
Pop-Location
if ($code -ne 0) { Fail "安装 Python 库失败：多半是网络问题，重新运行一次安装试试" }
Ok "Python 库装好了"

Say "4/7 准备 ffmpeg（视频处理，固定用 8.0 版）"
$py = "$App\.venv\Scripts\python.exe"
Run $py @("-c", "from talkcut.media import ffmpeg_bin; print('  ', ffmpeg_bin()[0])") "下载 ffmpeg（需要能上 github.com）"
Ok "ffmpeg 准备好了"

# talkcut 命令
$cmd = @"
@echo off
set "MODELSCOPE_CACHE=$App\models"
set "TALKCUT_HOME=$App"
set PYTHONUTF8=1
"$App\.venv\Scripts\talkcut.exe" %*
"@
[IO.File]::WriteAllText("$App\bin\talkcut.cmd", $cmd, (New-Object Text.UTF8Encoding $false))
# Claude Code 在 Windows 上用 Git Bash 跑命令：再放一个不带后缀的 bash 版 talkcut（路径用正斜杠）
$AppFwd = $App -replace '\\', '/'
$sh = "#!/bin/bash`nexport MODELSCOPE_CACHE=`"$AppFwd/models`" TALKCUT_HOME=`"$AppFwd`" PYTHONUTF8=1 PYTHONIOENCODING=utf-8`nexec `"$AppFwd/.venv/Scripts/talkcut.exe`" `"`$@`"`n"
[IO.File]::WriteAllText("$App\bin\talkcut", $sh, (New-Object Text.UTF8Encoding $false))

# 把 bin 加进用户 PATH
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (-not $userPath) { $userPath = "" }
$localBin = Join-Path $env:USERPROFILE ".local\bin"
foreach ($d in "$App\bin", $localBin) {
    if (($userPath -split ";") -notcontains $d) { $userPath = ($userPath.TrimEnd(";") + ";" + $d).TrimStart(";") }
}
[Environment]::SetEnvironmentVariable("Path", $userPath, "User")
$env:Path = "$App\bin;$localBin;" + $env:Path

Say "5/7 下载中文转写模型（FunASR，约 2GB，只下一次）"
if ($SkipModels) { Write-Host "  （跳过）" }
else { Run "$App\bin\talkcut.cmd" @("models") "模型下载（检查网络后重新运行安装）" }

Say "6/7 安装 Claude Code（AI 剪辑师本体）"
# Claude Code 在 Windows 上需要 Git Bash
$bash = @("$env:ProgramFiles\Git\bin\bash.exe", "${env:ProgramFiles(x86)}\Git\bin\bash.exe",
          "$env:LOCALAPPDATA\Programs\Git\bin\bash.exe", "$App\git\bin\bash.exe") |
        Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if ($ForcePortableGit -and -not (Test-Path "$App\git\bin\bash.exe")) { $bash = $null }
if (-not $bash) {
    Write-Host "  没找到 Git Bash，下载便携版（约 60MB，不用安装）…"
    $g = Join-Path $tmp "PortableGit.7z.exe"
    Invoke-WebRequest -UseBasicParsing $GIT_URL -OutFile $g
    $p = Start-Process -FilePath $g -ArgumentList @("-o`"$App\git`"", "-y") -Wait -PassThru -WindowStyle Hidden
    if ($p.ExitCode -ne 0 -or -not (Test-Path "$App\git\bin\bash.exe")) { Fail "Git Bash 解压失败" }
    Remove-Item -Force $g
    $bash = "$App\git\bin\bash.exe"
}
[Environment]::SetEnvironmentVariable("CLAUDE_CODE_GIT_BASH_PATH", $bash, "User")
$env:CLAUDE_CODE_GIT_BASH_PATH = $bash
Ok "Git Bash：$bash"

$claude = Get-Command claude -ErrorAction SilentlyContinue
if (-not $claude -and (Test-Path "$localBin\claude.exe")) { $claude = "$localBin\claude.exe" }
if ($claude) { Ok "Claude Code 已经装过" }
elseif ($SkipClaude) { Write-Host "  （跳过）" }
else {
    $s = Join-Path $tmp "claude-install.ps1"
    Invoke-WebRequest -UseBasicParsing "https://claude.ai/install.ps1" -OutFile $s
    Run "powershell.exe" @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $s) "Claude Code 安装（检查梯子是否开着）"
    Ok "Claude Code 装好了"
}

Say "7/7 登记剪辑技能、放桌面入口"
$skillText = [IO.File]::ReadAllText("$App\skill\talkcut\SKILL.md", [Text.Encoding]::UTF8)
$skillText = $skillText.Replace("{{TALKCUT}}", "$AppFwd/bin/talkcut").Replace("{{APP}}", $AppFwd)
foreach ($d in "$env:USERPROFILE\.claude\skills", "$env:USERPROFILE\.codex\skills", "$env:USERPROFILE\.agents\skills") {
    if (-not ($d -like "*\.claude\*") -and -not (Test-Path (Split-Path $d))) { continue }
    $t = Join-Path $d "talkcut"
    if (Test-Path $t) { Remove-Item -Recurse -Force $t }
    New-Item -ItemType Directory -Force -Path $t | Out-Null
    Copy-Item -Recurse -Force "$App\skill\talkcut\*" $t
    [IO.File]::WriteAllText("$t\SKILL.md", $skillText, (New-Object Text.UTF8Encoding $false))
    Ok "技能已登记：$t"
}

$launch = @"
# 双击桌面「AI剪辑台」：选素材文件夹 → 在那里启动 AI 剪辑师
[Console]::OutputEncoding = [Text.Encoding]::UTF8
`$env:Path = "$App\bin;$localBin;" + `$env:Path
`$env:MODELSCOPE_CACHE = "$App\models"; `$env:TALKCUT_HOME = "$App"; `$env:PYTHONUTF8 = "1"
`$env:CLAUDE_CODE_GIT_BASH_PATH = "$bash"
`$is = Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings' -ErrorAction SilentlyContinue
if (-not `$env:HTTPS_PROXY -and `$is -and `$is.ProxyEnable -eq 1 -and `$is.ProxyServer -and `$is.ProxyServer -notmatch '=') {
    `$env:HTTPS_PROXY = "http://" + `$is.ProxyServer
    `$env:NO_PROXY = "localhost,127.0.0.1,modelscope.cn,.modelscope.cn,.aliyuncs.com"
}
Add-Type -AssemblyName System.Windows.Forms
`$dlg = New-Object System.Windows.Forms.FolderBrowserDialog
`$dlg.Description = "选一个放这期素材的文件夹"
if (`$dlg.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { exit }
Set-Location -LiteralPath `$dlg.SelectedPath
if (-not (Test-Path CLAUDE.md)) { Copy-Item "$App\templates\CLAUDE.md" CLAUDE.md }
Clear-Host
Write-Host "AI 剪辑台 · 素材文件夹：`$(`$dlg.SelectedPath)"
Write-Host "直接打字说要求就行，比如：帮我把这期粗剪到 18 分钟。按两次 Ctrl+C 关闭。"
Write-Host ""
claude "我在剪这个文件夹里的访谈。先看看情况，告诉我现在到哪一步了。"
"@
$bom = New-Object Text.UTF8Encoding $true
[IO.File]::WriteAllText("$App\bin\launch.ps1", $launch, $bom)
$desktop = [Environment]::GetFolderPath("Desktop")
if ($desktop -and (Test-Path $desktop)) {
    # WScript.Shell 在非中文系统上存不了中文文件名：先存成英文名，再复制成「AI剪辑台.lnk」
    try {
        $tmpLnk = "$App\bin\talkcut-launch.lnk"
        $ws = New-Object -ComObject WScript.Shell
        $lnk = $ws.CreateShortcut($tmpLnk)
        $lnk.TargetPath = "powershell.exe"
        $lnk.Arguments = "-NoProfile -ExecutionPolicy Bypass -NoExit -STA -File `"$App\bin\launch.ps1`""
        $lnk.WorkingDirectory = $env:USERPROFILE
        $lnk.Save()
        try {
            Copy-Item -Force -LiteralPath $tmpLnk -Destination (Join-Path $desktop "AI剪辑台.lnk")
            Ok "桌面上放了「AI剪辑台」，以后双击它就能开始"
        } catch {
            Copy-Item -Force -LiteralPath $tmpLnk -Destination (Join-Path $desktop "AI-talkcut.lnk")
            Ok "桌面上放了「AI-talkcut」，以后双击它就能开始"
        }
    } catch {
        Write-Host "  ⚠ 桌面图标没放成功（不影响使用）：以后双击 $App\bin\talkcut-launch.lnk 开始" -ForegroundColor Yellow
    }
}

Say "最后检查"
& "$App\bin\talkcut.cmd" doctor
if ($LASTEXITCODE -ne 0) {
    if ($SkipModels) { Write-Host "（跳过了模型，模型一项打 ✘ 是正常的）" } else { Fail "检查没通过" }
}
} catch {
    Fail "出错了：$($_.Exception.Message)  位置：$($_.InvocationInfo.PositionMessage)"
}

Write-Host ""
Write-Host "=============================================="
Write-Host "  ✅ 安装完成！" -ForegroundColor Green
Write-Host "  以后：双击桌面上的「AI剪辑台」，选素材文件夹，直接说要求。"
Write-Host "  第一次打开会让你登录 Claude 账号（浏览器里点同意就行）。"
Write-Host "=============================================="
exit 0
