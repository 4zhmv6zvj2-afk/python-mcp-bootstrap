# Thin, Python-free starter for Windows (PowerShell 5.1+ / 7+).
# Vendors byte-for-byte alongside python_mcp_bootstrap.py (via scripts/vendor.py).

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

function Get-BootstrapDefault([string]$EnvPrimary, [string]$EnvSecondary, [string]$Fallback) {
    foreach ($name in @($EnvPrimary, $EnvSecondary)) {
        $v = [Environment]::GetEnvironmentVariable($name)
        if (-not [string]::IsNullOrWhiteSpace($v)) { return $v }
    }
    return $Fallback
}

$APP_NAME = Get-BootstrapDefault "MCP_BOOTSTRAP_APP" "APP_NAME" "mcp-app"
$ENTRYPOINT = Get-BootstrapDefault "MCP_BOOTSTRAP_ENTRYPOINT" "ENTRYPOINT" "first_run.py"
$PIN = Get-BootstrapDefault "MCP_BOOTSTRAP_PIN" "PIN" "3.15"
$REQUIRED = Get-BootstrapDefault "MCP_BOOTSTRAP_REQUIRED" "REQUIRED" "3.12"
$VENV_DIR = Get-BootstrapDefault "MCP_BOOTSTRAP_VENV_DIR" "VENV_DIR" ".venv"
$PYTHON_DIR = Get-BootstrapDefault "MCP_BOOTSTRAP_PYTHON_DIR" "PYTHON_DIR" ".uv-python"
$UV_BIN_DIR = Get-BootstrapDefault "MCP_BOOTSTRAP_UV_BIN_DIR" "UV_BIN_DIR" ".uv-bin"

# Pinned uv release manifest (kept in sync with core.py and bootstrap.sh).
$UV_VERSION = "0.13.7"
$UV_MIN_FOR_PIN = "0.13.0"
$UV_DOWNLOAD_BASE = "https://github.com/astral-sh/uv/releases/download"
$UV_SHA256 = @{
    "windows-x86_64" = @("uv-x86_64-pc-windows-msvc.zip", "0cdc5b38fe5a8168ed6a25814f5ba43c21d313dd3187314fccb37b7cec46e021")
    "windows-arm64"  = @("uv-aarch64-pc-windows-msvc.zip", "505d9e65e7692bac3ddf98c66754aa26c5050c409c184af30a881a0a72cc85e3")
}

$UV_INSTALL_TIP = "uv is not installed. Install it from the official instructions, then re-run with --install-python: https://docs.astral.sh/uv/getting-started/installation/"
$CARD = "Set up needs a project-local Python $PIN on this computer (one-time download). Your system Python is not changed; a mismatched .venv is moved aside. Continue?"

$RootEnv = [Environment]::GetEnvironmentVariable("MCP_BOOTSTRAP_ROOT")
$ROOT = if (-not [string]::IsNullOrWhiteSpace($RootEnv)) { $RootEnv } elseif ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }

function Write-JsonReport([hashtable]$Payload) { [Console]::Out.WriteLine(($Payload | ConvertTo-Json -Depth 4)) }

function Emit-ConsentReport([string]$Reason, [object]$FoundVersion, [bool]$IsOverride) {
    if ($IsOverride) {
        Write-JsonReport @{ ok = $false; installed = $false; app = $APP_NAME; reason = $Reason; found = $FoundVersion; required = ">=$REQUIRED"; pin = $PIN; override = $true }
    } else {
        Write-JsonReport @{
            ok = $false; installed = $false; app = $APP_NAME; reason = $Reason; found = $FoundVersion; required = ">=$REQUIRED"; pin = $PIN; needs_consent = $true; card = $CARD
            next = "powershell -NoProfile -ExecutionPolicy Bypass -File .\bootstrap.ps1 --install-python"
        }
    }
}

function Redact-Text([string]$Text) {
    if ([string]::IsNullOrEmpty($Text)) { return $Text }
    $qv = '(?:\\"(?:\\\\\\"|\\\\|\\[^"\\]|[^"\\])*\\"|"(?:\\.|[^"\\])*"|''(?:\\.|[^''\\])*'')'
    $r = [regex]::Replace($Text, '([A-Za-z][A-Za-z0-9+.-]*://)\S*@', '${1}***@')
    $r = [regex]::Replace($r, "(?i)((?:\\?[""'])?(?<![A-Za-z0-9_-])(?:(?:proxy-)?authorization|(?:set-)?cookie)(?![A-Za-z0-9_-])(?:\\?[""'])?\s*[:=]\s*)$qv", '${1}***')
    $r = [regex]::Replace($r, '(?i)(?<![A-Za-z0-9_-])((?:proxy-)?authorization\s*:\s*(?:(?:basic|bearer|token|digest|negotiate|ntlm|oauth|apikey|aws4-hmac-sha256)[ \t]+)?)[^\r\n]+', '${1}***')
    $r = [regex]::Replace($r, '(?i)(?<![A-Za-z0-9_-])((?:set-)?cookie\s*:\s*)[^\r\n]+', '${1}***')
    $r = [regex]::Replace($r, "(?i)\b(bearer[ \t]+)(?:$qv|[A-Za-z0-9._~+/=-]{8,})", '${1}***')
    if ($r.Length -gt 2000) { $r = $r.Substring($r.Length - 2000) }
    return $r
}

function Emit-ErrorReport([string]$Reason, [string]$Detail, [string]$Tip = "") {
    $p = @{ ok = $false; installed = $false; app = $APP_NAME; reason = $Reason; card = $CARD; detail = (Redact-Text $Detail) }
    if (-not [string]::IsNullOrEmpty($Tip)) { $p["tip"] = $Tip }
    Write-JsonReport $p
}

function Emit-FlagMissing { Write-JsonReport @{ ok = $false; installed = $false; app = $APP_NAME; reason = "python_flag_missing" }; exit 2 }

function Test-ProjectRelPath([string]$Label, [string]$Value) {
    if ([string]::IsNullOrWhiteSpace($Value)) { Emit-ErrorReport "provision_failed" "$Label must not be empty"; exit 5 }
    if ($Value.StartsWith("/") -or $Value.StartsWith("\") -or $Value -match "^[A-Za-z]:") { Emit-ErrorReport "provision_failed" "$Label must stay inside the project: $Value"; exit 5 }
    foreach ($seg in ($Value -split "[/\\]")) { if ($seg -eq "..") { Emit-ErrorReport "provision_failed" "$Label must stay inside the project: $Value"; exit 5 } }
}

Test-ProjectRelPath "ENTRYPOINT" $ENTRYPOINT; Test-ProjectRelPath "VENV_DIR" $VENV_DIR
Test-ProjectRelPath "PYTHON_DIR" $PYTHON_DIR; Test-ProjectRelPath "UV_BIN_DIR" $UV_BIN_DIR

function Parse-FinalVersion([string]$Text) {
    if ([string]::IsNullOrWhiteSpace($Text)) { return $null }
    $raw = $Text.Trim(); if ($raw.ToLowerInvariant().StartsWith("python")) { $raw = $raw.Substring(6).Trim() }
    if ($raw -match "^(\d+)(?:\.(\d+))?(?:\.(\d+))?(.*)$") {
        $s = $Matches[4]
        if (-not [string]::IsNullOrEmpty($s) -and -not ($s.StartsWith("+") -or $s.StartsWith(".post"))) { return $null }
        return @([int]$Matches[1], $(if ($Matches[2]) { [int]$Matches[2] } else { 0 }), $(if ($Matches[3]) { [int]$Matches[3] } else { 0 }))
    }
    return $null
}

function Format-Ver([int[]]$V) { "$($V[0]).$($V[1]).$($V[2])" }
function Test-VerGe([int[]]$A, [int[]]$B) {
    if ($A[0] -ne $B[0]) { return $A[0] -gt $B[0] }
    if ($A[1] -ne $B[1]) { return $A[1] -gt $B[1] }
    return $A[2] -ge $B[2]
}

$RequiredTuple = Parse-FinalVersion $REQUIRED; if ($null -eq $RequiredTuple) { $RequiredTuple = @(3, 12, 0) }
$UvMinTuple = Parse-FinalVersion $UV_MIN_FOR_PIN; if ($null -eq $UvMinTuple) { $UvMinTuple = @(0, 13, 0) }

function Invoke-NativeCapture([string]$ExePath, [string[]]$CommandArgs, [bool]$IncludeStderr = $false) {
    $prevEap = $ErrorActionPreference
    $hasNativePref = Test-Path Variable:PSNativeCommandUseErrorActionPreference
    if ($hasNativePref) { $prevNative = $PSNativeCommandUseErrorActionPreference }
    try {
        $ErrorActionPreference = "Continue"
        if ($hasNativePref) { $PSNativeCommandUseErrorActionPreference = $false }
        $global:LASTEXITCODE = 1
        $raw = if ($IncludeStderr) { & $ExePath @CommandArgs 2>&1 } else { & $ExePath @CommandArgs 2>$null }
        $exitCode = $LASTEXITCODE
        $lines = @($raw | Where-Object { $null -ne $_ } | ForEach-Object { if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.ToString() } else { [string]$_ } })
        return @{ ExitCode = $exitCode; Output = ($lines -join "`n") }
    } finally {
        $ErrorActionPreference = $prevEap
        if ($hasNativePref) { $PSNativeCommandUseErrorActionPreference = $prevNative }
    }
}

function Probe-PythonVersion([string]$ExePath) {
    if ([string]::IsNullOrWhiteSpace($ExePath) -or -not (Test-Path -LiteralPath $ExePath -PathType Leaf)) { return $null }
    try { $res = Invoke-NativeCapture $ExePath @("-c", "import sys; print(sys.version.split()[0])") $false; if ($res.ExitCode -eq 0) { return Parse-FinalVersion ($res.Output.Trim()) } } catch {}
    return $null
}

function Probe-UvVersion([string]$UvExe) {
    if ([string]::IsNullOrWhiteSpace($UvExe) -or -not (Test-Path -LiteralPath $UvExe -PathType Leaf)) { return $null }
    try { $res = Invoke-NativeCapture $UvExe @("--version") $false; if ($res.ExitCode -eq 0 -and $res.Output -match "(\d+\.\d+\.\d+)") { return Parse-FinalVersion $Matches[1] } } catch {}
    return $null
}

# Scan forwarded arguments without altering $args.
$RawArgs = @($args); $InstallPython = $false; $PythonOverride = $null; $ExpectPythonVal = $false; $StopFlags = $false
foreach ($arg in $RawArgs) {
    $s = [string]$arg
    if ($ExpectPythonVal) {
        if ([string]::IsNullOrEmpty($s) -or $s.StartsWith("-")) { Emit-FlagMissing }
        $PythonOverride = $s; $ExpectPythonVal = $false; continue
    }
    if ($StopFlags) { continue }
    if ($s -eq "--") { $StopFlags = $true }
    elseif ($s -eq "--install-python") { $InstallPython = $true }
    elseif ($s -eq "--python") { $ExpectPythonVal = $true }
    elseif ($s.StartsWith("--python=")) {
        $val = $s.Substring(9); if ([string]::IsNullOrEmpty($val) -or $val.StartsWith("-")) { Emit-FlagMissing }; $PythonOverride = $val
    }
}
if ($ExpectPythonVal) { Emit-FlagMissing }

$EntrypointPath = Join-Path $ROOT $ENTRYPOINT

function Invoke-PythonHandoff([string]$PyExe, [string]$ResolvedUv = "") {
    $prevStarter = $env:MCP_BOOTSTRAP_STARTER; $prevUv = $env:MCP_BOOTSTRAP_UV; $prevEap = $ErrorActionPreference
    $hasNativePref = Test-Path Variable:PSNativeCommandUseErrorActionPreference
    if ($hasNativePref) { $prevNative = $PSNativeCommandUseErrorActionPreference }
    Push-Location $ROOT
    $handoffExit = 1
    try {
        $env:MCP_BOOTSTRAP_STARTER = "ps1"
        if (-not [string]::IsNullOrWhiteSpace($ResolvedUv)) { $env:MCP_BOOTSTRAP_UV = $ResolvedUv }
        $ErrorActionPreference = "Continue"
        if ($hasNativePref) { $PSNativeCommandUseErrorActionPreference = $false }
        $global:LASTEXITCODE = 1
        & $PyExe $EntrypointPath @RawArgs
        $handoffExit = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap; if ($hasNativePref) { $PSNativeCommandUseErrorActionPreference = $prevNative }
        $env:MCP_BOOTSTRAP_STARTER = $prevStarter; $env:MCP_BOOTSTRAP_UV = $prevUv; Pop-Location
    }
    exit $handoffExit
}

if ($null -ne $PythonOverride) {
    $ovVer = Probe-PythonVersion $PythonOverride
    if ($null -ne $ovVer) {
        if (Test-VerGe $ovVer $RequiredTuple) { Invoke-PythonHandoff $PythonOverride }
        Emit-ConsentReport "python_too_old" (Format-Ver $ovVer) $true; exit 3
    }
    Emit-ConsentReport "python_too_old" $null $true; exit 3
}

# 1. Warm .venv fast path (>= REQUIRED).
$FoundPythonVer = $null; $VenvWarm = $false
$VenvPython = Join-Path (Join-Path (Join-Path $ROOT $VENV_DIR) "Scripts") "python.exe"
$venvVer = Probe-PythonVersion $VenvPython
if ($null -ne $venvVer) {
    if (Test-VerGe $venvVer $RequiredTuple) {
        if (-not $InstallPython) { Invoke-PythonHandoff $VenvPython }
        $VenvWarm = $true
    } else { $FoundPythonVer = Format-Ver $venvVer }
}

# 2. Cold path without consent: emit consent card with zero downloads.
if (-not $VenvWarm -and -not $InstallPython) {
    if ($null -ne $FoundPythonVer) { Emit-ConsentReport "python_too_old" $FoundPythonVer $false }
    else { Emit-ConsentReport "python_missing" $null $false }
    exit 3
}

# 3. Consent given (or warm .venv repair): find uv >= UV_MIN_FOR_PIN or provision pinned uv.
$GoodUv = $null; $SeenUv = @{}
$UvCandidates = New-Object System.Collections.Generic.List[string]
$UvCandidates.Add((Join-Path (Join-Path $ROOT $UV_BIN_DIR) "uv.exe"))
foreach ($cmdUv in @(Get-Command "uv" -All -CommandType Application -ErrorAction SilentlyContinue)) {
    if ($null -ne $cmdUv -and -not [string]::IsNullOrWhiteSpace($cmdUv.Source)) {
        if ($cmdUv.Source.Replace("/", "\").ToLowerInvariant() -like "*\microsoft\windowsapps\*") { continue }
        $UvCandidates.Add($cmdUv.Source)
    }
}
$UserProfile = [Environment]::GetFolderPath("UserProfile")
if (-not [string]::IsNullOrWhiteSpace($UserProfile)) {
    $UvCandidates.Add((Join-Path $UserProfile ".local\bin\uv.exe")); $UvCandidates.Add((Join-Path $UserProfile ".cargo\bin\uv.exe"))
}
$LocalAppData = [Environment]::GetEnvironmentVariable("LOCALAPPDATA")
if (-not [string]::IsNullOrWhiteSpace($LocalAppData)) {
    $UvCandidates.Add((Join-Path $LocalAppData "uv\uv.exe")); $UvCandidates.Add((Join-Path $LocalAppData "Microsoft\WinGet\Links\uv.exe"))
}
foreach ($cand in $UvCandidates) {
    if ([string]::IsNullOrWhiteSpace($cand) -or $SeenUv.ContainsKey($cand)) { continue }
    $SeenUv[$cand] = $true
    if ($cand.Replace("/", "\").ToLowerInvariant() -like "*\microsoft\windowsapps\*") { continue }
    $uver = Probe-UvVersion $cand
    if ($null -ne $uver -and (Test-VerGe $uver $UvMinTuple)) { $GoodUv = $cand; break }
}

function Get-WindowsPlatformKey {
    try {
        $a = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString().ToLowerInvariant()
        if ($a -eq "x64") { return "windows-x86_64" }; if ($a -eq "arm64") { return "windows-arm64" }
    } catch {}
    $arch = if (-not [string]::IsNullOrWhiteSpace($env:PROCESSOR_ARCHITEW6432)) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
    $n = ([string]$arch).Trim().ToLowerInvariant()
    if ($n -in @("amd64", "x86_64", "x64")) { return "windows-x86_64" }; if ($n -eq "arm64") { return "windows-arm64" }
    return $null
}

if ($null -eq $GoodUv) {
    $noDl = ([string]([Environment]::GetEnvironmentVariable("MCP_BOOTSTRAP_NO_UV_DOWNLOAD"))).Trim().ToLowerInvariant()
    $platKey = Get-WindowsPlatformKey
    $canDl = ($noDl -notin @("1", "true", "yes")) -and ($null -ne $platKey) -and $UV_SHA256.ContainsKey($platKey)
    if (-not $canDl) {
        if ($VenvWarm) { Invoke-PythonHandoff $VenvPython $(if ($null -ne $GoodUv) { $GoodUv } else { "" }) }
        if ($noDl -in @("1", "true", "yes")) { Emit-ErrorReport "needs_uv" "uv is not installed and automatic download is disabled" $UV_INSTALL_TIP; exit 4 }
        Emit-ErrorReport "needs_uv" "unsupported Windows architecture for pinned uv download" $UV_INSTALL_TIP; exit 4
    }

    $entry = $UV_SHA256[$platKey]; $archiveName = $entry[0]; $expectedSha = $entry[1]
    $tmpDir = Join-Path ([System.IO.Path]::GetTempPath()) ("pmb-uv-" + [System.Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $tmpDir -Force | Out-Null
    $tmpZip = Join-Path $tmpDir $archiveName; $downloaded = $false
    try {
        try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 } catch {}
        try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 12288 } catch {}
        try { Invoke-WebRequest -UseBasicParsing -Uri "$UV_DOWNLOAD_BASE/$UV_VERSION/$archiveName" -OutFile $tmpZip; $downloaded = $true }
        catch { if (-not $VenvWarm) { Emit-ErrorReport "provision_failed" "failed to provision uv: $($_.Exception.Message)"; exit 5 } }
        if ($downloaded) {
            $actualSha = (Get-FileHash -Algorithm SHA256 -Path $tmpZip).Hash.ToLowerInvariant()
            if ($actualSha -ne $expectedSha) { Emit-ErrorReport "provision_failed" "SHA-256 mismatch for ${archiveName}: expected $expectedSha, got $actualSha"; exit 5 }
            Add-Type -AssemblyName System.IO.Compression.FileSystem
            $zip = [System.IO.Compression.ZipFile]::OpenRead($tmpZip)
            try {
                $uvEntry = $null
                foreach ($item in $zip.Entries) {
                    $normName = $item.FullName.Replace("\", "/")
                    if ($normName.StartsWith("/") -or $normName -match "^[A-Za-z]:") { Emit-ErrorReport "provision_failed" "unsafe path in uv archive: $($item.FullName)"; exit 5 }
                    foreach ($seg in ($normName -split "/")) { if ($seg -eq "..") { Emit-ErrorReport "provision_failed" "unsafe path in uv archive: $($item.FullName)"; exit 5 } }
                    if (-not $item.FullName.EndsWith("/") -and -not $item.FullName.EndsWith("\") -and [System.IO.Path]::GetFileName($normName) -eq "uv.exe") {
                        if ($null -ne $uvEntry) { Emit-ErrorReport "provision_failed" "expected single uv.exe in downloaded archive"; exit 5 }
                        $uvEntry = $item
                    }
                }
                if ($null -eq $uvEntry) { Emit-ErrorReport "provision_failed" "uv.exe missing from downloaded archive"; exit 5 }
                $uvBinPath = Join-Path $ROOT $UV_BIN_DIR; New-Item -ItemType Directory -Path $uvBinPath -Force | Out-Null
                $destUv = Join-Path $uvBinPath "uv.exe"; $tmpUv = Join-Path $uvBinPath (".uv." + $PID + ".tmp.exe")
                $inStream = $uvEntry.Open()
                try {
                    $outStream = [System.IO.File]::Create($tmpUv)
                    try { $inStream.CopyTo($outStream) } finally { $outStream.Dispose() }
                } finally { $inStream.Dispose() }
                $uver = Probe-UvVersion $tmpUv
                if ($null -eq $uver) {
                    Remove-Item -LiteralPath $tmpUv -Force -ErrorAction SilentlyContinue
                    if (-not $VenvWarm) { Emit-ErrorReport "provision_failed" "extracted uv.exe failed version probe"; exit 5 }
                } else { Move-Item -LiteralPath $tmpUv -Destination $destUv -Force; $GoodUv = $destUv }
            } finally { $zip.Dispose() }
        }
    } catch { Emit-ErrorReport "provision_failed" "failed to provision uv: $($_.Exception.Message)"; exit 5 }
    finally { if (Test-Path -LiteralPath $tmpDir) { Remove-Item -LiteralPath $tmpDir -Recurse -Force -ErrorAction SilentlyContinue } }
}

if ($VenvWarm) { Invoke-PythonHandoff $VenvPython $(if ($null -ne $GoodUv) { $GoodUv } else { "" }) }

$env:UV_PYTHON_INSTALL_DIR = (Join-Path $ROOT $PYTHON_DIR); $env:UV_PYTHON_DOWNLOADS = "automatic"
$env:UV_PYTHON_PREFERENCE = "only-managed"; $env:UV_NO_PROGRESS = "1"
try {
    $res = Invoke-NativeCapture $GoodUv @("python", "install", $PIN) $true
    if ($res.ExitCode -ne 0) { Emit-ErrorReport "provision_failed" "uv python install $PIN failed: $($res.Output.Trim())"; exit 5 }
} catch { Emit-ErrorReport "provision_failed" "uv python install $PIN failed: $($_.Exception.Message)"; exit 5 }

$prevEap = $ErrorActionPreference; $hasNativePref = Test-Path Variable:PSNativeCommandUseErrorActionPreference
if ($hasNativePref) { $prevNative = $PSNativeCommandUseErrorActionPreference }
Push-Location $ROOT; $prevStarter = $env:MCP_BOOTSTRAP_STARTER; $prevUv = $env:MCP_BOOTSTRAP_UV; $handoffExit = 1
try {
    $ErrorActionPreference = "Continue"; if ($hasNativePref) { $PSNativeCommandUseErrorActionPreference = $false }
    $env:MCP_BOOTSTRAP_STARTER = "ps1"; $env:MCP_BOOTSTRAP_UV = $GoodUv; $global:LASTEXITCODE = 1
    & $GoodUv run --no-project --python $PIN $EntrypointPath @RawArgs
    $handoffExit = $LASTEXITCODE
} finally {
    $ErrorActionPreference = $prevEap; if ($hasNativePref) { $PSNativeCommandUseErrorActionPreference = $prevNative }
    $env:MCP_BOOTSTRAP_STARTER = $prevStarter; $env:MCP_BOOTSTRAP_UV = $prevUv; Pop-Location
}
exit $handoffExit
