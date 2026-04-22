<#
.SYNOPSIS
    Add a 'Dim Bible Book' calculated table (DAX DATATABLE) to the live
    Power BI Desktop model, with a one-to-many relationship to
    'Fact Bible References'[Book]. Fully self-contained - no ODBC, no
    refresh - the 67 rows live inside the model.

.DESCRIPTION
    Reads the DAX expression produced by scripts/generate_bible_dax.py
    (data/seeds/dim_bible_book.dax) and sets it as the calculated-table
    partition source for 'Dim Bible Book'.
#>

[CmdletBinding()]
param(
    [string]$TabularEditorExe = "D:\Program Files (x86)\Tabular Editor\TabularEditor.exe",
    [int]$Port = 0,
    [string]$DatabaseName = "",
    [string]$DaxFile = "",
    [switch]$Replace
)

$ErrorActionPreference = "Stop"

if ([string]::IsNullOrWhiteSpace($DaxFile)) {
    $scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
    $DaxFile = (Resolve-Path (Join-Path $scriptDir "..\data\seeds\dim_bible_book.dax")).Path
}
if (-not (Test-Path $DaxFile)) {
    throw "DAX file not found at $DaxFile. Run: uv run python scripts/generate_bible_dax.py > data/seeds/dim_bible_book.dax"
}

function Test-PortListening { param([int]$Port)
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

$daxExpr = Get-Content -Raw -LiteralPath $DaxFile
Write-Host "loaded DAX expression ($($daxExpr.Length) chars)"

$server = New-Object Microsoft.AnalysisServices.Tabular.Server
try {
    $server.Connect("Provider=MSOLAP;Data Source=localhost:$Port")
    $db = $server.Databases.FindByName($DatabaseName)
    if (-not $db) { throw "Database '$DatabaseName' not found." }
    $model = $db.Model

    $tableName = 'Dim Bible Book'

    if ($Replace -or $model.Tables.ContainsName($tableName)) {
        # Drop any existing relationship referencing the table first
        $relsToRemove = @()
        foreach ($r in $model.Relationships) {
            if ($r.FromTable.Name -eq $tableName -or $r.ToTable.Name -eq $tableName) {
                $relsToRemove += $r.Name
            }
        }
        foreach ($rn in $relsToRemove) {
            $model.Relationships.Remove($rn) | Out-Null
            Write-Host "  removed relationship $rn"
        }
        if ($model.Tables.ContainsName($tableName)) {
            $model.Tables.Remove($tableName) | Out-Null
            Write-Host "  removed existing '$tableName'"
        }
    }

    $tbl = New-Object Microsoft.AnalysisServices.Tabular.Table
    $tbl.Name = $tableName
    $tbl.Description = "Bible book metadata: testament, canonical order, genre, chapter count, language of origin, traditional author"

    # Calculated-table partition (computed from DAX at model-load time)
    $part = New-Object Microsoft.AnalysisServices.Tabular.Partition
    $part.Name = $tableName
    $part.Mode = [Microsoft.AnalysisServices.Tabular.ModeType]::Import
    $src = New-Object Microsoft.AnalysisServices.Tabular.CalculatedPartitionSource
    $src.Expression = $daxExpr
    $part.Source = $src
    $tbl.Partitions.Add($part)

    # Columns (SourceColumn references the DATATABLE column name verbatim)
    $colDefs = @(
        @{ Name='Book';               SourceColumn='[Book]';               DataType='String' },
        @{ Name='Abbreviation';       SourceColumn='[Abbreviation]';       DataType='String' },
        @{ Name='Testament';          SourceColumn='[Testament]';          DataType='String' },
        @{ Name='CanonicalOrder';     SourceColumn='[CanonicalOrder]';     DataType='Int64';  SummarizeBy='None' },
        @{ Name='Genre';              SourceColumn='[Genre]';              DataType='String' },
        @{ Name='ChapterCount';       SourceColumn='[ChapterCount]';       DataType='Int64';  SummarizeBy='Sum' },
        @{ Name='LanguageOfOrigin';   SourceColumn='[LanguageOfOrigin]';   DataType='String' },
        @{ Name='TraditionalAuthor';  SourceColumn='[TraditionalAuthor]';  DataType='String' },
        @{ Name='AliasOf';            SourceColumn='[AliasOf]';            DataType='String' }
    )
    foreach ($c in $colDefs) {
        $col = New-Object Microsoft.AnalysisServices.Tabular.CalculatedTableColumn
        $col.Name = $c.Name
        $col.SourceColumn = $c.SourceColumn
        $col.DataType = [Microsoft.AnalysisServices.Tabular.DataType]::$($c.DataType)
        if ($c.SummarizeBy) { $col.SummarizeBy = [Microsoft.AnalysisServices.Tabular.AggregateFunction]::$($c.SummarizeBy) }
        $tbl.Columns.Add($col)
    }

    # Sort Book by CanonicalOrder so visuals display books in Bible order
    $tbl.Columns['Book'].SortByColumn = $tbl.Columns['CanonicalOrder']

    $model.Tables.Add($tbl)
    Write-Host "  created '$tableName' with $($colDefs.Count) columns"

    # Relationship: Fact Bible References[Book] (many) -> Dim Bible Book[Book] (one)
    $rel = New-Object Microsoft.AnalysisServices.Tabular.SingleColumnRelationship
    $rel.FromColumn = $model.Tables['Fact Bible References'].Columns['Book']
    $rel.ToColumn = $model.Tables[$tableName].Columns['Book']
    $rel.FromCardinality = [Microsoft.AnalysisServices.Tabular.RelationshipEndCardinality]::Many
    $rel.ToCardinality = [Microsoft.AnalysisServices.Tabular.RelationshipEndCardinality]::One
    $rel.CrossFilteringBehavior = [Microsoft.AnalysisServices.Tabular.CrossFilteringBehavior]::OneDirection
    $model.Relationships.Add($rel)
    Write-Host "  wired Fact Bible References[Book] -> Dim Bible Book[Book]"

    Write-Host ""
    Write-Host "Saving..."
    $model.SaveChanges()
    Write-Host "Done. 'Dim Bible Book' populated from embedded DAX; no refresh needed."
} finally {
    if ($server.Connected) { $server.Disconnect() }
}
