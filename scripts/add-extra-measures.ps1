<#
.SYNOPSIS
    Add the 9 TMDL-sourced measures that never made it to the live model,
    placing all of them on the '_Measures' home table.

.DESCRIPTION
    Uses TOM (via the DLLs bundled with Tabular Editor 2) to add measures
    directly to the already-existing '_Measures' calculated table. Skips
    any measure that already exists anywhere in the model.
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
        if ($iar.AsyncWaitHandle.WaitOne(500)) { $client.EndConnect($iar); return $true }
        return $false
    } catch { return $false } finally { $client.Close() }
}

function Find-PbiWorkspacePort {
    $msmdsrv = Get-Process -Name "msmdsrv" -ErrorAction SilentlyContinue
    if (-not $msmdsrv) { throw "No msmdsrv.exe found. Open church_data.pbix first." }
    $pids = $msmdsrv | Select-Object -ExpandProperty Id
    foreach ($line in (netstat -ano | Select-String -Pattern "LISTENING")) {
        $parts = $line.ToString().Trim() -split "\s+"
        if ($parts.Count -lt 5) { continue }
        $linePid = [int]$parts[-1]
        if ($pids -notcontains $linePid) { continue }
        if ($parts[1] -match "^(127\.0\.0\.1|\[::1\]):(\d+)$") {
            $port = [int]$Matches[2]
            if (Test-PortListening -Port $port) { return $port }
        }
    }
    throw "Could not resolve msmdsrv.exe port via netstat."
}

function Get-FirstDatabaseName {
    param([int]$Port)
    $conn = New-Object System.Data.OleDb.OleDbConnection("Provider=MSOLAP;Data Source=localhost:$Port;")
    $conn.Open()
    try { $schema = $conn.GetOleDbSchemaTable([System.Data.OleDb.OleDbSchemaGuid]::Catalogs, $null) }
    finally { $conn.Close() }
    if ($schema.Rows.Count -eq 0) { throw "No databases on localhost:$Port" }
    $schema.Rows[0]["CATALOG_NAME"]
}

$measuresToAdd = @(
    @{
        Name = 'Sermons Last 90 Days'
        Expression = 'CALCULATE ( [Sermon Count], DATESINPERIOD ( DimDate[Date], MAX ( DimDate[Date] ), -90, DAY ) )'
        FormatString = '#,0'
        DisplayFolder = 'Sermons\Time Intelligence'
        Description = 'Sermon count over the trailing 90 days; matches the window used by the dashboard''s "Top themes" panel.'
    },
    @{
        Name = 'Sermons per Preacher'
        Expression = 'DIVIDE ( [Sermon Count], [Distinct Preachers] )'
        FormatString = '#,0.0'
        DisplayFolder = 'Sermons\Counts'
        Description = 'Average sermons per preacher in the current filter context.'
    },
    @{
        Name = 'Top Preacher'
        Expression = @'
VAR _ranked =
    TOPN (
        1,
        SUMMARIZE ( Sermons, Sermons[Preacher], "Hits", [Sermon Count] ),
        [Hits], DESC
    )
RETURN
    CONCATENATEX ( _ranked, Sermons[Preacher], ", " )
'@
        FormatString = ''
        DisplayFolder = 'Sermons\Rankings'
        Description = 'Preacher with the highest sermon count in the current filter context.'
    },
    @{
        Name = 'Days Since Latest Sermon'
        Expression = @'
VAR _latest = MAX ( Sermons[SermonDate] )
VAR _today = MAX ( DimDate[Date] )
RETURN
    IF ( ISBLANK ( _latest ), BLANK (), DATEDIFF ( _latest, _today, DAY ) )
'@
        FormatString = '#,0'
        DisplayFolder = 'Sermons\Dates'
        Description = 'Days since the most recent sermon in the current filter context. Use against a Church row context to flag dormant churches.'
    },
    @{
        Name = '% Sermons with Bible Refs'
        Expression = 'DIVIDE ( [Sermons with Bible Refs], [Sermon Count] )'
        FormatString = '0.0%'
        DisplayFolder = 'Sermons\Quality'
        Description = 'Share of sermons that have at least one Bible reference extracted. Data-quality KPI.'
    },
    @{
        Name = '% Sermons with Themes'
        Expression = 'DIVIDE ( [Sermons with Themes], [Sermon Count] )'
        FormatString = '0.0%'
        DisplayFolder = 'Sermons\Quality'
        Description = 'Share of sermons that have at least one theme tagged. Data-quality KPI.'
    },
    @{
        Name = 'Verse Reference Count'
        Expression = @'
SUMX (
    BibleReferences,
    VAR _start = BibleReferences[VerseStart]
    VAR _end = COALESCE ( BibleReferences[VerseEnd], _start )
    RETURN
        IF ( ISBLANK ( _start ), 1, _end - _start + 1 )
)
'@
        FormatString = '#,0'
        DisplayFolder = 'Bible\Counts'
        Description = 'Sum of verses cited (uses VerseEnd - VerseStart + 1, treating blanks as a single verse).'
    },
    @{
        Name = 'Most Cited Passage'
        Expression = @'
VAR _ranked =
    TOPN (
        1,
        SUMMARIZE ( BibleReferences, BibleReferences[Book], BibleReferences[Chapter], "Refs", [Bible Reference Count] ),
        [Refs], DESC
    )
RETURN
    CONCATENATEX ( _ranked, BibleReferences[Book] & " " & FORMAT ( BibleReferences[Chapter], "0" ), ", " )
'@
        FormatString = ''
        DisplayFolder = 'Bible\Rankings'
        Description = 'Book + Chapter with the highest reference count in the current filter context.'
    },
    @{
        Name = 'Theme Weighted Score'
        Expression = 'SUM ( Themes[Confidence] )'
        FormatString = '#,0.00'
        DisplayFolder = 'Themes\Quality'
        Description = 'Confidence-weighted theme tally; matches the dashboard''s "top themes" ranking which sums confidence rather than counting rows.'
    }
)

if ($Port -eq 0) { $Port = Find-PbiWorkspacePort }
Write-Host "Using port: $Port"
if ([string]::IsNullOrWhiteSpace($DatabaseName)) { $DatabaseName = Get-FirstDatabaseName -Port $Port }
Write-Host "Target database: $DatabaseName"

$teDir = Split-Path -Parent $TabularEditorExe
Add-Type -Path (Join-Path $teDir "Microsoft.AnalysisServices.Core.dll")
Add-Type -Path (Join-Path $teDir "Microsoft.AnalysisServices.Tabular.dll")

$server = New-Object Microsoft.AnalysisServices.Tabular.Server
try {
    $server.Connect("Provider=MSOLAP;Data Source=localhost:$Port")
    $db = $server.Databases.FindByName($DatabaseName)
    if (-not $db) { throw "Database '$DatabaseName' not found." }
    $model = $db.Model

    if (-not $model.Tables.ContainsName($MeasuresTableName)) {
        throw "'$MeasuresTableName' table not found. Run reorganise-measures.ps1 first."
    }
    $measuresTable = $model.Tables[$MeasuresTableName]

    # Build a set of all existing measure names (case-insensitive).
    $existing = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($t in $model.Tables) {
        foreach ($m in $t.Measures) { [void]$existing.Add($m.Name) }
    }

    $added = 0
    $skipped = 0
    foreach ($def in $measuresToAdd) {
        if ($existing.Contains($def.Name)) {
            Write-Host "  skip '$($def.Name)' (already exists)"
            $skipped++
            continue
        }
        $m = New-Object Microsoft.AnalysisServices.Tabular.Measure
        $m.Name = $def.Name
        $m.Expression = $def.Expression
        if ($def.FormatString) { $m.FormatString = $def.FormatString }
        if ($def.DisplayFolder) { $m.DisplayFolder = $def.DisplayFolder }
        if ($def.Description) { $m.Description = $def.Description }
        $measuresTable.Measures.Add($m)
        Write-Host "  add  '$($def.Name)' -> $($def.DisplayFolder)"
        $added++
    }

    Write-Host ""
    Write-Host "Added: $added, skipped: $skipped"
    if ($added -gt 0) {
        Write-Host "Saving..."
        $model.SaveChanges()
        Write-Host "Done."
    } else {
        Write-Host "Nothing to save."
    }
} finally {
    if ($server.Connected) { $server.Disconnect() }
}
