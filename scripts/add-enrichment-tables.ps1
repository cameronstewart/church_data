<#
.SYNOPSIS
    Add three enrichment tables to the live Power BI Desktop model and
    wire 1:1 relationships to the base tables. Metadata only — a refresh
    is needed afterwards to pull data from the (already-merged) tables in
    data/church_data.db.
#>

[CmdletBinding()]
param(
    [string]$TabularEditorExe = "D:\Program Files (x86)\Tabular Editor\TabularEditor.exe",
    [int]$Port = 0,
    [string]$DatabaseName = "",
    [switch]$Replace  # drop existing Enrich* tables first (to update schema)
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

$dbFile = "E:\CodeProjects\church_data\data\church_data.db"
$driver = "Driver={SQLite3 ODBC Driver};Database=$dbFile;"

function New-EnrichmentTable {
    param(
        [object]$Model,
        [string]$TableName,
        [string]$SqlQuery,
        [object[]]$Columns,   # each: @{ Name; SourceColumn; DataType; IsHidden=$false; DataCategory=$null }
        [string]$Description
    )

    if ($Model.Tables.ContainsName($TableName)) {
        Write-Host "  table '$TableName' already exists; skipping"
        return $Model.Tables[$TableName]
    }

    $tbl = New-Object Microsoft.AnalysisServices.Tabular.Table
    $tbl.Name = $TableName
    if ($Description) { $tbl.Description = $Description }

    $part = New-Object Microsoft.AnalysisServices.Tabular.Partition
    $part.Name = $TableName
    $part.Mode = [Microsoft.AnalysisServices.Tabular.ModeType]::Import
    $m = New-Object Microsoft.AnalysisServices.Tabular.MPartitionSource
    $m.Expression = @"
let
    Source = Odbc.Query("$driver", "$SqlQuery")
in
    Source
"@
    $part.Source = $m
    $tbl.Partitions.Add($part)

    foreach ($c in $Columns) {
        $col = New-Object Microsoft.AnalysisServices.Tabular.DataColumn
        $col.Name = $c.Name
        $col.SourceColumn = $c.SourceColumn
        switch ($c.DataType) {
            'string'   { $col.DataType = [Microsoft.AnalysisServices.Tabular.DataType]::String }
            'int64'    { $col.DataType = [Microsoft.AnalysisServices.Tabular.DataType]::Int64 }
            'double'   { $col.DataType = [Microsoft.AnalysisServices.Tabular.DataType]::Double }
            'boolean'  { $col.DataType = [Microsoft.AnalysisServices.Tabular.DataType]::Boolean }
            'dateTime' { $col.DataType = [Microsoft.AnalysisServices.Tabular.DataType]::DateTime }
            default    { $col.DataType = [Microsoft.AnalysisServices.Tabular.DataType]::String }
        }
        if ($c.IsHidden) { $col.IsHidden = $true }
        if ($c.DataCategory) { $col.DataCategory = $c.DataCategory }
        if ($c.SummarizeBy) { $col.SummarizeBy = [Microsoft.AnalysisServices.Tabular.AggregateFunction]::$($c.SummarizeBy) }
        $tbl.Columns.Add($col)
    }

    $Model.Tables.Add($tbl)
    Write-Host "  created '$TableName' with $($Columns.Count) columns"
    return $tbl
}

function New-OneToOneRelationship {
    param(
        [object]$Model,
        [string]$FromTable, [string]$FromColumn,
        [string]$ToTable, [string]$ToColumn
    )
    $exists = $false
    foreach ($r in $Model.Relationships) {
        if ($r.FromTable.Name -eq $FromTable -and $r.ToTable.Name -eq $ToTable) { $exists = $true; break }
    }
    if ($exists) {
        Write-Host "  relationship '$FromTable' -> '$ToTable' exists; skipping"
        return
    }
    $rel = New-Object Microsoft.AnalysisServices.Tabular.SingleColumnRelationship
    $rel.FromColumn = $Model.Tables[$FromTable].Columns[$FromColumn]
    $rel.ToColumn = $Model.Tables[$ToTable].Columns[$ToColumn]
    $rel.FromCardinality = [Microsoft.AnalysisServices.Tabular.RelationshipEndCardinality]::One
    $rel.ToCardinality   = [Microsoft.AnalysisServices.Tabular.RelationshipEndCardinality]::One
    $rel.CrossFilteringBehavior = [Microsoft.AnalysisServices.Tabular.CrossFilteringBehavior]::BothDirections
    $Model.Relationships.Add($rel)
    Write-Host "  wired $FromTable[$FromColumn] -> $ToTable[$ToColumn]"
}

$server = New-Object Microsoft.AnalysisServices.Tabular.Server
try {
    $server.Connect("Provider=MSOLAP;Data Source=localhost:$Port")
    $db = $server.Databases.FindByName($DatabaseName)
    if (-not $db) { throw "Database '$DatabaseName' not found." }
    $model = $db.Model

    if ($Replace) {
        Write-Host "Replace mode: removing existing enrichment tables and their relationships..."
        $toRemove = @('Enrich Sermons', 'Enrich Churches', 'Enrich Date', 'Dim Bible Book')

        # Drop relationships that touch any of these tables first.
        $relsToRemove = @()
        foreach ($r in $model.Relationships) {
            if ($toRemove -contains $r.FromTable.Name -or $toRemove -contains $r.ToTable.Name) {
                $relsToRemove += $r.Name
            }
        }
        foreach ($rn in $relsToRemove) {
            $model.Relationships.Remove($rn) | Out-Null
            Write-Host "  removed relationship $rn"
        }

        foreach ($n in $toRemove) {
            if ($model.Tables.ContainsName($n)) {
                $model.Tables.Remove($n) | Out-Null
                Write-Host "  removed table '$n'"
            }
        }
    }

    # --- Enrich Sermons ----------------------------------------------------
    $sermonsCols = @(
        @{ Name='SermonID';            SourceColumn='sermon_id';            DataType='int64';  IsHidden=$true; SummarizeBy='None' },
        @{ Name='ServiceTimeBand';     SourceColumn='service_time_band';    DataType='string' },
        @{ Name='LengthBand';          SourceColumn='length_band';          DataType='string' },
        @{ Name='PreacherGender';      SourceColumn='preacher_gender';      DataType='string' },
        @{ Name='Language';            SourceColumn='language';             DataType='string' },
        @{ Name='LanguageConfidence';  SourceColumn='language_confidence';  DataType='double'; SummarizeBy='Average' }
    )
    New-EnrichmentTable -Model $model -TableName 'Enrich Sermons' `
        -SqlQuery "SELECT sermon_id, service_time_band, length_band, preacher_gender, language, language_confidence FROM sermons_enrichment" `
        -Columns $sermonsCols -Description "Derived attributes for Fact Sermons (time-of-day, length band, preacher gender, language)" | Out-Null

    # --- Enrich Churches ---------------------------------------------------
    $churchesCols = @(
        @{ Name='ChurchID';          SourceColumn='church_id';            DataType='int64';   IsHidden=$true; SummarizeBy='None' },
        @{ Name='SizeTier';          SourceColumn='size_tier';            DataType='string' },
        @{ Name='PrimaryLanguage';   SourceColumn='primary_language';     DataType='string' },
        @{ Name='IsBilingual';       SourceColumn='is_bilingual';         DataType='boolean' },
        @{ Name='ABN';               SourceColumn='abn';                  DataType='string' },
        @{ Name='CharityLegalName';  SourceColumn='charity_legal_name';   DataType='string' },
        @{ Name='CharitySize';       SourceColumn='acnc_charity_size';    DataType='string' },
        @{ Name='RegistrationDate';  SourceColumn='registration_date';    DataType='string' },
        @{ Name='CharityTownCity';   SourceColumn='acnc_town_city';       DataType='string' },
        @{ Name='CharityState';      SourceColumn='acnc_state';           DataType='string' },
        @{ Name='CharityPostcode';   SourceColumn='acnc_postcode';        DataType='string' },
        @{ Name='CharityWebsite';    SourceColumn='acnc_website';         DataType='string'; DataCategory='WebUrl' },
        @{ Name='AdvancesReligion';  SourceColumn='advances_religion';    DataType='boolean' },
        @{ Name='ACNCMatchMethod';   SourceColumn='acnc_match_method';    DataType='string' },
        @{ Name='ACNCMatchScore';    SourceColumn='acnc_match_score';     DataType='double'; SummarizeBy='None' }
    )
    $churchSql = "SELECT church_id, size_tier, primary_language, is_bilingual, abn, charity_legal_name, acnc_charity_size, registration_date, acnc_town_city, acnc_state, acnc_postcode, acnc_website, advances_religion, acnc_match_method, acnc_match_score FROM churches_enrichment"
    New-EnrichmentTable -Model $model -TableName 'Enrich Churches' `
        -SqlQuery $churchSql `
        -Columns $churchesCols -Description "Derived church attributes (size, language mix) + ACNC charity register match" | Out-Null

    # --- Enrich Date -------------------------------------------------------
    $dateCols = @(
        @{ Name='Date';             SourceColumn='date';              DataType='dateTime'; IsHidden=$true },
        @{ Name='LiturgicalSeason'; SourceColumn='liturgical_season'; DataType='string' },
        @{ Name='IsPublicHoliday';  SourceColumn='is_public_holiday'; DataType='boolean' },
        @{ Name='HolidayName';      SourceColumn='holiday_name';      DataType='string' }
    )
    New-EnrichmentTable -Model $model -TableName 'Enrich Date' `
        -SqlQuery "SELECT date, liturgical_season, is_public_holiday, holiday_name FROM dim_date_enriched" `
        -Columns $dateCols -Description "Date enrichment (liturgical season, AU public holidays)" | Out-Null

    # --- Dim Bible Book (one-to-many onto Fact Bible References) ----------
    $bibleCols = @(
        @{ Name='Book';               SourceColumn='book';               DataType='string' },
        @{ Name='Abbreviation';       SourceColumn='abbreviation';       DataType='string' },
        @{ Name='Testament';          SourceColumn='testament';          DataType='string' },
        @{ Name='CanonicalOrder';     SourceColumn='canonical_order';    DataType='int64';  SummarizeBy='None' },
        @{ Name='Genre';              SourceColumn='genre';              DataType='string' },
        @{ Name='ChapterCount';       SourceColumn='chapter_count';      DataType='int64';  SummarizeBy='Sum' },
        @{ Name='LanguageOfOrigin';   SourceColumn='language_of_origin'; DataType='string' },
        @{ Name='TraditionalAuthor';  SourceColumn='traditional_author'; DataType='string' },
        @{ Name='AliasOf';            SourceColumn='alias_of';           DataType='string' }
    )
    New-EnrichmentTable -Model $model -TableName 'Dim Bible Book' `
        -SqlQuery "SELECT book, abbreviation, testament, canonical_order, genre, chapter_count, language_of_origin, traditional_author, alias_of FROM dim_bible_book" `
        -Columns $bibleCols -Description "Bible book metadata: testament, canonical order, genre, chapter count, language of origin, traditional author" | Out-Null

    # --- Relationships -----------------------------------------------------
    New-OneToOneRelationship -Model $model -FromTable 'Enrich Sermons'  -FromColumn 'SermonID' -ToTable 'Fact Sermons'  -ToColumn 'SermonID'
    New-OneToOneRelationship -Model $model -FromTable 'Enrich Churches' -FromColumn 'ChurchID' -ToTable 'Dim Churches'  -ToColumn 'ChurchID'
    New-OneToOneRelationship -Model $model -FromTable 'Enrich Date'     -FromColumn 'Date'     -ToTable 'Dim Date'       -ToColumn 'Date'

    # Dim Bible Book -> Fact Bible References[Book] (one-to-many)
    function New-OneToManyRelationship {
        param([object]$Model, [string]$FromTable, [string]$FromColumn, [string]$ToTable, [string]$ToColumn)
        foreach ($r in $Model.Relationships) {
            if ($r.FromTable.Name -eq $FromTable -and $r.ToTable.Name -eq $ToTable) {
                Write-Host "  relationship '$FromTable' -> '$ToTable' exists; skipping"
                return
            }
        }
        $rel = New-Object Microsoft.AnalysisServices.Tabular.SingleColumnRelationship
        $rel.FromColumn = $Model.Tables[$FromTable].Columns[$FromColumn]
        $rel.ToColumn = $Model.Tables[$ToTable].Columns[$ToColumn]
        $rel.FromCardinality = [Microsoft.AnalysisServices.Tabular.RelationshipEndCardinality]::Many
        $rel.ToCardinality   = [Microsoft.AnalysisServices.Tabular.RelationshipEndCardinality]::One
        $rel.CrossFilteringBehavior = [Microsoft.AnalysisServices.Tabular.CrossFilteringBehavior]::OneDirection
        $Model.Relationships.Add($rel)
        Write-Host "  wired $FromTable[$FromColumn] (many) -> $ToTable[$ToColumn] (one)"
    }
    New-OneToManyRelationship -Model $model -FromTable 'Fact Bible References' -FromColumn 'Book' -ToTable 'Dim Bible Book' -ToColumn 'Book'

    Write-Host ""
    Write-Host "Saving..."
    $model.SaveChanges()
    Write-Host "Done. Open PBI Desktop and click Refresh to load enrichment data."
} finally {
    if ($server.Connected) { $server.Disconnect() }
}
