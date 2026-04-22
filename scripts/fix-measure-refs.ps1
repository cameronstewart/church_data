<#
.SYNOPSIS
    Repair measure DAX that got corrupted by the over-eager table-rename
    pass in refactor-model.ps1 (which rewrote table names inside [measure]
    references).
#>

[CmdletBinding()]
param(
    [string]$TabularEditorExe = "D:\Program Files (x86)\Tabular Editor\TabularEditor.exe",
    [int]$Port = 0,
    [string]$DatabaseName = ""
)

$ErrorActionPreference = "Stop"

function Test-PortListening {
    param([int]$Port)
    $c = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $c.BeginConnect("127.0.0.1", $Port, $null, $null)
        if ($iar.AsyncWaitHandle.WaitOne(500)) { $c.EndConnect($iar); return $true }
        return $false
    } catch { return $false } finally { $c.Close() }
}
function Find-Port {
    $p = Get-Process -Name "msmdsrv" -ErrorAction SilentlyContinue
    if (-not $p) { throw "Open church_data.pbix first." }
    $pids = $p | Select-Object -ExpandProperty Id
    foreach ($l in (netstat -ano | Select-String "LISTENING")) {
        $a = $l.ToString().Trim() -split "\s+"
        if ($a.Count -lt 5) { continue }
        if ($pids -notcontains [int]$a[-1]) { continue }
        if ($a[1] -match "^(127\.0\.0\.1|\[::1\]):(\d+)$" -and (Test-PortListening -Port ([int]$Matches[2]))) {
            return [int]$Matches[2]
        }
    }
    throw "No live msmdsrv port."
}
function Find-Db { param([int]$Port)
    $c = New-Object System.Data.OleDb.OleDbConnection("Provider=MSOLAP;Data Source=localhost:$Port;")
    $c.Open()
    try { $s = $c.GetOleDbSchemaTable([System.Data.OleDb.OleDbSchemaGuid]::Catalogs, $null) } finally { $c.Close() }
    $s.Rows[0]["CATALOG_NAME"]
}

if ($Port -eq 0) { $Port = Find-Port }
if ([string]::IsNullOrWhiteSpace($DatabaseName)) { $DatabaseName = Find-Db -Port $Port }
Write-Host "Port: $Port | DB: $DatabaseName"

$teDir = Split-Path -Parent $TabularEditorExe
Add-Type -Path (Join-Path $teDir "Microsoft.AnalysisServices.Core.dll")
Add-Type -Path (Join-Path $teDir "Microsoft.AnalysisServices.Tabular.dll")

# Exact substring substitutions. These arose from the over-eager rewrite
# matching table names inside [measure] references.
$fixes = [ordered]@{
    "['Dim Churches' With 'Fact Sermons']" = '[Churches With Sermons]'
    "['Fact Sermons' with Bible Refs]"     = '[Sermons with Bible Refs]'
    "['Fact Sermons' with 'Fact Themes']"  = '[Sermons with Themes]'
}

$server = New-Object Microsoft.AnalysisServices.Tabular.Server
try {
    $server.Connect("Provider=MSOLAP;Data Source=localhost:$Port")
    $db = $server.Databases.FindByName($DatabaseName)
    if (-not $db) { throw "Database '$DatabaseName' not found." }
    $model = $db.Model

    $fixedCount = 0
    foreach ($t in $model.Tables) {
        foreach ($m in $t.Measures) {
            $expr = $m.Expression
            if ([string]::IsNullOrEmpty($expr)) { continue }
            $new = $expr
            foreach ($kv in $fixes.GetEnumerator()) {
                if ($new.Contains($kv.Key)) {
                    $new = $new.Replace($kv.Key, $kv.Value)
                }
            }
            if ($new -ne $expr) {
                $m.Expression = $new
                Write-Host "  fix  $($m.Name)"
                $fixedCount++
            }
        }
    }

    Write-Host ""
    Write-Host "Fixed $fixedCount measure(s)."
    if ($fixedCount -gt 0) {
        Write-Host "Saving..."
        $model.SaveChanges()
        Write-Host "Done."
    }
} finally {
    if ($server.Connected) { $server.Disconnect() }
}
