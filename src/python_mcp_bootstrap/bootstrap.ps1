# Thin, Python-free bootstrap starter for Windows (PowerShell 5.1+ / 7+).
# Vendors byte-for-byte alongside python_mcp_bootstrap.py (via scripts/vendor.py).

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

# Configurable defaults (override via environment or edit at top of file).
function Get-BootstrapDefault([string]$EnvPrimary, [string]$EnvSecondary, [string]$Fallback) {
    $v = [Environment]::GetEnvironmentVariable($EnvPrimary)
    if (-not [string]::IsNullOrWhiteSpace($v)) { return $v }
    $v = [Environment]::GetEnvironmentVariable($EnvSecondary)
    if (-not [string]::IsNullOrWhiteSpace($v)) { return $v }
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
if (-not [string]::IsNullOrWhiteSpace($RootEnv)) {
    $ROOT = $RootEnv
} else {
    $ROOT = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }
}

function Write-JsonReport([hashtable]$Payload) {
    $json = $Payload | ConvertTo-Json -Depth 4
    [Console]::Out.WriteLine($json)
}

function Emit-ConsentReport([string]$Reason, [object]$FoundVersion, [bool]$IsOverride) {
    if ($IsOverride) {
        Write-JsonReport @{
            ok        = $false
            installed = $false
            app       = $APP_NAME
            reason    = $Reason
            found     = $FoundVersion
            required  = ">=$REQUIRED"
            pin       = $PIN
            override  = $true
        }
    } else {
        Write-JsonReport @{
            ok            = $false
            installed     = $false
            app           = $APP_NAME
            reason        = $Reason
            found         = $FoundVersion
            required      = ">=$REQUIRED"
            pin           = $PIN
            needs_consent = $true
            card          = $CARD
            next          = "powershell -NoProfile -ExecutionPolicy Bypass -File .\bootstrap.ps1 --install-python"
        }
    }
}

function Redact-Text([string]$Text) {
    if ([string]::IsNullOrEmpty($Text)) { return $Text }
    $qv = '(?:\\"(?:\\\\\\"|\\\\|\\[^"\\]|[^"\\])*\\"|"(?:\\.|[^"\\])*"|''(?:\\.|[^''\\])*'')'
    $sv = "(?:$qv|\[[^\]\r\n]*\]|\S+)"
    $stem = '(?:tokens?|api[_-]?keys?|passwords?|passwd|secrets?|private[_-]?keys?|access[_-]?keys?)'
    $r = $Text
    $r = [regex]::Replace($r, '([A-Za-z][A-Za-z0-9+.-]*://)\S*@', '${1}***@')
    $r = [regex]::Replace($r, "(?i)((?:\\?[""'])?(?<![A-Za-z0-9_-])(?:(?:proxy-)?authorization|(?:set-)?cookie)(?![A-Za-z0-9_-])(?:\\?[""'])?\s*[:=]\s*)$qv", '${1}***')
    $r = [regex]::Replace($r, '(?i)(?<![A-Za-z0-9_-])((?:proxy-)?authorization\s*:\s*(?:(?:basic|bearer|token|digest|negotiate|ntlm|oauth|apikey|aws4-hmac-sha256)[ \t]+)?)[^\r\n]+', '${1}***')
    $r = [regex]::Replace($r, '(?i)(?<![A-Za-z0-9_-])((?:set-)?cookie\s*:\s*)[^\r\n]+', '${1}***')
    $r = [regex]::Replace($r, "(?i)\b(bearer[ \t]+)(?:$qv|[A-Za-z0-9._~+/=-]{8,})", '${1}***')
    $r = [regex]::Replace($r, "(?i)((?:\\?[""'])?(?<![A-Za-z0-9_-])[A-Za-z0-9_-]*$stem[A-Za-z0-9_-]*(?:\\?[""'])?)(\s*[=:]\s*)$sv", '${1}${2}***')
    $r = [regex]::Replace($r, "(?i)((?<![A-Za-z0-9_-])--[A-Za-z0-9_-]*$stem[A-Za-z0-9_-]*)([ \t]+)$sv", '${1}${2}***')
    $r = [regex]::Replace($r, "(?i)((?<![A-Za-z0-9_-])(?:password|passwd|api[_-]?key|access[_-]?key|private[_-]?key)(?![A-Za-z0-9_-]))([ \t]+)(?![=:])(?:$qv|\S+)", '${1}${2}***')
    if ($r.Length -gt 2000) {
        $r = $r.Substring($r.Length - 2000)
    }
    return $r
}

function Emit-ErrorReport([string]$Reason, [string]$Detail, [string]$Tip = "") {
    $payload = @{
        ok        = $false
        installed = $false
        app       = $APP_NAME
        reason    = $Reason
        card      = $CARD
        detail    = (Redact-Text $Detail)
    }
    if (-not [string]::IsNullOrEmpty($Tip)) {
        $payload["tip"] = $Tip
    }
    Write-JsonReport $payload
}

function Test-ProjectRelPath([string]$Label, [string]$Value) {
    if ([string]::IsNullOrWhiteSpace($Value)) {
        Emit-ErrorReport "provision_failed" "$Label must not be empty"
        exit 5
    }
    if ($Value.StartsWith("/") -or $Value.StartsWith("\") -or $Value -match "^[A-Za-z]:") {
        Emit-ErrorReport "provision_failed" "$Label must stay inside the project: $Value"
        exit 5
    }
    foreach ($seg in ($Value -split "[/\\]")) {
        if ($seg -eq "..") {
            Emit-ErrorReport "provision_failed" "$Label must stay inside the project: $Value"
            exit 5
        }
    }
}

Test-ProjectRelPath "ENTRYPOINT" $ENTRYPOINT
Test-ProjectRelPath "VENV_DIR" $VENV_DIR
Test-ProjectRelPath "PYTHON_DIR" $PYTHON_DIR
Test-ProjectRelPath "UV_BIN_DIR" $UV_BIN_DIR

function Parse-FinalVersion([string]$Text) {
    if ([string]::IsNullOrWhiteSpace($Text)) { return $null }
    $raw = $Text.Trim()
    if ($raw.ToLowerInvariant().StartsWith("python")) {
        $raw = $raw.Substring(6).Trim()
    }
    if ($raw -match "^(\d+)(?:\.(\d+))?(?:\.(\d+))?(.*)$") {
        $suffix = $Matches[4]
        if (-not [string]::IsNullOrEmpty($suffix) -and -not ($suffix.StartsWith("+") -or $suffix.StartsWith(".post"))) {
            return $null
        }
        $major = [int]$Matches[1]
        $minor = if ($Matches[2]) { [int]$Matches[2] } else { 0 }
        $patch = if ($Matches[3]) { [int]$Matches[3] } else { 0 }
        return @($major, $minor, $patch)
    }
    return $null
}

function Format-Ver([int[]]$V) {
    return "$($V[0]).$($V[1]).$($V[2])"
}

function Test-VerGe([int[]]$A, [int[]]$B) {
    if ($A[0] -ne $B[0]) { return $A[0] -gt $B[0] }
    if ($A[1] -ne $B[1]) { return $A[1] -gt $B[1] }
    return $A[2] -ge $B[2]
}

$RequiredTuple = Parse-FinalVersion $REQUIRED
if ($null -eq $RequiredTuple) { $RequiredTuple = @(3, 12, 0) }

function Test-WindowsStoreStub([string]$ExePath) {
    if ([string]::IsNullOrWhiteSpace($ExePath)) { return $true }
    $norm = $ExePath.Replace("/", "\").ToLowerInvariant()
    if ($norm -like "*\microsoft\windowsapps\python*.exe") {
        return $true
    }
    return $false
}

function Invoke-NativeCapture([string]$ExePath, [string[]]$CommandArgs, [bool]$IncludeStderr = $false) {
    $prevEap = $ErrorActionPreference
    $hasNativePref = Test-Path Variable:PSNativeCommandUseErrorActionPreference
    if ($hasNativePref) {
        $prevNative = $PSNativeCommandUseErrorActionPreference
    }
    try {
        $ErrorActionPreference = "Continue"
        if ($hasNativePref) {
            $PSNativeCommandUseErrorActionPreference = $false
        }
        $global:LASTEXITCODE = 1
        if ($IncludeStderr) {
            $raw = & $ExePath @CommandArgs 2>&1
        } else {
            $raw = & $ExePath @CommandArgs 2>$null
        }
        $exitCode = $LASTEXITCODE
        $lines = @($raw | Where-Object { $null -ne $_ } | ForEach-Object {
            if ($_ -is [System.Management.Automation.ErrorRecord]) {
                $_.ToString()
            } else {
                [string]$_
            }
        })
        $text = $lines -join "`n"
        return @{ ExitCode = $exitCode; Output = $text }
    } finally {
        $ErrorActionPreference = $prevEap
        if ($hasNativePref) {
            $PSNativeCommandUseErrorActionPreference = $prevNative
        }
    }
}

function Probe-PythonVersion([string]$ExePath) {
    if ([string]::IsNullOrWhiteSpace($ExePath) -or -not (Test-Path -LiteralPath $ExePath -PathType Leaf)) {
        return $null
    }
    if (Test-WindowsStoreStub $ExePath) {
        return $null
    }
    try {
        $res = Invoke-NativeCapture $ExePath @("-c", "import sys; print(sys.version.split()[0])") $false
        if ($res.ExitCode -ne 0) { return $null }
        return Parse-FinalVersion ($res.Output.Trim())
    } catch {
        return $null
    }
}

function Probe-UvVersion([string]$UvExe) {
    if ([string]::IsNullOrWhiteSpace($UvExe) -or -not (Test-Path -LiteralPath $UvExe -PathType Leaf)) {
        return $null
    }
    try {
        $res = Invoke-NativeCapture $UvExe @("--version") $false
        if ($res.ExitCode -eq 0 -and $res.Output -match "(\d+\.\d+\.\d+)") {
            return Parse-FinalVersion $Matches[1]
        }
    } catch {
        return $null
    }
    return $null
}

# Scan forwarded arguments without altering $args.
$RawArgs = @($args)
$InstallPython = $false
$PythonOverride = $null
$ExpectPythonVal = $false
$StopFlags = $false

foreach ($arg in $RawArgs) {
    $s = [string]$arg
    if ($ExpectPythonVal) {
        if ([string]::IsNullOrEmpty($s) -or $s.StartsWith("-")) {
            Write-JsonReport @{
                ok        = $false
                installed = $false
                app       = $APP_NAME
                reason    = "python_flag_missing"
            }
            exit 2
        }
        $PythonOverride = $s
        $ExpectPythonVal = $false
        continue
    }
    if ($StopFlags) {
        continue
    }
    if ($s -eq "--") {
        $StopFlags = $true
    } elseif ($s -eq "--install-python") {
        $InstallPython = $true
    } elseif ($s -eq "--python") {
        $ExpectPythonVal = $true
    } elseif ($s.StartsWith("--python=")) {
        $val = $s.Substring(9)
        if ([string]::IsNullOrEmpty($val) -or $val.StartsWith("-")) {
            Write-JsonReport @{
                ok        = $false
                installed = $false
                app       = $APP_NAME
                reason    = "python_flag_missing"
            }
            exit 2
        }
        $PythonOverride = $val
    }
}
if ($ExpectPythonVal) {
    Write-JsonReport @{
        ok        = $false
        installed = $false
        app       = $APP_NAME
        reason    = "python_flag_missing"
    }
    exit 2
}

$EntrypointPath = Join-Path $ROOT $ENTRYPOINT

function Invoke-PythonHandoff([string]$PyExe) {
    $prevStarter = $env:MCP_BOOTSTRAP_STARTER
    $prevEap = $ErrorActionPreference
    $hasNativePref = Test-Path Variable:PSNativeCommandUseErrorActionPreference
    if ($hasNativePref) {
        $prevNative = $PSNativeCommandUseErrorActionPreference
    }
    Push-Location $ROOT
    try {
        $env:MCP_BOOTSTRAP_STARTER = "ps1"
        $ErrorActionPreference = "Continue"
        if ($hasNativePref) {
            $PSNativeCommandUseErrorActionPreference = $false
        }
        $global:LASTEXITCODE = 1
        & $PyExe $EntrypointPath @RawArgs
        exit $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
        if ($hasNativePref) {
            $PSNativeCommandUseErrorActionPreference = $prevNative
        }
        $env:MCP_BOOTSTRAP_STARTER = $prevStarter
        Pop-Location
    }
}

# Handle explicit --python override before general detection.
if ($null -ne $PythonOverride) {
    $ovVer = Probe-PythonVersion $PythonOverride
    if ($null -ne $ovVer) {
        if (Test-VerGe $ovVer $RequiredTuple) {
            Invoke-PythonHandoff $PythonOverride
        }
        Emit-ConsentReport "python_too_old" (Format-Ver $ovVer) $true
        exit 3
    }
    Emit-ConsentReport "python_too_old" $null $true
    exit 3
}

# 1. Existing project .venv Python (>= REQUIRED).
$FoundPythonVer = $null
$VenvPython = Join-Path (Join-Path (Join-Path $ROOT $VENV_DIR) "Scripts") "python.exe"
$venvVer = Probe-PythonVersion $VenvPython
if ($null -ne $venvVer) {
    if (Test-VerGe $venvVer $RequiredTuple) {
        Invoke-PythonHandoff $VenvPython
    }
    $FoundPythonVer = Format-Ver $venvVer
}

# 2. Existing uv in .uv-bin\, PATH, ~/.local/bin, ~/.cargo/bin, %LOCALAPPDATA%\uv, WinGet Links (>= UV_MIN_FOR_PIN).
$UvMinTuple = Parse-FinalVersion $UV_MIN_FOR_PIN
if ($null -eq $UvMinTuple) { $UvMinTuple = @(0, 13, 0) }

$GoodUv = $null
$SeenUv = @{}
$LocalUv = Join-Path (Join-Path $ROOT $UV_BIN_DIR) "uv.exe"
$SeenUv[$LocalUv] = $true
if (Test-Path -LiteralPath $LocalUv -PathType Leaf) {
    $uver = Probe-UvVersion $LocalUv
    if ($null -ne $uver -and (Test-VerGe $uver $UvMinTuple)) {
        $GoodUv = $LocalUv
    }
}

if ($null -eq $GoodUv) {
    $UvCandidates = New-Object System.Collections.Generic.List[string]
    $cmdUv = Get-Command "uv" -ErrorAction SilentlyContinue
    if ($null -ne $cmdUv -and -not [string]::IsNullOrWhiteSpace($cmdUv.Source)) {
        $UvCandidates.Add($cmdUv.Source)
    }
    $UserProfile = [Environment]::GetFolderPath("UserProfile")
    if (-not [string]::IsNullOrWhiteSpace($UserProfile)) {
        $UvCandidates.Add((Join-Path $UserProfile ".local\bin\uv.exe"))
        $UvCandidates.Add((Join-Path $UserProfile ".cargo\bin\uv.exe"))
    }
    $LocalAppData = [Environment]::GetEnvironmentVariable("LOCALAPPDATA")
    if (-not [string]::IsNullOrWhiteSpace($LocalAppData)) {
        $UvCandidates.Add((Join-Path $LocalAppData "uv\uv.exe"))
        $UvCandidates.Add((Join-Path $LocalAppData "Microsoft\WinGet\Links\uv.exe"))
    }

    foreach ($cand in $UvCandidates) {
        if ([string]::IsNullOrWhiteSpace($cand) -or $SeenUv.ContainsKey($cand)) {
            continue
        }
        $SeenUv[$cand] = $true
        if (-not (Test-Path -LiteralPath $cand -PathType Leaf)) {
            continue
        }
        $uver = Probe-UvVersion $cand
        if ($null -ne $uver -and (Test-VerGe $uver $UvMinTuple)) {
            $GoodUv = $cand
            break
        }
    }
}

if ($null -ne $GoodUv) {
    $prevInstallDir = $env:UV_PYTHON_INSTALL_DIR
    $prevDownloads = $env:UV_PYTHON_DOWNLOADS
    $prevPref = $env:UV_PYTHON_PREFERENCE
    try {
        $env:UV_PYTHON_INSTALL_DIR = (Join-Path $ROOT $PYTHON_DIR)
        $env:UV_PYTHON_DOWNLOADS = "never"
        $env:UV_PYTHON_PREFERENCE = "only-managed"
        $findRes = Invoke-NativeCapture $GoodUv @("python", "find", "--no-project", "--managed-python", "--no-python-downloads", ">=$REQUIRED") $false
        $managedPy = if ($findRes.ExitCode -eq 0) { $findRes.Output.Trim() } else { "" }
    } catch {
        $managedPy = ""
    } finally {
        $env:UV_PYTHON_INSTALL_DIR = $prevInstallDir
        $env:UV_PYTHON_DOWNLOADS = $prevDownloads
        $env:UV_PYTHON_PREFERENCE = $prevPref
    }
    if (-not [string]::IsNullOrWhiteSpace($managedPy)) {
        $mVer = Probe-PythonVersion $managedPy
        if ($null -ne $mVer -and (Test-VerGe $mVer $RequiredTuple)) {
            Invoke-PythonHandoff $managedPy
        }
    }
}

# 3. Existing usable Python >= REQUIRED (py -3, python3, python on PATH).
$SeenPys = @{}

$pyLauncher = Get-Command "py" -ErrorAction SilentlyContinue
if ($null -ne $pyLauncher -and -not [string]::IsNullOrWhiteSpace($pyLauncher.Source)) {
    try {
        $pyRes = Invoke-NativeCapture $pyLauncher.Source @("-3", "-c", "import sys; print(sys.version.split()[0]); print(sys.executable)") $false
        $py3Out = $pyRes.Output.Trim()
        if ($pyRes.ExitCode -eq 0 -and -not [string]::IsNullOrWhiteSpace($py3Out)) {
            $py3Lines = $py3Out -split "\r?\n"
            if ($py3Lines.Count -ge 2) {
                $py3VerRaw = $py3Lines[0].Trim()
                $py3Path = $py3Lines[1].Trim()
                if (-not [string]::IsNullOrWhiteSpace($py3Path)) {
                    $SeenPys[$py3Path] = $true
                    if (-not (Test-WindowsStoreStub $py3Path) -and (Test-Path -LiteralPath $py3Path -PathType Leaf)) {
                        $pVer = Parse-FinalVersion $py3VerRaw
                        if ($null -ne $pVer) {
                            if (Test-VerGe $pVer $RequiredTuple) {
                                Invoke-PythonHandoff $py3Path
                            }
                            if ($null -eq $FoundPythonVer) {
                                $FoundPythonVer = Format-Ver $pVer
                            }
                        }
                    }
                }
            }
        }
    } catch {
        # Ignore failing py launcher probe.
    }
}

$SeenPathDirs = @{}
foreach ($rawDir in ($env:PATH -split ";")) {
    if ([string]::IsNullOrWhiteSpace($rawDir)) { continue }
    $dir = $rawDir.Trim()
    if ($dir -notmatch '^[A-Za-z]:[\\/]$' -and $dir -ne "/" -and $dir -ne "\") {
        $dir = $dir.TrimEnd("\", "/")
    }
    if ([string]::IsNullOrEmpty($dir) -or $SeenPathDirs.ContainsKey($dir)) { continue }
    $SeenPathDirs[$dir] = $true
    if (-not (Test-Path -LiteralPath $dir -PathType Container)) { continue }
    foreach ($exeName in @("python3.exe", "python.exe")) {
        $cand = Join-Path $dir $exeName
        if ($SeenPys.ContainsKey($cand)) { continue }
        $SeenPys[$cand] = $true
        $pVer = Probe-PythonVersion $cand
        if ($null -ne $pVer) {
            if (Test-VerGe $pVer $RequiredTuple) {
                Invoke-PythonHandoff $cand
            }
            if ($null -eq $FoundPythonVer) {
                $FoundPythonVer = Format-Ver $pVer
            }
        }
    }
}

# No usable Python found.
if (-not $InstallPython) {
    if ($null -ne $FoundPythonVer) {
        Emit-ConsentReport "python_too_old" $FoundPythonVer $false
    } else {
        Emit-ConsentReport "python_missing" $null $false
    }
    exit 3
}

function Get-WindowsPlatformKey {
    try {
        $osArch = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString().ToLowerInvariant()
        if ($osArch -eq "x64") { return "windows-x86_64" }
        if ($osArch -eq "arm64") { return "windows-arm64" }
    } catch {
        # Fall back to environment variables on older PowerShell/.NET hosts.
    }
    $arch = $env:PROCESSOR_ARCHITEW6432
    if ([string]::IsNullOrWhiteSpace($arch)) { $arch = $env:PROCESSOR_ARCHITECTURE }
    $norm = ([string]$arch).Trim().ToLowerInvariant()
    if ($norm -in @("amd64", "x86_64", "x64")) { return "windows-x86_64" }
    if ($norm -eq "arm64") { return "windows-arm64" }
    return $null
}

if ($null -eq $GoodUv) {
    $noDl = ([string]([Environment]::GetEnvironmentVariable("MCP_BOOTSTRAP_NO_UV_DOWNLOAD"))).Trim().ToLowerInvariant()
    if ($noDl -in @("1", "true", "yes")) {
        Emit-ErrorReport "needs_uv" "uv is not installed and automatic download is disabled" $UV_INSTALL_TIP
        exit 4
    }

    $platKey = Get-WindowsPlatformKey
    if ($null -eq $platKey -or -not $UV_SHA256.ContainsKey($platKey)) {
        Emit-ErrorReport "provision_failed" "unsupported Windows architecture for pinned uv download"
        exit 5
    }

    $entry = $UV_SHA256[$platKey]
    $archiveName = $entry[0]
    $expectedSha = $entry[1]
    $archiveUrl = "$UV_DOWNLOAD_BASE/$UV_VERSION/$archiveName"

    $tmpDir = Join-Path ([System.IO.Path]::GetTempPath()) ("pmb-uv-" + [System.Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $tmpDir -Force | Out-Null
    $tmpZip = Join-Path $tmpDir $archiveName

    try {
        try {
            [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        } catch {
            # Ignore if SecurityProtocol is managed by OS defaults.
        }
        try {
            [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 12288
        } catch {
            # Tls13 enum value may not exist on older .NET Framework builds.
        }

        Invoke-WebRequest -UseBasicParsing -Uri $archiveUrl -OutFile $tmpZip

        $actualSha = (Get-FileHash -Algorithm SHA256 -Path $tmpZip).Hash.ToLowerInvariant()
        if ($actualSha -ne $expectedSha) {
            Emit-ErrorReport "provision_failed" "SHA-256 mismatch for ${archiveName}: expected $expectedSha, got $actualSha"
            exit 5
        }

        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $zip = [System.IO.Compression.ZipFile]::OpenRead($tmpZip)
        try {
            $uvEntry = $null
            foreach ($item in $zip.Entries) {
                $normName = $item.FullName.Replace("\", "/")
                if ($normName.StartsWith("/") -or $normName -match "^[A-Za-z]:") {
                    Emit-ErrorReport "provision_failed" "unsafe path in uv archive: $($item.FullName)"
                    exit 5
                }
                foreach ($seg in ($normName -split "/")) {
                    if ($seg -eq "..") {
                        Emit-ErrorReport "provision_failed" "unsafe path in uv archive: $($item.FullName)"
                        exit 5
                    }
                }
                if (-not $item.FullName.EndsWith("/") -and -not $item.FullName.EndsWith("\")) {
                    $leaf = [System.IO.Path]::GetFileName($normName)
                    if ($leaf -eq "uv.exe") {
                        if ($null -ne $uvEntry) {
                            Emit-ErrorReport "provision_failed" "expected single uv.exe in downloaded archive"
                            exit 5
                        }
                        $uvEntry = $item
                    }
                }
            }
            if ($null -eq $uvEntry) {
                Emit-ErrorReport "provision_failed" "uv.exe missing from downloaded archive"
                exit 5
            }

            $uvBinPath = Join-Path $ROOT $UV_BIN_DIR
            New-Item -ItemType Directory -Path $uvBinPath -Force | Out-Null
            $destUv = Join-Path $uvBinPath "uv.exe"
            $tmpUv = Join-Path $uvBinPath (".uv." + $PID + ".tmp")

            $inStream = $uvEntry.Open()
            try {
                $outStream = [System.IO.File]::Create($tmpUv)
                try {
                    $inStream.CopyTo($outStream)
                } finally {
                    $outStream.Dispose()
                }
            } finally {
                $inStream.Dispose()
            }
            Move-Item -LiteralPath $tmpUv -Destination $destUv -Force
            $GoodUv = $destUv
        } finally {
            $zip.Dispose()
        }
    } catch {
        Emit-ErrorReport "provision_failed" "failed to provision uv: $($_.Exception.Message)"
        exit 5
    } finally {
        if (Test-Path -LiteralPath $tmpDir) {
            Remove-Item -LiteralPath $tmpDir -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

$env:UV_PYTHON_INSTALL_DIR = (Join-Path $ROOT $PYTHON_DIR)
$env:UV_PYTHON_DOWNLOADS = "automatic"
$env:UV_PYTHON_PREFERENCE = "only-managed"
$env:UV_NO_PROGRESS = "1"

try {
    $res = Invoke-NativeCapture $GoodUv @("python", "install", $PIN) $true
    if ($res.ExitCode -ne 0) {
        Emit-ErrorReport "provision_failed" "uv python install $PIN failed: $($res.Output.Trim())"
        exit 5
    }
} catch {
    Emit-ErrorReport "provision_failed" "uv python install $PIN failed: $($_.Exception.Message)"
    exit 5
}

$prevEap = $ErrorActionPreference
$hasNativePref = Test-Path Variable:PSNativeCommandUseErrorActionPreference
if ($hasNativePref) {
    $prevNative = $PSNativeCommandUseErrorActionPreference
}
Push-Location $ROOT
$prevStarter = $env:MCP_BOOTSTRAP_STARTER
try {
    $ErrorActionPreference = "Continue"
    if ($hasNativePref) { $PSNativeCommandUseErrorActionPreference = $false }
    $env:MCP_BOOTSTRAP_STARTER = "ps1"
    $global:LASTEXITCODE = 1
    & $GoodUv run --no-project --python $PIN $EntrypointPath @RawArgs
    exit $LASTEXITCODE
} finally {
    $ErrorActionPreference = $prevEap
    if ($hasNativePref) { $PSNativeCommandUseErrorActionPreference = $prevNative }
    $env:MCP_BOOTSTRAP_STARTER = $prevStarter
    Pop-Location
}
