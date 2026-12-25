# ARK-Builder installer and setup check for Windows.
#
# Run it from the ARK-Builder folder:
#   powershell -ExecutionPolicy Bypass -File .\install.ps1
#
# It checks what ARK needs, sets up ARK's Python environment, and says what to
# fix. Every line it prints also goes to install-log.txt in this folder; that
# file holds no password, key or email, so you can paste it when asking for help.
# Each check has a code (ARK-I01 ...) to quote when you ask about it.
#
# It installs nothing outside this folder: for a missing tool it prints the
# command to install it, for you to run.

param(
    [switch]$SkipDoctor  # skip `ark doctor` (it starts a test sandbox, about a minute)
)

$ErrorActionPreference = 'Continue'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$LogPath = Join-Path $Root 'install-log.txt'
$script:Failed = @()
$script:Warned = @()

function Write-Line {
    param([string]$Text, [string]$Color = '')
    if ($Color) { Write-Host $Text -ForegroundColor $Color } else { Write-Host $Text }
    Add-Content -Path $LogPath -Value $Text -Encoding UTF8
}

function Write-Result {
    # One check's outcome: [OK], [WARN] or [FAIL], its code, and how to fix it.
    param([string]$Code, [string]$Status, [string]$What, [string]$Fix = '')
    $color = 'Green'
    if ($Status -eq 'FAIL') { $color = 'Red'; $script:Failed += $Code }
    if ($Status -eq 'WARN') { $color = 'Yellow'; $script:Warned += $Code }
    Write-Line ("[{0}] {1} {2}" -f $Status, $Code, $What) $color
    if ($Fix) { Write-Line ("       Fix: {0}" -f $Fix) }
}

function Find-Tool {
    param([string]$Name)
    $cmd = Get-Command $Name -ErrorAction SilentlyContinue
    if ($null -eq $cmd) { return $null }
    return $cmd.Source
}

function Invoke-Logged {
    # Run a program, show and log its output line by line; return its exit code.
    param([string]$Exe, [string[]]$Arguments)
    try {
        & $Exe @Arguments 2>&1 | ForEach-Object { Write-Line ("       " + "$_") }
        return $LASTEXITCODE
    } catch {
        Write-Line ("       could not start {0}: {1}" -f $Exe, $_.Exception.Message)
        return 9999
    }
}

Set-Content -Path $LogPath -Value '' -Encoding UTF8
Write-Line '===== ARK-Builder install log ====='
Write-Line ("Time (UTC): {0}" -f (Get-Date).ToUniversalTime().ToString('yyyy-MM-dd HH:mm:ss'))
Write-Line ("Windows: {0}, PowerShell {1}" -f [System.Environment]::OSVersion.VersionString, $PSVersionTable.PSVersion)
Write-Line ("Folder: {0}" -f $Root)
Write-Line ''

# ARK-I01: the right folder
$pyproject = Join-Path $Root 'pyproject.toml'
if ((Test-Path $pyproject) -and (Select-String -Path $pyproject -Pattern 'name = "ark' -Quiet)) {
    Write-Result 'ARK-I01' 'OK' 'running in the ARK-Builder folder'
} else {
    Write-Result 'ARK-I01' 'FAIL' 'this is not the ARK-Builder folder' 'cd to the folder you cloned ARK-Builder into, then run .\install.ps1 again'
    Write-Line 'Stopping: the other checks need the ARK-Builder folder.'
    exit 1
}
Set-Location $Root

# ARK-I02: memory (ARK is tested on 16 GB)
try {
    $ramGb = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB, 1)
    if ($ramGb -ge 15) {
        Write-Result 'ARK-I02' 'OK' ("memory: {0} GB" -f $ramGb)
    } else {
        Write-Result 'ARK-I02' 'WARN' ("memory: {0} GB; ARK is tested on 16 GB" -f $ramGb) 'close other apps while ARK builds, and keep 2 workers'
    }
} catch {
    Write-Result 'ARK-I02' 'WARN' 'could not read the memory size' 'none needed; ark doctor checks free memory'
}

# ARK-I03: Git
$git = Find-Tool 'git'
if ($git) {
    $gitVersion = (& $git --version) 2>$null
    Write-Result 'ARK-I03' 'OK' ("Git: {0}" -f $gitVersion)
} else {
    Write-Result 'ARK-I03' 'FAIL' 'Git is not installed (ARK keeps every project in Git)' 'winget install --id Git.Git -e   then open a new PowerShell window'
}

# ARK-I04: uv (installs ARK's Python and packages)
$uv = Find-Tool 'uv'
if ($uv) {
    $uvVersion = (& $uv --version) 2>$null
    Write-Result 'ARK-I04' 'OK' ("uv: {0}" -f $uvVersion)
} else {
    Write-Result 'ARK-I04' 'FAIL' 'uv is not installed (it sets up ARK''s Python)' 'winget install --id astral-sh.uv -e   then open a new PowerShell window'
}

# ARK-I05: ARK's Python environment, from the lock file (pinned versions)
if ($uv) {
    Write-Line '[....] ARK-I05 setting up ARK''s Python environment (uv sync --locked; the first time takes a few minutes)'
    $code = Invoke-Logged $uv @('sync', '--locked')
    if ($code -eq 0) {
        Write-Result 'ARK-I05' 'OK' 'ARK''s Python environment is ready (.venv)'
    } else {
        Write-Result 'ARK-I05' 'FAIL' ("uv sync stopped with exit code {0} (its output is above)" -f $code) 'check your internet connection and run .\install.ps1 again; if it repeats, send install-log.txt'
    }
} else {
    Write-Result 'ARK-I05' 'FAIL' 'skipped: needs uv (ARK-I04)' 'fix ARK-I04 first'
}

# ARK-I06: the pre-commit secret scan
if ($git -and (Test-Path (Join-Path $Root '.git'))) {
    & $git config core.hooksPath .githooks
    if ($LASTEXITCODE -eq 0) {
        Write-Result 'ARK-I06' 'OK' 'the secret scan runs before every commit (core.hooksPath .githooks)'
    } else {
        Write-Result 'ARK-I06' 'WARN' 'could not set core.hooksPath' 'git config core.hooksPath .githooks'
    }
} else {
    Write-Result 'ARK-I06' 'WARN' 'not a Git checkout, so no commit hook was set' 'clone ARK-Builder with git clone to get updates and the hook'
}

# ARK-I07: Claude Code, the copy the Agent SDK uses, and its sign-in
$claude = Join-Path $Root '.venv\Lib\site-packages\claude_agent_sdk\_bundled\claude.exe'
if (Test-Path $claude) {
    $claudeVersion = (& $claude --version) 2>$null
    Write-Result 'ARK-I07' 'OK' ("Claude Code for ARK: {0}" -f $claudeVersion)
    $statusText = (& $claude auth status --json) 2>$null | Out-String
    $status = $null
    try { $status = $statusText | ConvertFrom-Json } catch { $status = $null }
    if ($null -eq $status) {
        Write-Result 'ARK-I08' 'WARN' 'could not read the Claude sign-in status' ("run this once and type /login:  & '{0}'" -f $claude)
    } elseif ($status.loggedIn -eq $true) {
        # Only the method is shown: the status also holds your email.
        if ($status.authMethod -eq 'claude.ai') {
            Write-Result 'ARK-I08' 'WARN' 'signed in with a Claude subscription; ARK is paused until it runs on an API key' 'see "Status" at the top of README.md; do not run ARK on a subscription'
        } else {
            Write-Result 'ARK-I08' 'OK' ("signed in to Claude (method: {0})" -f $status.authMethod)
        }
    } else {
        Write-Result 'ARK-I08' 'FAIL' 'not signed in to Claude' ("run this once, type /login and sign in, then /exit:  & '{0}'" -f $claude)
    }
} else {
    Write-Result 'ARK-I07' 'FAIL' 'Claude Code for ARK is missing (it comes with ARK''s Python packages)' 'fix ARK-I05, then run .\install.ps1 again'
}

# ARK-I09: Docker Sandboxes (sbx), where ARK runs and tests all code
$sbx = Find-Tool 'sbx'
if ($sbx) {
    $sbxVersion = (& $sbx version) 2>$null | Select-Object -First 1
    Write-Result 'ARK-I09' 'OK' ("Docker Sandboxes: {0}" -f $sbxVersion)
} else {
    Write-Result 'ARK-I09' 'FAIL' 'Docker Sandboxes (sbx) is not installed; ARK runs all code inside its sandboxes' 'install Docker Sandboxes from Docker''s documentation, run  sbx login  and  sbx daemon start, then open a new PowerShell window'
}

# ARK-I10: ark doctor (daemon, settings, network policy, disk, memory, a test sandbox)
if ($SkipDoctor) {
    Write-Result 'ARK-I10' 'WARN' 'ark doctor was skipped (-SkipDoctor)' 'uv run ark doctor'
} elseif ($uv -and $sbx -and ($script:Failed -notcontains 'ARK-I05')) {
    Write-Line '[....] ARK-I10 running ark doctor (it starts a short test sandbox; about a minute)'
    $code = Invoke-Logged $uv @('run', 'ark', 'doctor')
    if ($code -eq 0) {
        Write-Result 'ARK-I10' 'OK' 'ark doctor: every check passed'
    } else {
        Write-Result 'ARK-I10' 'FAIL' 'ark doctor found problems (each [FAIL] line above has its fix)' 'apply the fixes above, then run  uv run ark doctor  again'
    }
} else {
    Write-Result 'ARK-I10' 'FAIL' 'skipped: needs uv, the Python environment and sbx (ARK-I04, I05, I09)' 'fix those first'
}

Write-Line ''
if ($script:Failed.Count -eq 0) {
    Write-Line '===== Ready =====' 'Green'
    if ($script:Warned.Count -gt 0) { Write-Line ("Warnings to read: {0}" -f ($script:Warned -join ', ')) 'Yellow' }
    Write-Line 'Start ARK:  uv run ark dashboard'
    Write-Line 'It opens the dashboard in your browser. Keep that PowerShell window open while ARK works.'
    Write-Line 'Next: README.md, "Your first project".'
    $exitCode = 0
} else {
    Write-Line ("===== Not ready: {0} =====" -f ($script:Failed -join ', ')) 'Red'
    Write-Line 'Fix each [FAIL] above (the Fix: line under it), then run .\install.ps1 again.'
    Write-Line ("If a fix is unclear, send {0} and quote the code." -f $LogPath)
    $exitCode = 1
}
Write-Line '===== end of install log ====='
exit $exitCode
