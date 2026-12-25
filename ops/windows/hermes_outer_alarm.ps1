<#
Hermes outer alarm (FIX_BACKLOG C2).

Runs on the WINDOWS side so it still fires when the Linux host (brain) is dead.
It watches the three things that a Linux-side monitor cannot report when the
whole band is down:

  1. C:\HermesBackups\heartbeat.json  — pushed here by the Linux host every
     5 minutes (scripts/heartbeat_push.py). Stale > 15 min => Linux is dead,
     the daemon is dead, or the pusher is dead.
  2. Newest C:\HermesBackups\hermes_backup_*.tar.gz — stale > 26 h => offsite
     backup stopped working.
  3. Bridge http://127.0.0.1:5050/health and the MT5 terminal64.exe process.

Alarm channel: Telegram, token stored DPAPI-encrypted (LocalMachine scope) in
bot_token.dpapi, chat id in alarm_chat.txt. Same bad state re-announces at most
every 6 h; a recovery sends one short "back to normal" line.

Exit code 1 when something is bad (visible in Task Scheduler history).
#>

$ErrorActionPreference = "Continue"

$Root        = "C:\HermesBackups"
$ScriptDir   = "C:\Hermes\Scripts"
$StateFile   = Join-Path $ScriptDir "alarm_state.json"
$TokenFile   = Join-Path $ScriptDir "bot_token.dpapi"
$ChatFile    = Join-Path $ScriptDir "alarm_chat.txt"
$HbFile      = Join-Path $Root "heartbeat.json"
$LogFile     = Join-Path $ScriptDir "hermes_outer_alarm.log"

$HeartbeatMaxAge = 900      # 15 min
$BackupMaxAge    = 93600    # 26 h
$ResendAfter     = 21600    # 6 h

function Write-Log([string]$msg) {
    $line = "{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $msg
    try { Add-Content -Path $LogFile -Value $line -Encoding UTF8 } catch { }
}

function Get-Token {
    # token is ProtectedData(LocalMachine) base64 — ConvertTo-SecureString would
    # expect the per-user ConvertFrom-SecureString format and fail.
    if (-not (Test-Path $TokenFile)) { return $null }
    try {
        Add-Type -AssemblyName System.Security
        $raw = [Convert]::FromBase64String((Get-Content $TokenFile -Raw).Trim())
        $plain = [Security.Cryptography.ProtectedData]::Unprotect($raw, $null,
                    [Security.Cryptography.DataProtectionScope]::LocalMachine)
        return [Text.Encoding]::UTF8.GetString($plain)
    } catch { Write-Log ("token decrypt failed: " + $_.Exception.Message); return $null }
}

function Resolve-TelegramIp {
    # ISP DNS hijacks api.telegram.org; ask 1.1.1.1 over DoH instead.
    foreach ($doh in @("https://1.1.1.1/dns-query?name=api.telegram.org&type=A",
                       "https://8.8.8.8/resolve?name=api.telegram.org&type=A")) {
        try {
            $r = Invoke-RestMethod -Uri $doh -Headers @{ accept = "application/dns-json" } -TimeoutSec 10
            $a = @($r.Answer | Where-Object { $_.type -eq 1 } | Select-Object -First 1)
            if ($a.Count -gt 0) { return $a[0].data }
        } catch { }
    }
    return $null
}

function Send-Telegram([string]$text) {
    $token = Get-Token
    if (-not $token) { Write-Log "no token — cannot send"; return $false }
    if (-not (Test-Path $ChatFile)) { Write-Log "no chat id — cannot send"; return $false }
    $chat = (Get-Content $ChatFile -Raw).Trim()
    $body = @{ chat_id = $chat; text = $text; disable_web_page_preview = $true }

    # 1) normal hostname path (works when Windows DNS is clean)
    try {
        Invoke-RestMethod -Uri ("https://api.telegram.org/bot" + $token + "/sendMessage") `
            -Method Post -Body $body -TimeoutSec 20 | Out-Null
        return $true
    } catch { Write-Log ("direct send failed: " + $_.Exception.Message) }

    # 2) pinned IP + SNI through curl.exe --resolve
    $ip = Resolve-TelegramIp
    if ($ip) {
        try {
            $args2 = @("-s", "-S", "--max-time", "20",
                       "--resolve", ("api.telegram.org:443:" + $ip),
                       "-X", "POST",
                       "-d", ("chat_id=" + $chat + "&text=" + [uri]::EscapeDataString($text)),
                       ("https://api.telegram.org/bot" + $token + "/sendMessage"))
            $out = & curl.exe @args2 2>&1
            if ($LASTEXITCODE -eq 0) { return $true }
            Write-Log ("curl send failed: " + ($out -join " "))
        } catch { Write-Log ("curl send threw: " + $_.Exception.Message) }
    } else {
        Write-Log "DoH resolve of api.telegram.org failed"
    }
    return $false
}

$checks = @{}

# --- 1. Linux heartbeat -----------------------------------------------------
if (Test-Path $HbFile) {
    $age = ((Get-Date) - (Get-Item $HbFile).LastWriteTime).TotalSeconds
    $hbNote = "heartbeat age {0:N0}s" -f $age
    $checks["heartbeat"] = @{ bad = ($age -gt $HeartbeatMaxAge); detail = $hbNote }
} else {
    $checks["heartbeat"] = @{ bad = $true; detail = "heartbeat file missing (Linux never pushed)" }
}

# --- 2. offsite backup freshness -------------------------------------------
$bak = Get-ChildItem (Join-Path $Root "hermes_backup_*.tar.gz") -ErrorAction SilentlyContinue |
       Sort-Object LastWriteTime -Descending | Select-Object -First 1
if ($bak) {
    $bAge = ((Get-Date) - $bak.LastWriteTime).TotalHours
    $checks["backup"] = @{ bad = ($bAge -gt 26); detail = ("newest backup {0:N1}h old ({1})" -f $bAge, $bak.Name) }
} else {
    $checks["backup"] = @{ bad = $true; detail = "no backup archive found" }
}

# --- 3. bridge + MT5 terminal ----------------------------------------------
$bridgeOk = $false
try {
    $resp = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:5050/health" -TimeoutSec 10
    $bridgeOk = ($resp.StatusCode -eq 200)
} catch { $bridgeOk = $false }
$checks["bridge"] = @{ bad = (-not $bridgeOk); detail = $(if ($bridgeOk) { "bridge health 200" } else { "bridge /health unreachable" }) }

$mt5 = @(Get-Process -Name terminal64 -ErrorAction SilentlyContinue)
$checks["mt5"] = @{ bad = ($mt5.Count -eq 0); detail = $(if ($mt5.Count -gt 0) { "terminal64 alive (pid " + $mt5[0].Id + ")" } else { "terminal64 NOT running" }) }

# --- state / announce -------------------------------------------------------
$state = @{}
if (Test-Path $StateFile) {
    try { $state = Get-Content $StateFile -Raw | ConvertFrom-Json -AsHashtable } catch { $state = @{} }
}
if ($null -eq $state) { $state = @{} }
$now = [int][double]::Parse((Get-Date -UFormat %s))

$toSend = @()
$badKeys = @()
foreach ($k in $checks.Keys) {
    $c = $checks[$k]
    $prev = $state[$k]
    if ($c.bad) {
        $badKeys += $k
        $last = 0
        if ($prev -and $prev.last_sent) { $last = [int]$prev.last_sent }
        if (($now - $last) -ge $ResendAfter) {
            $toSend += ("⚠️ Hermes outer alarm — {0}: {1}" -f $k, $c.detail)
            $state[$k] = @{ bad = $true; last_sent = $now; detail = $c.detail }
        } elseif (-not $prev) {
            $state[$k] = @{ bad = $true; last_sent = $last; detail = $c.detail }
        }
    } else {
        if ($prev -and $prev.bad) {
            $toSend += ("✅ Hermes recovered — {0}: {1}" -f $k, $c.detail)
        }
        $state[$k] = @{ bad = $false; last_sent = 0; detail = $c.detail }
    }
}

if ($toSend.Count -gt 0) {
    $msg = ($toSend -join "`n")
    $msg = $msg + "`n— outer monitor (Windows side), " + (Get-Date -Format "yyyy-MM-dd HH:mm")
    $ok = Send-Telegram $msg
    Write-Log ("announce ok=" + $ok + " :: " + ($toSend -join " | "))
} else {
    Write-Log ("quiet :: " + (($checks.Keys | ForEach-Object { "$_=" + $checks[$_].detail }) -join "; "))
}

try {
    $state | ConvertTo-Json -Depth 4 | Set-Content -Path $StateFile -Encoding UTF8
} catch { Write-Log ("state write failed: " + $_.Exception.Message) }

if ($badKeys.Count -gt 0) { exit 1 } else { exit 0 }
