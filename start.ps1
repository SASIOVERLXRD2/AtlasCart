$ErrorActionPreference = "Stop"

try {
  [Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
  [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
} catch {
  # Non-interactive hosts may not allow changing console encoding.
}
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)

# 从资源管理器双击或任意工作目录执行，都定位到脚本所在仓库。
$Root = $PSScriptRoot
Set-Location -LiteralPath $Root

$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

function Write-ErrLine([string]$Message) {
  [Console]::Error.WriteLine($Message)
}

function Quote-WinArg([string]$Arg) {
  if ($Arg.Length -eq 0) { return '""' }
  if ($Arg -notmatch '[\s"]') { return $Arg }
  $escaped = [regex]::Replace($Arg, '(\\*)"', '$1$1\"')
  $escaped = [regex]::Replace($escaped, '(\\+)$', '$1$1')
  return '"' + $escaped + '"'
}

function Test-PythonCandidate([string]$Exe, [string[]]$PrefixArgs) {
  $prevEap = $ErrorActionPreference
  $ErrorActionPreference = "Continue"
  try {
    $null = & $Exe @PrefixArgs --version 2>$null
    return ($LASTEXITCODE -eq 0)
  } catch {
    return $false
  } finally {
    $ErrorActionPreference = $prevEap
  }
}

$pythonExe = $null
$pythonPrefix = @()

if (-not [string]::IsNullOrWhiteSpace($env:PYTHON)) {
  $pythonExe = $env:PYTHON
} else {
  $venvWin = Join-Path $Root ".venv\Scripts\python.exe"
  $venvPosix = Join-Path $Root ".venv\bin\python"
  if (Test-Path -LiteralPath $venvWin) {
    $pythonExe = $venvWin
  } elseif (Test-Path -LiteralPath $venvPosix) {
    $pythonExe = $venvPosix
  } else {
    $candidates = @(
      @{ Exe = "python"; Prefix = @() },
      @{ Exe = "py"; Prefix = @("-3") },
      @{ Exe = "python3"; Prefix = @() }
    )
    foreach ($candidate in $candidates) {
      $cmd = Get-Command $candidate.Exe -ErrorAction SilentlyContinue
      if ($null -ne $cmd -and (Test-PythonCandidate $cmd.Source $candidate.Prefix)) {
        $pythonExe = $cmd.Source
        $pythonPrefix = $candidate.Prefix
        break
      }
    }
  }
}

if ([string]::IsNullOrWhiteSpace($pythonExe)) {
  Write-ErrLine "需要 Python 3.10 或更新版本。"
  exit 1
}

function Invoke-PythonScript([string]$Code, [string[]]$ExtraArgs = @(), [switch]$MergeStderr) {
  $prevEap = $ErrorActionPreference
  $ErrorActionPreference = "Continue"
  try {
    $allArgs = @($pythonPrefix) + @("-c", $Code) + @($ExtraArgs)
    if ($MergeStderr) {
      return (& $pythonExe @allArgs 2>&1)
    }
    return (& $pythonExe @allArgs)
  } finally {
    $ErrorActionPreference = $prevEap
  }
}

$depCheckCode = @'
import importlib
import sys

if sys.version_info < (3, 10):
    raise SystemExit("需要 Python 3.10 或更新版本。")
for name in ("fastapi", "uvicorn", "pydantic", "captcha", "langfuse"):
    try:
        importlib.import_module(name)
    except ImportError:
        raise SystemExit("缺少依赖，请用当前 Python 执行：python -m pip install -r requirements.txt")
'@

$depOutput = Invoke-PythonScript $depCheckCode -MergeStderr
if ($LASTEXITCODE -ne 0) {
  foreach ($line in $depOutput) { Write-ErrLine "$line" }
  exit 1
}

$LogsDir = Join-Path $Root ".logs"
New-Item -ItemType Directory -Force -Path $LogsDir | Out-Null
$BackendLog = Join-Path $LogsDir "backend.log"
$FrontendLog = Join-Path $LogsDir "frontend.log"

$expectedBackendBuild = ((Invoke-PythonScript "from backend.app import BUILD_ID; print(BUILD_ID)") -join "").Trim()
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($expectedBackendBuild)) {
  Write-ErrLine "无法读取后端版本标识。"
  exit 1
}

function Test-PortOpen([int]$Port) {
  $code = @'
import socket, sys
with socket.socket() as sock:
    sock.settimeout(0.3)
    raise SystemExit(0 if sock.connect_ex(("127.0.0.1", int(sys.argv[1]))) == 0 else 1)
'@
  $null = Invoke-PythonScript $code @("$Port")
  return ($LASTEXITCODE -eq 0)
}

function Get-ServiceState([string]$ExpectedBuild) {
  $code = @'
import json
from pathlib import Path
import sys
import urllib.request

expected_build = sys.argv[1]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

def fetch(url):
    try:
        with opener.open(url, timeout=1.0) as resp:
            if resp.status == 200:
                return resp.read()
    except OSError:
        return None
    return None

backend_ready = False
backend_build_current = False
frontend_ready = False
frontend_assets_current = False

backend_raw = fetch("http://127.0.0.1:8188/api/v1/health")
if backend_raw is not None:
    backend_text = backend_raw.decode("utf-8", errors="replace")
    if '"service":"commerce-api"' in backend_text:
        backend_ready = True
        if f'"build":"{expected_build}"' in backend_text:
            backend_build_current = True

frontend_raw = fetch("http://127.0.0.1:5166/")
if frontend_raw is not None:
    if "AtlasCart" in frontend_raw.decode("utf-8", errors="replace"):
        frontend_ready = True

if frontend_ready:
    assets_raw = fetch("http://127.0.0.1:5166/app.js")
    if assets_raw is not None and assets_raw == Path("frontend/app.js").read_bytes():
        frontend_assets_current = True

print(json.dumps({
    "backend_ready": backend_ready,
    "backend_build_current": backend_build_current,
    "frontend_ready": frontend_ready,
    "frontend_assets_current": frontend_assets_current,
}))
'@
  $raw = (Invoke-PythonScript $code @($ExpectedBuild)) -join "`n"
  return ($raw | ConvertFrom-Json)
}

function Get-ListeningPids([int]$Port) {
  $pids = @()
  try {
    $conns = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction Stop
    foreach ($conn in $conns) {
      if ($conn.OwningProcess -gt 0) { $pids += [int]$conn.OwningProcess }
    }
  } catch {
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
      $lines = netstat -ano -p TCP 2>$null
      foreach ($line in $lines) {
        if ($line -match "^\s*TCP\s+\S+:$Port\s+\S+\s+LISTENING\s+(\d+)\s*$") {
          $pids += [int]$Matches[1]
        }
      }
    } finally {
      $ErrorActionPreference = $prevEap
    }
  }
  return ($pids | Sort-Object -Unique)
}

function Stop-PidTree([int]$ProcessId) {
  $prevEap = $ErrorActionPreference
  $ErrorActionPreference = "Continue"
  try {
    $null = & taskkill /PID $ProcessId /T /F 2>$null
  } catch {
    Stop-Process -Id $ProcessId -Force -ErrorAction SilentlyContinue
  } finally {
    $ErrorActionPreference = $prevEap
  }
}

function Stop-ProcessTree([System.Diagnostics.Process]$Proc) {
  if ($null -eq $Proc) { return }
  try {
    if ($Proc.HasExited) { return }
  } catch {
    return
  }
  Stop-PidTree $Proc.Id
  try {
    [void]$Proc.WaitForExit(3000)
  } catch {
    # Ignore wait errors after forced stop.
  }
}

function Start-LoggedPython([string[]]$PyArgs) {
  $allArgs = @($pythonPrefix) + @($PyArgs)
  $argLine = ($allArgs | ForEach-Object { Quote-WinArg $_ }) -join " "
  $psi = [System.Diagnostics.ProcessStartInfo]::new()
  $psi.FileName = $pythonExe
  $psi.Arguments = $argLine
  $psi.WorkingDirectory = $Root
  $psi.UseShellExecute = $false
  $psi.CreateNoWindow = $true
  $proc = [System.Diagnostics.Process]::new()
  $proc.StartInfo = $psi
  [void]$proc.Start()
  return $proc
}

$backendProc = $null
$frontendProc = $null

try {
  $state = Get-ServiceState $expectedBackendBuild
  $backendReady = [bool]$state.backend_ready
  $backendBuildCurrent = [bool]$state.backend_build_current
  $frontendReady = [bool]$state.frontend_ready
  $frontendAssetsCurrent = [bool]$state.frontend_assets_current

  # 重启旧实例时同时停止项目服务，等待旧启动器完成清理，避免它杀掉新服务。
  if (($backendReady -and -not $backendBuildCurrent) -or ($frontendReady -and -not $frontendAssetsCurrent)) {
    $normRoot = $Root.TrimEnd('\', '/')
    foreach ($port in @(8188, 5166)) {
      foreach ($existingPid in (Get-ListeningPids $port)) {
        try {
          $info = Get-CimInstance Win32_Process -Filter "ProcessId = $existingPid" -ErrorAction Stop
        } catch {
          continue
        }
        if ($null -eq $info) { continue }
        $cmdLine = [string]$info.CommandLine
        $exePath = [string]$info.ExecutablePath
        $isAtlasService = ($cmdLine -like "*uvicorn*backend.app:app*" -or $cmdLine -like "*frontend*serve.py*")
        $belongsToRepo = ($cmdLine -like "*$normRoot*" -or $exePath -like "$normRoot*")
        if ($isAtlasService -and $belongsToRepo) {
          Stop-PidTree $existingPid
        }
      }
    }
    for ($waitAttempt = 0; $waitAttempt -lt 50; $waitAttempt++) {
      if (-not (Test-PortOpen 8188) -and -not (Test-PortOpen 5166)) { break }
      Start-Sleep -Milliseconds 100
    }
    $backendReady = $false
    $frontendReady = $false
  }

  if (-not $backendReady -and (Test-PortOpen 8188)) {
    Write-ErrLine "端口 8188 已被其他服务占用，未检测到 AtlasCart 后端。"
    exit 1
  }
  if (-not $frontendReady -and (Test-PortOpen 5166)) {
    Write-ErrLine "端口 5166 已被其他服务占用，未检测到 AtlasCart 前端。"
    exit 1
  }

  if (-not $backendReady) {
    $backendRunner = "import os, sys; sys.path.insert(0, os.getcwd()); _log = open(sys.argv[1], 'wb'); os.dup2(_log.fileno(), 1); os.dup2(_log.fileno(), 2); sys.stdout = open(1, 'w', encoding='utf-8', buffering=1, closefd=False); sys.stderr = open(2, 'w', encoding='utf-8', buffering=1, closefd=False); import uvicorn; uvicorn.run('backend.app:app', host='127.0.0.1', port=8188)"
    $backendProc = Start-LoggedPython @("-c", $backendRunner, $BackendLog, $Root, "uvicorn backend.app:app")
  }

  if (-not $frontendReady) {
    $frontendRunner = "import os, runpy, sys; _log = open(sys.argv[1], 'wb'); os.dup2(_log.fileno(), 1); os.dup2(_log.fileno(), 2); sys.stdout = open(1, 'w', encoding='utf-8', buffering=1, closefd=False); sys.stderr = open(2, 'w', encoding='utf-8', buffering=1, closefd=False); runpy.run_path(sys.argv[2], run_name='__main__')"
    $servePath = Join-Path $Root "frontend\serve.py"
    $frontendProc = Start-LoggedPython @("-u", "-c", $frontendRunner, $FrontendLog, $servePath)
  }

  # 绕过本机代理，检测实际 HTTP 服务而非仅检测进程存在。
  $ready = $false
  $readyCheckCode = @'
import urllib.request
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
for url in ("http://127.0.0.1:8188/api/v1/health", "http://127.0.0.1:5166/"):
    try:
        with opener.open(url, timeout=1.0) as resp:
            if resp.status != 200:
                raise SystemExit(1)
    except OSError:
        raise SystemExit(1)
raise SystemExit(0)
'@
  for ($attempt = 0; $attempt -lt 100; $attempt++) {
    if ($null -ne $backendProc -and $backendProc.HasExited) { break }
    if ($null -ne $frontendProc -and $frontendProc.HasExited) { break }
    $null = Invoke-PythonScript $readyCheckCode
    if ($LASTEXITCODE -eq 0) {
      $ready = $true
      break
    }
    Start-Sleep -Milliseconds 200
  }

  if (-not $ready) {
    Write-ErrLine "启动失败，服务日志如下："
    foreach ($logFile in @($BackendLog, $FrontendLog)) {
      if (Test-Path -LiteralPath $logFile) {
        Write-ErrLine "==> $logFile <=="
        foreach ($line in (Get-Content -LiteralPath $logFile -Tail 20 -Encoding UTF8 -ErrorAction SilentlyContinue)) {
          Write-ErrLine "$line"
        }
      }
    }
    exit 1
  }

  # 双击脚本时直接打开默认浏览器；自动化测试可设置 ATLAS_SKIP_BROWSER=1。
  if ($env:ATLAS_SKIP_BROWSER -ne "1") {
    $ts = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    $browserUrl = "http://localhost:5166/?v=$ts"
    try {
      Start-Process $browserUrl | Out-Null
    } catch {
      Write-ErrLine "浏览器打开失败，请手动访问 http://localhost:5166"
    }
  }

  if ($backendReady -or $frontendReady) {
    Write-Output "已检测到 AtlasCart 服务，复用现有进程"
  } else {
    Write-Output "前后端已启动"
  }
  Write-Output "前端：http://localhost:5166"
  Write-Output "后端：http://localhost:8188/docs"
  Write-Output "日志：$LogsDir"
  Write-Output "按 Ctrl+C 同时停止前后端。请保持此终端窗口打开。"

  if ($null -eq $backendProc -and $null -eq $frontendProc) {
    exit 0
  }

  while (($null -eq $backendProc -or -not $backendProc.HasExited) -and
         ($null -eq $frontendProc -or -not $frontendProc.HasExited)) {
    Start-Sleep -Milliseconds 500
  }
  Write-ErrLine "服务意外退出，正在停止另一服务。请查看 .logs/ 中的日志。"
  exit 1
} finally {
  Stop-ProcessTree $backendProc
  Stop-ProcessTree $frontendProc
}
