<#
.SYNOPSIS
    Move all measures in the live Power BI Desktop model into a single
    '_Measures' home table, without touching partition data.

.DESCRIPTION
    Uses the TOM (Tabular Object Model) assemblies bundled with Tabular
    Editor to connect to the running Power BI Desktop instance and:
      - Create a calculated '_Measures' table (ROW("_", "")) if absent.
      - Hide the table's placeholder column.
      - Reassign every measure outside '_Measures' to the new home table.
      - Prefix each measure's displayFolder with a domain name derived
        from the measure's prior home table (e.g. "Counts" ->
        "Sermons\Counts") so the field list stays discoverable.

    This is a metadata-only change: no partition is reprocessed, no data
    is re-parsed, so the PublishedAt tz-suffix issue never surfaces.
#>

[CmdletBinding()]
param(
    [string]$TabularEditorExe = "D:\Program Files (x86)\Tabular Editor\TabularEditor.exe",
    [int]$Port = 0,
    [string]$DatabaseName = "",
    [string]$MeasuresTableName = "_Measures"
)

$ErrorActionPreference = "Stop"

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
        if ($localAddr -match "^(127\.0\.0\.1|\[::1\]):(\d+)$") {
            $port = [int]$Matches[2]
            if (Test-PortListening -Port $port) { return $port }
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
    if ($schema.Rows.Count -eq 0) { throw "No databases on localhost:$Port" }
    $schema.Rows[0]["CATALOG_NAME"]
}

# Map original table name -> displayFolder domain prefix
$DomainMap = @{
    "Churches"        = "Churches"
    "Sermons"         = "Sermons"
    "BibleReferences" = "Bible"
    "Themes"          = "Themes"
    "FeedIngestLog"   = "Feeds"
    "IngestionRuns"   = "Runs"
}

if ($Port -eq 0) {
    Write-Host "Auto-detecting Power BI Desktop Analysis Services port..."
    $Port = Find-PbiWorkspacePort
}
Write-Host "Using port: $Port"

if ([string]::IsNullOrWhiteSpace($DatabaseName)) {
    $DatabaseName = Get-FirstDatabaseName -Port $Port
}
Write-Host "Target database: $DatabaseName"

$teDir = Split-Path -Parent $TabularEditorExe
Add-Type -Path (Join-Path $teDir "Microsoft.AnalysisServices.Core.dll")
Add-Type -Path (Join-Path $teDir "Microsoft.AnalysisServices.Tabular.dll")

$server = New-Object Microsoft.AnalysisServices.Tabular.Server
try {
    $server.Connect("Provider=MSOLAP;Data Source=localhost:$Port")
    $db = $server.Databases.FindByName($DatabaseName)
    if (-not $db) { throw "Database '$DatabaseName' not found on server." }
    $model = $db.Model

    if ($model.Tables.ContainsName($MeasuresTableName)) {
        $measuresTable = $model.Tables[$MeasuresTableName]
    } else {
        $measuresTable = $null
    }
    if (-not $measuresTable) {
        Write-Host "Creating '$MeasuresTableName' calculated table..."
        $measuresTable = New-Object Microsoft.AnalysisServices.Tabular.Table
        $measuresTable.Name = $MeasuresTableName

        $col = New-Object Microsoft.AnalysisServices.Tabular.CalculatedTableColumn
        $col.Name = "_"
        $col.DataType = [Microsoft.AnalysisServices.Tabular.DataType]::String
        $col.IsHidden = $true
        $col.SourceColumn = "[_]"
        $measuresTable.Columns.Add($col)

        $partition = New-Object Microsoft.AnalysisServices.Tabular.Partition
        $partition.Name = $MeasuresTableName
        $partition.Mode = [Microsoft.AnalysisServices.Tabular.ModeType]::Import
        $source = New-Object Microsoft.AnalysisServices.Tabular.CalculatedPartitionSource
        $source.Expression = 'ROW("_", "")'
        $partition.Source = $source
        $measuresTable.Partitions.Add($partition)

        $model.Tables.Add($measuresTable)
    } else {
        Write-Host "'$MeasuresTableName' table already exists, reusing."
    }

    $moved = 0
    $reFolderOnly = 0
    # Snapshot measures since we mutate during iteration
    $allMeasures = @()
    foreach ($t in $model.Tables) {
        foreach ($m in $t.Measures) { $allMeasures += [pscustomobject]@{ Measure = $m; SourceTableName = $t.Name } }
    }

    foreach ($entry in $allMeasures) {
        $m = $entry.Measure
        $srcName = $entry.SourceTableName

        if ($srcName -eq $MeasuresTableName) { continue }

        $domain = $DomainMap[$srcName]
        if (-not $domain) { $domain = $srcName }

        $existingFolder = if ([string]::IsNullOrEmpty($m.DisplayFolder)) { "" } else { $m.DisplayFolder }
        $newFolder = if ([string]::IsNullOrEmpty($existingFolder)) { $domain } else { "$domain\$existingFolder" }

        # Clone the measure onto the Measures table, then delete original.
        # Direct Table reassignment isn't supported by TOM; clone-and-delete is.
        $clone = $m.Clone()
        $clone.DisplayFolder = $newFolder
        $measuresTable.Measures.Add($clone)
        $srcTable = $model.Tables[$srcName]
        $srcTable.Measures.Remove($m.Name) | Out-Null
        $moved++
    }

    Write-Host "Measures moved: $moved"
    Write-Host "Saving changes..."
    $model.SaveChanges()
    Write-Host "Done. Open Power BI Desktop and refresh the Fields pane to see '_Measures'."
} finally {
    if ($server.Connected) { $server.Disconnect() }
}
