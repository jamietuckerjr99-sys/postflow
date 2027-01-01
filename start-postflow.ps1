$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

$pyExe = $null
$pyArgs = @()

# 1. Common install folders (preferred: these are real installs, not store aliases)
$roots = @(
    (Join-Path $env:LOCALAPPDATA "Programs\Python"),
    $env:ProgramFiles,
    ${env:ProgramFiles(x86)}
)
foreach ($r in $roots) {
    if (Test-Path $r) {
        $found = Get-ChildItem $r -Filter "Python3*" -Directory -ErrorAction SilentlyContinue |
            ForEach-Object { Join-Path $_.FullName "python.exe" } |
            Where-Object { Test-Path $_ } |
            Select-Object -First 1
        if ($found) { $pyExe = $found; break }
    }
}

# 2. Python launcher
if (-not $pyExe -and (Get-Command py -ErrorAction SilentlyContinue)) {
    try {
        & py -3 --version *> $null
        if ($LASTEXITCODE -eq 0) { $pyExe = "py"; $pyArgs = @("-3") }
    } catch { }
}

# 3. python on PATH (last resort; may be a store alias)
if (-not $pyExe -and (Get-Command python -ErrorAction SilentlyContinue)) {
    try {
        & python --version *> $null
        if ($LASTEXITCODE -eq 0) { $pyExe = "python"; $pyArgs = @() }
    } catch { }
}

if (-not $pyExe) {
    Write-Host ""
    Write-Host "Python was not found on this computer."
    Write-Host ""
    Write-Host "PostFlow needs Python 3.10 or newer."
    Write-Host ""
    Write-Host "1. Open https://www.python.org/downloads/"
    Write-Host "2. Download the latest Python for Windows."
    Write-Host "3. Run the installer."
    Write-Host "4. Tick `"Add python.exe to PATH`" at the bottom of the first screen."
    Write-Host "5. Click Install Now."
    Write-Host "6. Double-click start-postflow.bat again."
    Write-Host ""
    Read-Host "Press Enter to close"
    exit 1
}

$ver = & $pyExe @($pyArgs + @("--version")) 2>&1
Write-Host "Found $ver at $pyExe"

$m = [regex]::Match("$ver", "Python\s+(\d+)\.(\d+)")
if ($m.Success) {
    $maj = [int]$m.Groups[1].Value
    $min = [int]$m.Groups[2].Value
    if ($maj -lt 3 -or ($maj -eq 3 -and $min -lt 10)) {
        Write-Host ""
        Write-Host "PostFlow needs Python 3.10 or newer. You have $ver."
        Write-Host "Please install a newer Python from https://www.python.org/downloads/"
        Write-Host "and tick `"Add python.exe to PATH`"."
        Write-Host ""
        Read-Host "Press Enter to close"
        exit 1
    }
}

# First-run setup
if (-not (Test-Path "config.json") -and (Test-Path "config.example.json")) {
    Copy-Item "config.example.json" "config.json"
    Write-Host "Created config.json from the example file."
}
foreach ($d in @("media", "media\photos", "media\videos", "data")) {
    if (-not (Test-Path $d)) { New-Item -ItemType Directory -Path $d | Out-Null }
}

Write-Host ""
Write-Host "Starting PostFlow..."
Write-Host "Keep this window open. Press Ctrl+C to stop."
Write-Host ""

& $pyExe @($pyArgs + @("main.py", "web"))
Write-Host ""
Write-Host "PostFlow stopped."
