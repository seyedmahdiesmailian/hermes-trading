<#
Hermes bridge watchdog (FIX_BACKLOG E2) — replaces bridge_watchdog.bat.

What the bat did wrong:
  * `taskkill /f /im pythonw.exe` killed EVERY pythonw on the box, not just
    the bridge;
  * one HTTP probe with a 10 s timeout, so a busy-but-alive bridge counted as
    dead and got killed (1681 "BRIDGE DOWN" lines for a handful of real
    outages);
  * watchdog.log grew without bound.

Now: three probes two seconds apart, PID-targeted restart (only pythonw whose
command line runs bridge.py), log rotation at 1 MB, and a single "restart
issued" line per catch so the log stays readable.
#>

$ErrorActionPreference = "Continue"

$BridgeUrl  = "http://127.0.0.1:5050/health"
$BridgePy   = "C:\Temp\bridge.py"
$Pythonw    = "C:\Program Files\Python311\pythonw.exe"
$LogFile    = "C:\Temp\watchdog.log"
$LogMaxSize = 1MB
$Probes     = 3
$ProbeGap   = 2

function Write-Log([string]$msg) {
    if ((Test-Path $LogFile) -and ((Get-Item $LogFile).Length -gt $LogMaxSize)) {
        $rot = "$LogFile.1"
        if (Test-Path $rot) { Remove-Item $rot -Force -ErrorAction SilentlyContinue }
        Move-Item $LogFile $rot -Force -ErrorAction SilentlyContinue
    }
    Add-Content -Path $LogFile -Value ("{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $msg) -Encoding UTF8
}

function Test-Bridge {
    for ($i = 1; $i -le $Probes; $i++) {
        try {
            $r = Invoke-WebRequest -UseBasicParsing -Uri $BridgeUrl -TimeoutSec 15
            if ($r.StatusCode -eq 200 -and $r.Content -match '"ok"\s*:\s*true') { return $true }
        } catch { }
        if ($i -lt $Probes) { Start-Sleep -Seconds $ProbeGap }
    }
    return $false
}

if (Test-Bridge) { exit 0 }

Write-Log "BRIDGE DOWN after $Probes probes - restarting (pid-targeted)"

# only the bridge's own pythonw processes, never the whole pythonw family
$targets = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" -ErrorAction SilentlyContinue |
           Where-Object { $_.CommandLine -and $_.CommandLine -like "*bridge.py*" }
if ($targets) {
    foreach ($t in $targets) {
        Write-Log ("killing pid " + $t.ProcessId)
        Stop-Process -Id $t.ProcessId -Force -ErrorAction SilentlyContinue
    }
    Start-Sleep -Seconds 3
} else {
    Write-Log "no live bridge process found"
}

if (-not (Test-Path $Pythonw)) { Write-Log ("pythonw missing: " + $Pythonw); exit 1 }
if (-not (Test-Path $BridgePy)) { Write-Log ("bridge.py missing: " + $BridgePy); exit 1 }

Start-Process -FilePath $Pythonw -ArgumentList $BridgePy -WindowStyle Hidden
Write-Log "RESTART ISSUED"

# MT5 itself: if the terminal is gone, the guard task handles it, but note it
if (-not (Get-Process -Name terminal64 -ErrorAction SilentlyContinue)) {
    Write-Log "terminal64 not running - HermesMT5Guard owns that recovery"
}
exit 0
