<#
.SYNOPSIS
    One-shot Windows installer for gitcorpus: tools, code, Python env, PostgreSQL,
    Redis, secrets, migrations, auto-start, and first launch.

.DESCRIPTION
    Run it from the folder you want gitcorpus installed into:

        powershell -ExecutionPolicy Bypass -File .\setup-windows.ps1

    It is safe to re-run: every step checks what already exists and only does the
    missing work. Install keeps a copy of this script at %LOCALAPPDATA%\gitcorpus\gitcorpus.ps1
    for daily use:

        powershell -ExecutionPolicy Bypass -File $env:LOCALAPPDATA\gitcorpus\gitcorpus.ps1 -Action start
        powershell -ExecutionPolicy Bypass -File $env:LOCALAPPDATA\gitcorpus\gitcorpus.ps1 -Action stop
        powershell -ExecutionPolicy Bypass -File $env:LOCALAPPDATA\gitcorpus\gitcorpus.ps1 -Action status

    What it does (install):
      1. Installs Git and Python 3.12 with winget when they are missing.
      2. Clones https://github.com/Thabettt/gitcorpus (or fast-forwards an existing clone).
      3. Creates .venv and installs requirements.txt + requirements-dev.txt.
      4. PostgreSQL 17 on localhost:5433 (role gitcorpus, DBs gitcorpus + gitcorpus_test)
         - Docker mode: a postgres:17 container
         - Native mode: a project-local cluster in %LOCALAPPDATA%\gitcorpus\pgdata,
           using an existing PostgreSQL 17+ install or the official EDB binaries zip
           (no admin rights, no Windows service).
      5. Redis 7 on localhost:6379: Docker container, or redis-server inside WSL,
         or Memurai (Redis-compatible Windows service) via winget. If none is possible,
         the app falls back to its built-in fakeredis and the script tells you.
      6. Generates a random database password and stores DATABASE_URL,
         TEST_DATABASE_URL, REDIS_URL and GITHUB_TOKEN as User environment variables
         (never in the repo).
      7. Asks for a GitHub token (or reuses your `gh` CLI login) and checks it.
      8. Registers per-user logon tasks gitcorpus-postgres / gitcorpus-redis so the
         services come back after a reboot (same names the repo's ./start expects).
      9. Applies the Alembic migrations and starts the console at http://127.0.0.1:8000/.

.PARAMETER Action
    install (default), start, stop, status.

.PARAMETER InstallDir
    Where the repo lives. Default: the folder holding this script if it is the repo,
    otherwise .\gitcorpus under the current directory.

.PARAMETER Services
    auto (default: Docker if it is running, else native), docker, native.

.PARAMETER ReplaceToken
    Ask for a new GitHub token even if GITHUB_TOKEN is already set.

.PARAMETER ResetDatabase
    DESTROYS the local gitcorpus database and recreates it (use when the stored
    password no longer matches the database).

.PARAMETER NoStart
    Install everything but do not launch the console at the end.
#>
[CmdletBinding()]
param(
    [ValidateSet('install', 'start', 'stop', 'status')]
    [string]$Action = 'install',
    [string]$InstallDir,
    [ValidateSet('auto', 'docker', 'native')]
    [string]$Services = 'auto',
    [string]$Branch = 'main',
    [switch]$ReplaceToken,
    [switch]$ResetDatabase,
    [switch]$NoStart
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'   # Invoke-WebRequest is ~10x slower with the progress bar
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
trap { Write-Host ""; Write-Host "FAILED: $($_.Exception.Message)" -ForegroundColor Red; exit 1 }

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
$RepoUrl      = 'https://github.com/Thabettt/gitcorpus.git'
$PgPort       = 5433
$RedisPort    = 6379
$AppPort      = if ($env:GITCORPUS_PORT) { [int]$env:GITCORPUS_PORT } else { 8000 }
$DbUser       = 'gitcorpus'
$StateDir     = Join-Path $env:LOCALAPPDATA 'gitcorpus'
$PgData       = Join-Path $StateDir 'pgdata'
$PgLog        = Join-Path $StateDir 'pg.log'
$PgLocalBin   = Join-Path $StateDir 'pgsql\bin'
$ModeFile     = Join-Path $StateDir 'services.json'
$PidFile      = Join-Path $StateDir 'serve.pid'
$ServeLog     = Join-Path $StateDir 'serve.log'
$ServeErr     = Join-Path $StateDir 'serve.err.log'
$PgTask       = 'gitcorpus-postgres'
$RedisTask    = 'gitcorpus-redis'
# Newest first; the first one EDB still serves is used.
$PgZipVersions = @('17.12-1', '17.11-1', '17.10-1', '17.9-1', '17.8-1', '17.7-1', '17.6-1', '17.5-1')

# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------
$script:StepNo = 0
function Step([string]$msg) { $script:StepNo++; Write-Host ""; Write-Host "[$script:StepNo] $msg" -ForegroundColor Cyan }
function Ok([string]$msg)   { Write-Host "    OK   $msg" -ForegroundColor Green }
function Info([string]$msg) { Write-Host "    ..   $msg" }
function Warn([string]$msg) { Write-Host "    WARN $msg" -ForegroundColor Yellow; $script:Warnings += $msg }
function Fail([string]$msg) { Write-Host ""; Write-Host "FAILED: $msg" -ForegroundColor Red; exit 1 }
$script:Warnings = @()

function Invoke-Native {
    # Run a native exe, throw on non-zero exit. (Never pass args containing double quotes:
    # Windows PowerShell 5.1 does not escape them for native programs.) Output goes straight to the console.
    param([string]$Exe, [string[]]$Arguments, [string]$What)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$What failed (exit code $LASTEXITCODE)" }
}

function Invoke-Silent([scriptblock]$Block) {
    # Run native commands with all output discarded. Windows PowerShell 5.1 turns redirected
    # native stderr into errors, which would abort under 'Stop', so relax it locally.
    $ErrorActionPreference = 'Continue'
    & $Block 2>&1 | Out-Null
}

function Get-NativeOutput([scriptblock]$Block) {
    # Like Invoke-Silent, but returns stdout (stderr discarded).
    $ErrorActionPreference = 'Continue'
    & $Block 2>$null
}

function Update-PathFromRegistry {
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user    = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = (@($machine, $user) | Where-Object { $_ }) -join ';'
}

function Test-Port([int]$Port) {
    $client = New-Object Net.Sockets.TcpClient
    try {
        $iar = $client.BeginConnect('127.0.0.1', $Port, $null, $null)
        if (-not $iar.AsyncWaitHandle.WaitOne(1500)) { return $false }
        $client.EndConnect($iar); return $true
    } catch { return $false } finally { $client.Close() }
}

function Wait-Until([scriptblock]$Condition, [int]$Seconds, [string]$What) {
    for ($i = 0; $i -lt $Seconds; $i++) {
        if (& $Condition) { return }
        Start-Sleep -Seconds 1
    }
    throw "$What did not happen within $Seconds s"
}

function New-RandomSecret([int]$Length = 32) {
    # Alphanumeric only, so it is safe inside a URL without escaping.
    $chars = [char[]]'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789'
    $bytes = New-Object byte[] $Length
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    -join ($bytes | ForEach-Object { $chars[$_ % $chars.Length] })
}

function Get-UserEnv([string]$Name) { [Environment]::GetEnvironmentVariable($Name, 'User') }
function Set-UserEnv([string]$Name, [string]$Value) {
    [Environment]::SetEnvironmentVariable($Name, $Value, 'User')
    Set-Item -Path "Env:$Name" -Value $Value
}

function Test-Winget {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Fail ("winget is not available. Install 'App Installer' from the Microsoft Store " +
              "(https://apps.microsoft.com/detail/9NBLGGH4NNS1), then re-run this script.")
    }
}

function Install-WithWinget([string]$Id, [string]$Label, [string[]]$Extra = @()) {
    Test-Winget
    Info "installing $Label with winget (accept the Windows prompt if one appears) ..."
    $wingetArgs = @('install', '--id', $Id, '-e', '--silent', '--accept-package-agreements',
                    '--accept-source-agreements', '--disable-interactivity') + $Extra
    & winget @wingetArgs | Out-Host
    # -1978335189 = already installed / no newer version
    if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne -1978335189) {
        throw "winget could not install $Label (exit code $LASTEXITCODE)"
    }
    Update-PathFromRegistry
}

# ---------------------------------------------------------------------------
# Locate the install directory
# ---------------------------------------------------------------------------
function Test-IsRepo([string]$Dir) {
    $Dir -and (Test-Path (Join-Path $Dir 'alembic.ini')) -and (Test-Path (Join-Path $Dir 'src\serve'))
}

$recordedDir = $null
if (Test-Path $ModeFile) { try { $recordedDir = (Get-Content $ModeFile -Raw | ConvertFrom-Json).installDir } catch { } }
if (-not $InstallDir) {
    if ($PSScriptRoot -and (Test-IsRepo $PSScriptRoot)) { $InstallDir = $PSScriptRoot }
    elseif (Test-IsRepo (Get-Location).Path)            { $InstallDir = (Get-Location).Path }
    elseif ($recordedDir -and (Test-IsRepo $recordedDir)) { $InstallDir = $recordedDir }
    else                                                 { $InstallDir = Join-Path (Get-Location).Path 'gitcorpus' }
}
$InstallDir = [IO.Path]::GetFullPath($InstallDir)
$VenvPy = Join-Path $InstallDir '.venv\Scripts\python.exe'

function Read-Mode {
    if (Test-Path $ModeFile) { return Get-Content $ModeFile -Raw | ConvertFrom-Json }
    return $null
}

# ---------------------------------------------------------------------------
# Service checks via the venv's Python (works for Docker and native alike)
# ---------------------------------------------------------------------------
function Test-Database([string]$Url) {
    if (-not (Test-Path $VenvPy)) { return $false }
    $code = @'
import sys
from sqlalchemy import create_engine, text
try:
    e = create_engine(sys.argv[1], connect_args={'connect_timeout': 3})
    with e.connect() as c:
        c.execute(text('select 1'))
except Exception:
    sys.exit(1)
'@
    Invoke-Silent { & $VenvPy -c $code $Url }
    return ($LASTEXITCODE -eq 0)
}

function Test-Redis {
    if (-not (Test-Path $VenvPy)) { return (Test-Port $RedisPort) }
    Invoke-Silent { & $VenvPy -c "import redis,sys; sys.exit(0 if redis.Redis(host='127.0.0.1',port=$RedisPort,socket_timeout=2).ping() else 1)" }
    return ($LASTEXITCODE -eq 0)
}

function Test-DockerReady {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { return $false }
    Invoke-Silent { & docker info }
    return ($LASTEXITCODE -eq 0)
}

# ---------------------------------------------------------------------------
# App process control (compatible with the repo's ./start and ./shutdown)
# ---------------------------------------------------------------------------
function Get-AppPid {
    if (Test-Path $PidFile) {
        $p = "$(Get-Content $PidFile -Raw)".Trim()
        if ($p -and (Get-Process -Id $p -ErrorAction SilentlyContinue)) { return [int]$p }
    }
    $listen = Get-NetTCPConnection -LocalPort $AppPort -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($listen) {
        $cmd = (Get-CimInstance Win32_Process -Filter "ProcessId = $($listen.OwningProcess)").CommandLine
        if ($cmd -match 'python' -and $cmd -match '-m serve') { return [int]$listen.OwningProcess }
    }
    return $null
}

function Start-Services {
    $mode = Read-Mode
    if (-not $mode) { Fail "gitcorpus is not installed yet - run this script without -Action first." }
    if (-not (Test-Port $PgPort)) {
        Info "starting PostgreSQL ..."
        Start-ScheduledTask -TaskName $PgTask -ErrorAction SilentlyContinue
        if (-not (Get-ScheduledTask -TaskName $PgTask -ErrorAction SilentlyContinue)) { & (Join-Path $StateDir 'start-postgres.ps1') }
        Wait-Until { Test-Port $PgPort } 60 'PostgreSQL start'
    }
    if ($mode.redis -ne 'none' -and -not (Test-Port $RedisPort)) {
        Info "starting Redis ..."
        Start-ScheduledTask -TaskName $RedisTask -ErrorAction SilentlyContinue
        if (-not (Get-ScheduledTask -TaskName $RedisTask -ErrorAction SilentlyContinue)) { & (Join-Path $StateDir 'start-redis.ps1') }
        try { Wait-Until { Test-Port $RedisPort } 45 'Redis start' } catch { Warn "Redis did not come up; the app will use its in-memory fallback." }
    }
}

function Start-App {
    foreach ($n in 'DATABASE_URL', 'REDIS_URL', 'GITHUB_TOKEN', 'GITHUB_TOKENS', 'TEST_DATABASE_URL', 'GITCORPUS_CLONES_ROOT') {
        $v = Get-UserEnv $n
        if ($v -and -not (Get-Item "Env:$n" -ErrorAction SilentlyContinue)) { Set-Item "Env:$n" $v }
    }
    if (-not $env:DATABASE_URL) { Fail "DATABASE_URL is not set - run the install first." }
    $running = Get-AppPid
    if ($running) { Ok "gitcorpus is already running (pid $running) at http://127.0.0.1:$AppPort/"; return }
    if (Test-Port $AppPort) { Fail "port $AppPort is used by another program. Close it, or set GITCORPUS_PORT to another port." }

    Start-Services
    Wait-Until { Test-Database $env:DATABASE_URL } 60 'database connection'

    Push-Location $InstallDir
    try {
        $env:PYTHONPATH = 'src'
        Info "applying database migrations ..."
        Invoke-Native $VenvPy @('-m', 'alembic', 'upgrade', 'head') 'alembic upgrade head'
        Info "starting the console ..."
        $proc = Start-Process -FilePath $VenvPy -ArgumentList '-m', 'serve' -WorkingDirectory $InstallDir `
            -WindowStyle Hidden -RedirectStandardOutput $ServeLog -RedirectStandardError $ServeErr -PassThru
        Set-Content -Path $PidFile -Value $proc.Id -Encoding Ascii
    } finally { Pop-Location }

    $healthy = $false
    for ($i = 0; $i -lt 45; $i++) {
        try { Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:$AppPort/health" -TimeoutSec 3 | Out-Null; $healthy = $true; break } catch { }
        if ($proc.HasExited) { break }
        Start-Sleep -Seconds 1
    }
    if (-not $healthy) {
        Write-Host "---- last lines of $ServeErr ----"
        Get-Content $ServeErr -Tail 25 -ErrorAction SilentlyContinue
        Fail "the console did not start."
    }
    $listen = Get-NetTCPConnection -LocalPort $AppPort -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($listen) { Set-Content -Path $PidFile -Value $listen.OwningProcess -Encoding Ascii }
    Ok "gitcorpus is up at http://127.0.0.1:$AppPort/   (log: $ServeLog)"
}

function Stop-App {
    $p = Get-AppPid
    if (-not $p) { Ok "gitcorpus is not running."; Remove-Item $PidFile -ErrorAction SilentlyContinue; return }
    Stop-Process -Id $p -Force
    Remove-Item $PidFile -ErrorAction SilentlyContinue
    Ok "stopped gitcorpus (pid $p). PostgreSQL and Redis keep running in the background."
}

function Show-Status {
    $mode = Read-Mode
    Write-Host "Install dir : $InstallDir"
    Write-Host ("Services    : " + $(if ($mode) { "postgres=$($mode.postgres), redis=$($mode.redis)" } else { 'not installed' }))
    Write-Host ("PostgreSQL  : " + $(if (Test-Port $PgPort) { "up (port $PgPort)" } else { 'down' }))
    Write-Host ("Redis       : " + $(if (Test-Port $RedisPort) { "up (port $RedisPort)" } else { 'down (app uses in-memory fallback)' }))
    $p = Get-AppPid
    Write-Host ("Console     : " + $(if ($p) { "running, pid $p, http://127.0.0.1:$AppPort/" } else { 'stopped' }))
    Write-Host ("GitHub token: " + $(if (Get-UserEnv 'GITHUB_TOKEN') { 'set' } else { 'MISSING' }))
}

switch ($Action) {
    'start'  { Start-App; Start-Process "http://127.0.0.1:$AppPort/"; exit 0 }
    'stop'   { Stop-App; exit 0 }
    'status' { Show-Status; exit 0 }
}

# ===========================================================================
# INSTALL
# ===========================================================================
Write-Host "gitcorpus installer" -ForegroundColor White
Write-Host "Install dir: $InstallDir"
New-Item -ItemType Directory -Force -Path $StateDir | Out-Null

# ---------------------------------------------------------------- 1. Git
Step "Git"
Update-PathFromRegistry
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Install-WithWinget 'Git.Git' 'Git for Windows'
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        $gitExe = 'C:\Program Files\Git\cmd'
        if (Test-Path $gitExe) { $env:Path += ";$gitExe" } else { Fail "Git was installed but is not on PATH - open a new PowerShell window and re-run." }
    }
}
Ok (& git --version)

# ---------------------------------------------------------------- 2. Python
Step "Python 3.12+"
function Find-Python {
    $candidates = @()
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($v in '3.12', '3.13') {
            $p = Get-NativeOutput { & py "-$v" -c "import sys; print(sys.executable)" }
            if ($LASTEXITCODE -eq 0 -and $p) { $candidates += $p.Trim() }
        }
    }
    foreach ($v in '312', '313') {
        $candidates += Join-Path $env:LOCALAPPDATA "Programs\Python\Python$v\python.exe"
        $candidates += "C:\Program Files\Python$v\python.exe"
    }
    $onPath = Get-Command python -ErrorAction SilentlyContinue
    if ($onPath -and $onPath.Source -notmatch 'WindowsApps') { $candidates += $onPath.Source }
    foreach ($c in $candidates) {
        if (-not (Test-Path $c)) { continue }
        $ver = Get-NativeOutput { & $c -c "import sys; print('%d.%d' % sys.version_info[:2])" }
        if ($LASTEXITCODE -eq 0 -and $ver -and [version]$ver.Trim() -ge [version]'3.12') { return $c }
    }
    return $null
}
$Python = Find-Python
if (-not $Python) {
    Install-WithWinget 'Python.Python.3.12' 'Python 3.12' @('--scope', 'user')
    $Python = Find-Python
    if (-not $Python) { Fail "Python 3.12 was installed but could not be found - open a new PowerShell window and re-run." }
}
Ok "$Python ($(& $Python --version))"

# ---------------------------------------------------------------- 3. Source code
Step "gitcorpus source code"
if (Test-Path (Join-Path $InstallDir '.git')) {
    Push-Location $InstallDir
    try {
        $dirty = & git status --porcelain --untracked-files=no
        if ($dirty) { Warn "local changes in $InstallDir - skipped 'git pull' to keep them." }
        else {
            & git pull --ff-only origin $Branch
            if ($LASTEXITCODE -ne 0) { Warn "git pull failed; continuing with the existing checkout." } else { Ok "updated to latest $Branch" }
        }
    } finally { Pop-Location }
} elseif (Test-IsRepo $InstallDir) {
    Ok "using existing source in $InstallDir"
} else {
    if ((Test-Path $InstallDir) -and (Get-ChildItem $InstallDir -Force | Select-Object -First 1)) {
        Fail "$InstallDir exists and is not empty. Pick another folder with -InstallDir."
    }
    # Keep LF endings for the bash helper scripts regardless of the user's git config.
    Invoke-Native git @('-c', 'core.autocrlf=false', 'clone', '--branch', $Branch, $RepoUrl, $InstallDir) 'git clone'
    & git -C $InstallDir config core.autocrlf false
    Ok "cloned into $InstallDir"
}
if ($InstallDir -match 'OneDrive') {
    Warn "the install folder is inside OneDrive. Cloned repos (detection scans) churn a lot of files; GITCORPUS_CLONES_ROOT will point outside OneDrive."
}

# ---------------------------------------------------------------- 4. Virtual env + deps
Step "Python virtual environment and dependencies"
if (-not (Test-Path $VenvPy)) {
    Invoke-Native $Python @('-m', 'venv', (Join-Path $InstallDir '.venv')) 'venv creation'
}
Invoke-Native $VenvPy @('-m', 'pip', 'install', '--disable-pip-version-check', '-q', '--upgrade', 'pip') 'pip upgrade'
Invoke-Native $VenvPy @('-m', 'pip', 'install', '--disable-pip-version-check', '-q',
                        '-r', (Join-Path $InstallDir 'requirements.txt'),
                        '-r', (Join-Path $InstallDir 'requirements-dev.txt')) 'pip install'
Ok "dependencies installed in .venv"

# ---------------------------------------------------------------- 5. Choose service mode
Step "Choosing how to run PostgreSQL and Redis"
$prevMode = Read-Mode
$dockerReady = Test-DockerReady
if ($Services -eq 'auto') {
    if ($prevMode) { $Services = $prevMode.postgres }
    elseif ($dockerReady) { $Services = 'docker' }
    else { $Services = 'native' }
}
if ($Services -eq 'docker' -and -not $dockerReady) {
    Fail "Docker mode was requested but Docker is not running. Start Docker Desktop, or re-run with -Services native."
}
Ok "using $Services services"

# ---------------------------------------------------------------- 6. Database password
$existingUrl = Get-UserEnv 'DATABASE_URL'
$DbPassword = $null
if ($existingUrl -and $existingUrl -match "^postgresql\+psycopg://${DbUser}:([^@]+)@localhost:$PgPort/gitcorpus$" -and -not $ResetDatabase) {
    $DbPassword = $Matches[1]
}
if (-not $DbPassword) { $DbPassword = New-RandomSecret 28 }
$DatabaseUrl     = "postgresql+psycopg://${DbUser}:$DbPassword@localhost:$PgPort/gitcorpus"
$TestDatabaseUrl = "postgresql+psycopg://${DbUser}:$DbPassword@localhost:$PgPort/gitcorpus_test"

function Register-LogonTask([string]$Name, [string]$ScriptPath) {
    try {
        $action = New-ScheduledTaskAction -Execute 'powershell.exe' `
            -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$ScriptPath`""
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable
        $principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
        Register-ScheduledTask -TaskName $Name -Action $action -Trigger $trigger -Settings $settings `
            -Principal $principal -Force | Out-Null
        Ok "logon task '$Name' registered (starts it after every sign-in)"
    } catch {
        Warn "could not register logon task '$Name' ($($_.Exception.Message)). Use '-Action start' after a reboot."
    }
}

# ---------------------------------------------------------------- 7. PostgreSQL
Step "PostgreSQL 17 on localhost:$PgPort"

function Find-PgBin {
    $found = @()
    if (Test-Path (Join-Path $PgLocalBin 'initdb.exe')) { $found += $PgLocalBin }
    foreach ($root in 'C:\Program Files\PostgreSQL') {
        if (Test-Path $root) {
            Get-ChildItem $root -Directory | Where-Object { $_.Name -match '^\d+$' -and [int]$_.Name -ge 17 } |
                Sort-Object { [int]$_.Name } -Descending |
                ForEach-Object { $b = Join-Path $_.FullName 'bin'; if (Test-Path (Join-Path $b 'initdb.exe')) { $found += $b } }
        }
    }
    foreach ($b in $found) {
        Invoke-Silent { & (Join-Path $b 'initdb.exe') --version }
        if ($LASTEXITCODE -eq 0) { return $b }
    }
    return $null
}

function Install-PgBinaries {
    $zip = Join-Path $StateDir 'pgsql.zip'
    $downloaded = $false
    foreach ($v in $PgZipVersions) {
        $url = "https://get.enterprisedb.com/postgresql/postgresql-$v-windows-x64-binaries.zip"
        try {
            $head = Invoke-WebRequest -UseBasicParsing -Method Head -Uri $url -TimeoutSec 30
            if ($head.Headers['Content-Type'] -notmatch 'zip') { continue }
            Info "downloading PostgreSQL $v binaries (~370 MB, one time) ..."
            Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $zip -TimeoutSec 3600
            $downloaded = $true; break
        } catch { continue }
    }
    if (-not $downloaded) { throw "could not download PostgreSQL binaries from get.enterprisedb.com" }
    Info "extracting ..."
    $tmp = Join-Path $StateDir 'pgsql-extract'
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Path $tmp | Out-Null
    & tar.exe -xf $zip -C $tmp
    if ($LASTEXITCODE -ne 0) { Expand-Archive -Path $zip -DestinationPath $tmp -Force }
    Remove-Item (Join-Path $StateDir 'pgsql') -Recurse -Force -ErrorAction SilentlyContinue
    Move-Item (Join-Path $tmp 'pgsql') (Join-Path $StateDir 'pgsql')
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item $zip -Force -ErrorAction SilentlyContinue
    Invoke-Silent { & (Join-Path $PgLocalBin 'initdb.exe') --version }
    if ($LASTEXITCODE -ne 0) {
        # The EDB binaries need the Microsoft Visual C++ runtime.
        Install-WithWinget 'Microsoft.VCRedist.2015+.x64' 'Visual C++ runtime'
        Invoke-Silent { & (Join-Path $PgLocalBin 'initdb.exe') --version }
        if ($LASTEXITCODE -ne 0) { throw "PostgreSQL binaries do not run on this machine" }
    }
    return $PgLocalBin
}

$pgMode = $Services
if ($pgMode -eq 'docker') {
    if ($ResetDatabase) {
        Invoke-Silent { & docker rm -f gitcorpus-postgres }
        Invoke-Silent { & docker volume rm gitcorpus-pgdata }
    }
    $exists = (& docker ps -a --filter 'name=^gitcorpus-postgres$' --format '{{.Names}}')
    if (-not $exists) {
        if (Test-Port $PgPort) { Fail "port $PgPort is already used by something else. Free it, or re-run with -Services native." }
        Info "creating container gitcorpus-postgres (postgres:17) ..."
        Invoke-Native docker @('run', '-d', '--name', 'gitcorpus-postgres', '--restart', 'unless-stopped',
            '-e', "POSTGRES_USER=$DbUser", '-e', "POSTGRES_PASSWORD=$DbPassword", '-e', 'POSTGRES_DB=gitcorpus',
            '-p', "127.0.0.1:${PgPort}:5432", '-v', 'gitcorpus-pgdata:/var/lib/postgresql/data', 'postgres:17') 'docker run postgres'
    } else {
        Invoke-Silent { & docker start gitcorpus-postgres }
    }
    Wait-Until { Invoke-Silent { & docker exec gitcorpus-postgres pg_isready -U $DbUser -q }; $LASTEXITCODE -eq 0 } 90 'PostgreSQL container ready'
    # Inside the container the local socket is trusted, so the password can always be (re)synced.
    Invoke-Silent { & docker exec gitcorpus-postgres psql -U $DbUser -d postgres -q -c "ALTER ROLE $DbUser PASSWORD '$DbPassword'" }
    Invoke-Silent { & docker exec gitcorpus-postgres createdb -U $DbUser gitcorpus_test }   # fails harmlessly if it exists
    Set-Content -Path (Join-Path $StateDir 'start-postgres.ps1') -Encoding UTF8 -Value 'docker start gitcorpus-postgres'
    Ok "PostgreSQL container running"
} else {
    $PgBin = Find-PgBin
    if (-not $PgBin) { $PgBin = Install-PgBinaries }
    Ok "PostgreSQL binaries: $PgBin"
    $pgCtl = Join-Path $PgBin 'pg_ctl.exe'

    if ($ResetDatabase -and (Test-Path $PgData)) {
        Warn "-ResetDatabase: deleting $PgData"
        Invoke-Silent { & $pgCtl stop -D $PgData -m fast }
        Remove-Item $PgData -Recurse -Force
    }
    if (-not (Test-Path (Join-Path $PgData 'PG_VERSION'))) {
        if (Test-Port $PgPort) { Fail "port $PgPort is already used by another program. Free it and re-run." }
        Info "initialising a new cluster in $PgData ..."
        $pwFile = Join-Path $StateDir 'pw.tmp'
        [IO.File]::WriteAllText($pwFile, $DbPassword)
        try {
            Invoke-Native (Join-Path $PgBin 'initdb.exe') @('-D', $PgData, '-U', $DbUser, '--auth-host=scram-sha-256',
                '--auth-local=scram-sha-256', "--pwfile=$pwFile", '--encoding=UTF8', '--locale=C') 'initdb'
        } finally { Remove-Item $pwFile -Force -ErrorAction SilentlyContinue }
        Add-Content (Join-Path $PgData 'postgresql.conf') "`nport = $PgPort`nlisten_addresses = 'localhost'`n"
    } elseif (-not $existingUrl) {
        Warn "found an existing cluster at $PgData but no saved password. If the next step fails, re-run with -ResetDatabase (deletes that database)."
    }

    $startPg = "Start-Process -FilePath '$pgCtl' -ArgumentList @('start','-D','$PgData','-l','$PgLog') -WindowStyle Hidden"
    Set-Content -Path (Join-Path $StateDir 'start-postgres.ps1') -Encoding UTF8 -Value $startPg
    if (-not (Test-Port $PgPort)) {
        Info "starting PostgreSQL ..."
        # Start detached: a daemon that inherits this console's pipes can hang the installer.
        Invoke-Expression $startPg
        try { Wait-Until { Test-Port $PgPort } 60 'PostgreSQL start' }
        catch { Get-Content $PgLog -Tail 20 -ErrorAction SilentlyContinue; Fail "PostgreSQL did not start - see $PgLog" }
    }
    $env:PGPASSWORD = $DbPassword
    try {
        foreach ($db in 'gitcorpus', 'gitcorpus_test') {
            $has = & (Join-Path $PgBin 'psql.exe') -h localhost -p $PgPort -U $DbUser -d postgres -w -tAc "select 1 from pg_database where datname='$db'"
            if ($LASTEXITCODE -ne 0) { Fail "cannot log in to PostgreSQL with the saved password. Re-run with -ResetDatabase (deletes the local gitcorpus database)." }
            if (-not $has) { Invoke-Native (Join-Path $PgBin 'createdb.exe') @('-h', 'localhost', '-p', "$PgPort", '-U', $DbUser, '-w', $db) "createdb $db" }
        }
    } finally { Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue }
    Ok "PostgreSQL cluster running (data: $PgData)"
}
Register-LogonTask $PgTask (Join-Path $StateDir 'start-postgres.ps1')

Set-UserEnv 'DATABASE_URL' $DatabaseUrl
Set-UserEnv 'TEST_DATABASE_URL' $TestDatabaseUrl
if (-not (Test-Database $DatabaseUrl)) { Fail "PostgreSQL is running but the app cannot connect with the generated credentials." }
Ok "database connection verified"

# ---------------------------------------------------------------- 8. Redis
Step "Redis 7 on localhost:$RedisPort"
$redisMode = $null
$redisStart = $null

function Get-WslDistro {
    if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) { return $null }
    $env:WSL_UTF8 = '1'
    $list = Get-NativeOutput { & wsl.exe -l -q }
    if ($LASTEXITCODE -ne 0 -or -not $list) { return $null }
    $names = $list | ForEach-Object { ($_ -replace "`0", '').Trim() } | Where-Object { $_ -and $_ -notmatch '^docker-desktop' }
    return ($names | Select-Object -First 1)
}

if ($prevMode -and $prevMode.redis -ne 'none' -and (Test-Redis)) {
    $redisMode = $prevMode.redis
    $redisStart = Get-Content (Join-Path $StateDir 'start-redis.ps1') -Raw -ErrorAction SilentlyContinue
    Ok "Redis already running ($redisMode)"
} elseif (-not $prevMode -and (Test-Redis)) {
    $redisMode = 'existing'
    $redisStart = '# Redis was already running on this machine before gitcorpus was installed.'
    Ok "an existing Redis server is answering on port $RedisPort - reusing it"
} elseif ($Services -eq 'docker') {
    $exists = (& docker ps -a --filter 'name=^gitcorpus-redis$' --format '{{.Names}}')
    if (-not $exists) {
        Invoke-Native docker @('run', '-d', '--name', 'gitcorpus-redis', '--restart', 'unless-stopped',
            '-p', "127.0.0.1:${RedisPort}:6379", '-v', 'gitcorpus-redisdata:/data', 'redis:7') 'docker run redis'
    } else { Invoke-Silent { & docker start gitcorpus-redis } }
    $redisMode = 'docker'; $redisStart = 'docker start gitcorpus-redis'
} else {
    $distro = Get-WslDistro
    if ($distro) {
        Info "installing redis-server inside WSL distro '$distro' ..."
        & wsl.exe -d $distro -u root -- sh -c 'command -v redis-server >/dev/null 2>&1 || (command -v apt-get >/dev/null && apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq redis-server)'
        & wsl.exe -d $distro -u root -- sh -c 'command -v redis-server >/dev/null'
        if ($LASTEXITCODE -eq 0) {
            $redisMode = "wsl:$distro"
            # The 'sleep infinity' keeper keeps WSL (and its localhost forwarding) alive.
            $redisStart = "Start-Process -FilePath 'wsl.exe' -ArgumentList '-d `"$distro`" -u root -- sh -c `"service redis-server start >/dev/null 2>&1; exec sleep infinity`"' -WindowStyle Hidden"
        } else { Warn "could not install redis-server in WSL distro '$distro' (needs a Debian/Ubuntu distro)." }
    }
    if (-not $redisMode) {
        try {
            Install-WithWinget 'Memurai.MemuraiDeveloper' 'Memurai (Redis-compatible server for Windows)'
            $redisMode = 'memurai'
            $redisStart = "Start-Service -Name Memurai -ErrorAction SilentlyContinue"
        } catch { Warn "Memurai install failed: $($_.Exception.Message)" }
    }
}

if ($redisMode -and $redisMode -ne 'existing') {
    Set-Content -Path (Join-Path $StateDir 'start-redis.ps1') -Encoding UTF8 -Value $redisStart
    if (-not (Test-Redis)) {
        Invoke-Expression $redisStart
        try { Wait-Until { Test-Redis } 45 'Redis start' } catch { Warn "Redis ($redisMode) did not answer on port $RedisPort." }
    }
    Register-LogonTask $RedisTask (Join-Path $StateDir 'start-redis.ps1')
}
if ($redisMode -and (Test-Redis)) {
    Set-UserEnv 'REDIS_URL' "redis://localhost:$RedisPort/0"
    Ok "Redis answering PING ($redisMode)"
} else {
    $redisMode = 'none'
    Warn ("no Redis available. gitcorpus still works using its in-memory fallback (fakeredis), but rate-limit pacing " +
          "is not shared across restarts. Install Docker Desktop or WSL (wsl --install) and re-run to add Redis.")
}

@{ postgres = $Services; redis = $redisMode; installDir = $InstallDir } | ConvertTo-Json | Set-Content -Path $ModeFile -Encoding UTF8

# ---------------------------------------------------------------- 9. GitHub token
Step "GitHub token"
function Test-GitHubToken([string]$Token) {
    try {
        $r = Invoke-WebRequest -UseBasicParsing -Uri 'https://api.github.com/rate_limit' -TimeoutSec 20 `
            -Headers @{ Authorization = "Bearer $Token"; 'User-Agent' = 'gitcorpus-setup'; Accept = 'application/vnd.github+json' }
        return ([int]$r.Headers['X-RateLimit-Limit'] -ge 5000)
    } catch { return $false }
}
$token = Get-UserEnv 'GITHUB_TOKEN'
if ($token -and -not $ReplaceToken) {
    if (Test-GitHubToken $token) { Ok "existing GITHUB_TOKEN works" }
    else { Warn "the saved GITHUB_TOKEN was rejected by GitHub - re-run with -ReplaceToken to enter a new one." }
} else {
    $token = $null
    if (Get-Command gh -ErrorAction SilentlyContinue) {
        $ghToken = Get-NativeOutput { & gh auth token }
        if ($LASTEXITCODE -eq 0 -and $ghToken) {
            $ans = Read-Host "    The GitHub CLI is logged in. Use its token for gitcorpus? [Y/n]"
            if ($ans -notmatch '^[nN]') { $token = $ghToken.Trim() }
        }
    }
    while (-not $token) {
        Write-Host ""
        Write-Host "    gitcorpus needs a GitHub token to search GitHub (read-only public access is enough)."
        Write-Host "    Create one at https://github.com/settings/tokens/new?description=gitcorpus"
        Write-Host "    (no scopes need to be ticked), then paste it below. Input is hidden."
        $secure = Read-Host "    GitHub token (leave empty to skip for now)" -AsSecureString
        $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
        try { $entered = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
        if (-not $entered) { Warn "no GitHub token set - the console runs, but searches need one. Re-run with -ReplaceToken later."; break }
        if (Test-GitHubToken $entered.Trim()) { $token = $entered.Trim() } else { Write-Host "    That token was rejected by GitHub - try again." -ForegroundColor Yellow }
    }
    if ($token) {
        if (-not (Test-GitHubToken $token)) { Warn "GitHub did not accept that token; it is saved anyway." }
        Set-UserEnv 'GITHUB_TOKEN' $token
        Ok "GITHUB_TOKEN saved to your user environment"
    }
}

# ---------------------------------------------------------------- 10. Other settings
Step "Other settings"
if ($InstallDir -match 'OneDrive' -and -not (Get-UserEnv 'GITCORPUS_CLONES_ROOT')) {
    $clones = Join-Path $StateDir 'clones'
    New-Item -ItemType Directory -Force -Path $clones | Out-Null
    Set-UserEnv 'GITCORPUS_CLONES_ROOT' $clones
    Ok "GITCORPUS_CLONES_ROOT = $clones"
}
Ok "environment variables stored at User level (new terminals see them automatically)"

# ---------------------------------------------------------------- 11. Migrations
Step "Database migrations"
Push-Location $InstallDir
try {
    $env:PYTHONPATH = 'src'
    Invoke-Native $VenvPy @('-m', 'alembic', 'upgrade', 'head') 'alembic upgrade head'
} finally { Pop-Location }
Ok "schema at head"

# ---------------------------------------------------------------- 12. Launch
if (-not $NoStart) {
    Step "Starting gitcorpus"
    Start-App
    Start-Process "http://127.0.0.1:$AppPort/"
}

# ---------------------------------------------------------------- Summary
# Keep a copy of this script outside the repo for start/stop/status.
$me = Join-Path $StateDir 'gitcorpus.ps1'
if ($PSCommandPath -and ([IO.Path]::GetFullPath($PSCommandPath) -ne $me)) { Copy-Item $PSCommandPath $me -Force }
elseif (-not (Test-Path $me) -and (Test-Path (Join-Path $InstallDir 'setup-windows.ps1'))) { Copy-Item (Join-Path $InstallDir 'setup-windows.ps1') $me -Force }
Write-Host ""
Write-Host "==================================================================" -ForegroundColor Green
Write-Host " gitcorpus is installed." -ForegroundColor Green
Write-Host "==================================================================" -ForegroundColor Green
Write-Host " Console    : http://127.0.0.1:$AppPort/   (health: /health)"
Write-Host " Code       : $InstallDir"
Write-Host " Services   : PostgreSQL ($Services, port $PgPort), Redis ($redisMode)"
Write-Host " Logs       : $StateDir"
Write-Host ""
Write-Host " Daily use (PowerShell):"
Write-Host "   powershell -ExecutionPolicy Bypass -File `"$me`" -Action start"
Write-Host "   powershell -ExecutionPolicy Bypass -File `"$me`" -Action stop"
Write-Host "   powershell -ExecutionPolicy Bypass -File `"$me`" -Action status"
Write-Host " Update later: re-run the installer; it pulls the latest code and migrates."
if ($script:Warnings.Count) {
    Write-Host ""
    Write-Host " Warnings:" -ForegroundColor Yellow
    $script:Warnings | ForEach-Object { Write-Host "   - $_" -ForegroundColor Yellow }
}
