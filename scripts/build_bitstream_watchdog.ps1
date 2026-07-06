param(
    [int]$NoGrowthSec = 300,
    [int]$TotalTimeoutSec = 1200,
    [int]$PollSec = 5
)

$ErrorActionPreference = "Stop"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$root = (Resolve-Path -LiteralPath (Join-Path $scriptDir "..")).Path
$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$logDir = Join-Path $root "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

$mainLog = Join-Path $logDir "nand_writer_bitstream_$stamp.vivado.log"
$journal = Join-Path $logDir "nand_writer_bitstream_$stamp.vivado.jou"
$tcl = Join-Path $scriptDir "build_bitstream.tcl"
$startTime = Get-Date
$offset = 0L
$lastGrowth = Get-Date

function Read-NewLog {
    if (-not (Test-Path -LiteralPath $mainLog)) {
        return
    }
    $item = Get-Item -LiteralPath $mainLog
    if ($item.Length -lt $script:offset) {
        $script:offset = 0L
    }
    if ($item.Length -le $script:offset) {
        return
    }
    $fs = [System.IO.File]::Open($mainLog, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
    try {
        [void]$fs.Seek($script:offset, [System.IO.SeekOrigin]::Begin)
        $count = [int]($item.Length - $script:offset)
        $buffer = New-Object byte[] $count
        [void]$fs.Read($buffer, 0, $count)
        $text = [System.Text.Encoding]::Default.GetString($buffer)
        if ($text.Length -gt 0) {
            Write-Host $text
        }
        $script:offset = $item.Length
        $script:lastGrowth = Get-Date
    }
    finally {
        $fs.Dispose()
    }
}

function Stop-ThisRun {
    param([System.Diagnostics.Process]$Process)
    if ($Process -and -not $Process.HasExited) {
        & taskkill.exe /PID $Process.Id /T /F | Out-Host
    }
    Get-Process -Name vivado -ErrorAction SilentlyContinue |
        Where-Object { $_.StartTime -ge $startTime } |
        Stop-Process -Force -ErrorAction SilentlyContinue
}

$vivado = (Get-Command vivado).Source
$cmdExe = Join-Path $env:SystemRoot "System32\cmd.exe"
$psi = [System.Diagnostics.ProcessStartInfo]::new()
$psi.FileName = $cmdExe
$psi.WorkingDirectory = $root
$psi.Arguments = "/d /c """"$vivado"" -mode batch -source ""$tcl"" -log ""$mainLog"" -journal ""$journal"""""
$psi.UseShellExecute = $false
$psi.CreateNoWindow = $true

$proc = [System.Diagnostics.Process]::new()
$proc.StartInfo = $psi
[void]$proc.Start()

Write-Host "NAND_WRITER_WATCHDOG_START pid=$($proc.Id) no_growth=${NoGrowthSec}s total_timeout=${TotalTimeoutSec}s"
Write-Host "MAIN_LOG=$mainLog"

$deadline = (Get-Date).AddSeconds($TotalTimeoutSec)
while (-not $proc.HasExited) {
    Read-NewLog
    $now = Get-Date
    if (($now - $lastGrowth).TotalSeconds -ge $NoGrowthSec) {
        Write-Host "NAND_WRITER_WATCHDOG_NO_GROWTH timeout=${NoGrowthSec}s"
        Stop-ThisRun -Process $proc
        exit 124
    }
    if ($now -ge $deadline) {
        Write-Host "NAND_WRITER_WATCHDOG_TOTAL_TIMEOUT timeout=${TotalTimeoutSec}s"
        Stop-ThisRun -Process $proc
        exit 124
    }
    Start-Sleep -Seconds $PollSec
    $proc.Refresh()
}

Read-NewLog
Write-Host "NAND_WRITER_WATCHDOG_EXIT code=$($proc.ExitCode)"
exit $proc.ExitCode
