<#
Run by "Start Aquarius Bot Manager.bat" -- never typed by hand. Gets a private Python
runtime in .\runtime\python (no system-wide install, no PATH changes, no Microsoft Store
stub), starts the manager hidden in the background, and opens the setup page in the
browser. Safe to run again: each step is skipped if it's already done.
#>
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # PS 5.1's progress bar makes downloads ~10x slower
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$root    = $PSScriptRoot
$rt      = Join-Path $root "runtime"
$pyDir   = Join-Path $rt "python"
$pyExe   = Join-Path $pyDir "python.exe"
$pywExe  = Join-Path $pyDir "pythonw.exe"
$PyVer   = "3.12.8"
$Port    = 8765
$Task    = "AquariusBotManager"
$Url     = "http://127.0.0.1:$Port/"

function Step($m) { Write-Host "  - $m" }

try {
    # 1. Python (the "embeddable" zip: a self-contained folder, no installer)
    if (-not (Test-Path $pyExe)) {
        Step "Downloading Python $PyVer (one-time)..."
        New-Item -ItemType Directory -Force $pyDir | Out-Null
        $zip = Join-Path $rt "python-embed.zip"
        Invoke-WebRequest "https://www.python.org/ftp/python/$PyVer/python-$PyVer-embed-amd64.zip" -OutFile $zip -UseBasicParsing
        Expand-Archive $zip -DestinationPath $pyDir -Force
        Remove-Item $zip
        # The embeddable build ignores the script folder and site-packages unless told otherwise.
        $pth = Get-ChildItem $pyDir -Filter "python*._pth" | Select-Object -First 1
        $lines = Get-Content $pth.FullName | Where-Object { $_ -notmatch '^\s*#?\s*import site' }
        Set-Content $pth.FullName -Value ($lines + @("..\..", "Lib\site-packages", "import site")) -Encoding ASCII
    }

    # 2. psutil (the one third-party package the Windows backend needs), straight from its wheel
    $site = Join-Path $pyDir "Lib\site-packages"
    if (-not (Test-Path (Join-Path $site "psutil"))) {
        Step "Downloading psutil (one-time)..."
        New-Item -ItemType Directory -Force $site | Out-Null
        $meta = Invoke-RestMethod "https://pypi.org/pypi/psutil/json"
        $whl = $meta.urls | Where-Object { $_.filename -like "*win_amd64.whl" -and $_.filename -match "cp3(7|12)|abi3" } | Select-Object -First 1
        if (-not $whl) { throw "Couldn't find a Windows psutil package on PyPI." }
        $zip = Join-Path $rt "psutil.zip"
        Invoke-WebRequest $whl.url -OutFile $zip -UseBasicParsing
        Expand-Archive $zip -DestinationPath $site -Force
        Remove-Item $zip
    }

    # 3. Start the manager in the background unless it's already answering
    function Test-Up { try { (Invoke-WebRequest $Url -UseBasicParsing -TimeoutSec 2) | Out-Null; $true } catch { $_.Exception.Response -ne $null } }
    $up = Test-Up
    $viaTask = $false
    if ($up) {
        # After an update the old version may still be running: restart it. The bots keep running.
        $new = (Get-ChildItem $root -Filter *.py -File | ForEach-Object { (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower() } | Sort-Object) -join ","
        $nowFile = Join-Path $root ".abm-state\running-files"
        $now = if (Test-Path $nowFile) { (Get-Content $nowFile -Raw).Trim() } else { "" }
        $own = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
        $proc = if ($own) { Get-CimInstance Win32_Process -Filter "ProcessId=$($own.OwningProcess)" }
        if ($new -ne $now -and $proc -and $proc.CommandLine -like "*manager.py*" -and $proc.ExecutablePath -in $pyExe, $pywExe) {
            Step "Restarting the manager on the new version (your bots keep running)..."
            $t = Get-ScheduledTask -TaskName $Task -ErrorAction SilentlyContinue
            $viaTask = [bool]($t -and $t.State -eq "Running" -and $t.Actions[0].Execute -in $pyExe, $pywExe)
            Stop-Process -Id $proc.ProcessId -Force
            for ($i = 0; $i -lt 20 -and (Test-Up); $i++) { Start-Sleep -Milliseconds 500 }
            $up = $false
        }
    }
    if ($viaTask) {
        Start-ScheduledTask -TaskName $Task
        for ($i = 0; $i -lt 300 -and -not $up; $i++) { Start-Sleep -Seconds 1; $up = Test-Up }
        if (-not $up) { throw "The manager didn't come back. Restart this PC to start it." }
    }
    if (-not $up) {
        Step "Starting the manager..."
        $cfg = Join-Path $root "instances.json"
        $logOut = Join-Path $root "manager-stdout.log"
        $logErr = Join-Path $root "manager-stderr.log"
        Start-Process -FilePath $pywExe -WorkingDirectory $root -WindowStyle Hidden `
            -ArgumentList "manager.py", "--config", "`"$cfg`"", "serve", "--host", "127.0.0.1", "--port", "$Port" `
            -RedirectStandardOutput $logOut -RedirectStandardError $logErr
        $up = $false
        # Generous: on a fresh install the manager downloads Java (~50 MB) before it starts answering.
        for ($i = 0; $i -lt 300 -and -not $up; $i++) { Start-Sleep -Seconds 1; $up = Test-Up }
        if (-not $up) { throw "The manager didn't start. Details are in $logErr" }
    }

    Step "Opening your browser."
    Start-Process $Url
}
catch {
    Write-Host ""
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
