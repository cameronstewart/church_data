<#
.SYNOPSIS
    Deploy and/or refresh the church_data TMDL model against the running
    Power BI Desktop instance, using Tabular Editor 2 CLI (deploy) and
    the TOM assemblies it ships with (refresh via TMSL).

.DESCRIPTION
    Auto-detects the msmdsrv.exe port that Power BI Desktop spawns for the
    open .pbix, resolves the target database name, and:
      - Deploys the TMDL folder (metadata + partitions + connections,
        overwrite) via TabularEditor.exe, unless -RefreshOnly is set.
      - Runs a full TMSL refresh against the target database, if -Refresh
        or -RefreshOnly is set. Refresh requires the SQLite3 ODBC Driver
        (64-bit) on Windows for the partitions defined in powerbi/tmdl.

.PARAMETER TmdlPath
    Path to the TMDL folder. Defaults to repo's powerbi/tmdl.

.PARAMETER TabularEditorExe
    Full path to TabularEditor.exe (v2).

.PARAMETER Port
    Override the auto-detected Analysis Services port.

.PARAMETER DatabaseName
    Override the auto-detected target database name.

.PARAMETER Refresh
    After deploying, run a Full refresh against the target database.

.PARAMETER RefreshOnly
    Skip deploy; run a Full refresh only.

.EXAMPLE
    PS> .\deploy-model.ps1
    Deploy metadata only.

.EXAMPLE
    PS> .\deploy-model.ps1 -Refresh
    Deploy then refresh data.

.EXAMPLE
    PS> .\deploy-model.ps1 -RefreshOnly
    Refresh data without redeploying metadata.
#>

[CmdletBinding()]
param(
    [string]$TmdlPath = "",
    [string]$TabularEditorExe = "D:\Program Files (x86)\Tabular Editor\TabularEditor.exe",
    [int]$Port = 0,
    [string]$DatabaseName = "",
    [switch]$Refresh,
    [switch]$RefreshOnly
)

$ErrorActionPreference = "Stop"

if ([string]::IsNullOrWhiteSpace($TmdlPath)) {
    $scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
    $TmdlPath = (Resolve-Path (Join-Path $scriptDir "..\powerbi\tmdl")).Path
}

function Test-PortListening {
    param([int]$Port)
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $client.BeginConnect("127.0.0.1", $Port, $null, $null)
        if ($iar.AsyncWaitHandle.WaitOne(500)) {
            $client.EndConnect($iar)
            return $true
        }
        return $false
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

function Find-PbiWorkspacePort {
    # Find the running msmdsrv.exe process(es) that PBI Desktop spawns,
    # then read its listening TCP port from netstat.
    $msmdsrv = Get-Process -Name "msmdsrv" -ErrorAction SilentlyContinue
    if (-not $msmdsrv) {
        throw "No msmdsrv.exe process found. Open church_data.pbix in Power BI Desktop first."
    }

    $pids = $msmdsrv | Select-Object -ExpandProperty Id
    $netstat = netstat -ano | Select-String -Pattern "LISTENING"

    foreach ($line in $netstat) {
        $parts = $line.ToString().Trim() -split "\s+"
        if ($parts.Count -lt 5) { continue }
        $localAddr = $parts[1]
        $linePid = [int]$parts[-1]
        if ($pids -notcontains $linePid) { continue }
        # Prefer 127.0.0.1 bindings (PBI Desktop binds loopback only)
        if ($localAddr -match "^(127\.0\.0\.1|\[::1\]):(\d+)$") {
            $port = [int]$Matches[2]
            if (Test-PortListening -Port $port) {
                return $port
            }
        }
    }

    throw "Could not resolve msmdsrv.exe listening port via netstat."
}

function Get-FirstDatabaseName {
    param([int]$Port)

    $conn = New-Object System.Data.OleDb.OleDbConnection("Provider=MSOLAP;Data Source=localhost:$Port;")
    $conn.Open()
    try {
        $schema = $conn.GetOleDbSchemaTable([System.Data.OleDb.OleDbSchemaGuid]::Catalogs, $null)
    } finally {
        $conn.Close()
    }
    if ($schema.Rows.Count -eq 0) {
        throw "No databases found on localhost:$Port"
    }
    $schema.Rows[0]["CATALOG_NAME"]
}

function Invoke-ModelRefresh {
    param(
        [int]$Port,
        [string]$DatabaseName,
        [string]$TabularEditorExe
    )

    # Load TOM from the Tabular Editor install folder (it ships AMO/TOM).
    $teDir = Split-Path -Parent $TabularEditorExe
    $tomDll = Join-Path $teDir "Microsoft.AnalysisServices.Tabular.dll"
    if (-not (Test-Path $tomDll)) {
        throw "TOM assembly not found at $tomDll"
    }
    # Dependencies loaded lazily by CLR once the directory is probed.
    Add-Type -Path (Join-Path $teDir "Microsoft.AnalysisServices.Core.dll")
    Add-Type -Path $tomDll

    $server = New-Object Microsoft.AnalysisServices.Tabular.Server
    try {
        $server.Connect("Provider=MSOLAP;Data Source=localhost:$Port")
        $tmsl = @"
{
  "refresh": {
    "type": "full",
    "objects": [ { "database": "$DatabaseName" } ]
  }
}
"@
        Write-Host "Submitting TMSL refresh (type=full) for database '$DatabaseName'..."
        $result = $server.Execute($tmsl)

        $hasError = $false
        foreach ($xr in $result) {
            foreach ($m in $xr.Messages) {
                $line = "  [{0}] {1}" -f $m.GetType().Name, $m.Description
                if ($m -is [Microsoft.AnalysisServices.XmlaError]) {
                    Write-Host $line -ForegroundColor Red
                    $hasError = $true
                } else {
                    Write-Host $line -ForegroundColor Yellow
                }
            }
        }
        if ($hasError) {
            throw "Refresh reported errors (see above)."
        }
        Write-Host "Refresh complete."
    } finally {
        if ($server.Connected) { $server.Disconnect() }
    }
}

if ($Port -eq 0) {
    Write-Host "Auto-detecting Power BI Desktop Analysis Services port..."
    $Port = Find-PbiWorkspacePort
}
Write-Host "Using port: $Port"

if ([string]::IsNullOrWhiteSpace($DatabaseName)) {
    Write-Host "Auto-detecting target database name..."
    $DatabaseName = Get-FirstDatabaseName -Port $Port
}
Write-Host "Target database: $DatabaseName"

if (-not (Test-Path $TabularEditorExe)) {
    throw "TabularEditor.exe not found at $TabularEditorExe"
}
if (-not (Test-Path $TmdlPath)) {
    throw "TMDL folder not found at $TmdlPath"
}

$connStr = "Provider=MSOLAP;Data Source=localhost:$Port"

if (-not $RefreshOnly) {
    Write-Host ""
    Write-Host "Deploying TMDL:"
    Write-Host "  From: $TmdlPath"
    Write-Host "  To:   $connStr / $DatabaseName"
    Write-Host ""

    # TE2 CLI flags:
    #   -D  <conn> <db>  deploy
    #   -O               overwrite (replace existing database content)
    #   -P               deploy partitions
    #   -C               deploy connections
    #   -V               verbose
    & $TabularEditorExe $TmdlPath -D $connStr $DatabaseName -O -P -C -V

    if ($LASTEXITCODE -ne 0) {
        throw "Tabular Editor deploy exited with code $LASTEXITCODE"
    }

    Write-Host "Deploy complete."
}

if ($Refresh -or $RefreshOnly) {
    Write-Host ""
    Invoke-ModelRefresh -Port $Port -DatabaseName $DatabaseName -TabularEditorExe $TabularEditorExe
}

if (-not ($Refresh -or $RefreshOnly)) {
    Write-Host ""
    Write-Host "Skip refresh. Use -Refresh to refresh after deploy, or -RefreshOnly to refresh without redeploying."
}
