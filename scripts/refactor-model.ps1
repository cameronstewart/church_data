<#
.SYNOPSIS
    One-shot metadata refactor of the live Power BI Desktop model.

.DESCRIPTION
    Stages (all committed in a single TOM SaveChanges transaction):
      1. Rename the 8 data tables with Dim/Fact prefixes.
      2. Rewrite every measure's DAX expression to use the new table names.
      3. Drop 7 Sermons time-intelligence measures that are now served by
         the Time Intelligence calculation group.
      4. Create a "Time Intelligence" calculation group with 8 items.
      5. Create a "_Metric" field parameter (measure selector).
      6. Create a "_Dim Pivot" field parameter (column selector).

    No partition is processed; no data is touched.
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

function Rewrite-Dax {
    param([string]$Expression, [hashtable]$NameMap)
    if ([string]::IsNullOrEmpty($Expression)) { return $Expression }
    # Split on [measure/column refs] and "string literals" so we only
    # rewrite table names in the free DAX between them.
    $parts = [regex]::Split($Expression, '(\[[^\]]*\]|"[^"]*")')
    for ($i = 0; $i -lt $parts.Count; $i++) {
        $seg = $parts[$i]
        if ($seg.StartsWith('[') -or $seg.StartsWith('"')) { continue }
        foreach ($kv in $NameMap.GetEnumerator()) {
            $old = [regex]::Escape($kv.Key)
            $new = $kv.Value
            $seg = [regex]::Replace($seg, "'$old'", "'$new'")
            $seg = [regex]::Replace($seg, "(?<![\w'])$old(?![\w'])", "'$new'")
        }
        $parts[$i] = $seg
    }
    return ($parts -join '')
}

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

    # --- STAGE 1 & 2: Rename tables + rewrite measure DAX -----------------
    $renames = [ordered]@{
        'Churches'        = 'Dim Churches'
        'DimDate'         = 'Dim Date'
        'FeedCandidates'  = 'Dim Feed Candidates'
        'Sermons'         = 'Fact Sermons'
        'BibleReferences' = 'Fact Bible References'
        'Themes'          = 'Fact Themes'
        'IngestionRuns'   = 'Fact Ingestion Runs'
        'FeedIngestLog'   = 'Fact Feed Ingest Log'
    }

    Write-Host ""
    Write-Host "Stage 1/2: Renaming tables + rewriting measure DAX..."
    foreach ($kv in $renames.GetEnumerator()) {
        if ($model.Tables.ContainsName($kv.Key)) {
            $model.Tables[$kv.Key].Name = $kv.Value
            Write-Host "  rename  $($kv.Key) -> $($kv.Value)"
        }
    }
    foreach ($t in $model.Tables) {
        foreach ($m in $t.Measures) {
            $new = Rewrite-Dax -Expression $m.Expression -NameMap $renames
            if ($new -ne $m.Expression) { $m.Expression = $new }
        }
    }

    # --- STAGE 3: Drop redundant Sermons time measures --------------------
    Write-Host ""
    Write-Host "Stage 3: Dropping redundant Sermons time measures..."
    $dropList = @(
        'Sermons YTD','Sermons PY','Sermons YoY','Sermons YoY %',
        'Sermons Trailing 12M','Sermons Last 30 Days','Sermons Last 90 Days'
    )
    $mt = $model.Tables['_Measures']
    foreach ($n in $dropList) {
        if ($mt.Measures.ContainsName($n)) {
            $mt.Measures.Remove($n) | Out-Null
            Write-Host "  drop    $n"
        }
    }

    # --- STAGE 4: Create Time Intelligence calc group ---------------------
    Write-Host ""
    Write-Host "Stage 4: Creating 'Time Intelligence' calculation group..."
    # Calc groups require implicit measures to be disabled model-wide.
    if (-not $model.DiscourageImplicitMeasures) {
        $model.DiscourageImplicitMeasures = $true
        Write-Host "  set Model.DiscourageImplicitMeasures = true"
    }
    if (-not $model.Tables.ContainsName('Time Intelligence')) {
        $cgTable = New-Object Microsoft.AnalysisServices.Tabular.Table
        $cgTable.Name = 'Time Intelligence'

        $cg = New-Object Microsoft.AnalysisServices.Tabular.CalculationGroup
        $cgTable.CalculationGroup = $cg

        $col = New-Object Microsoft.AnalysisServices.Tabular.DataColumn
        $col.Name = 'Time Period'
        $col.DataType = [Microsoft.AnalysisServices.Tabular.DataType]::String
        $col.SourceColumn = 'Name'
        $cgTable.Columns.Add($col)

        $part = New-Object Microsoft.AnalysisServices.Tabular.Partition
        $part.Name = 'Time Intelligence'
        $part.Mode = [Microsoft.AnalysisServices.Tabular.ModeType]::Import
        $part.Source = New-Object Microsoft.AnalysisServices.Tabular.CalculationGroupSource
        $cgTable.Partitions.Add($part)

        $model.Tables.Add($cgTable)

        $items = @(
            @{ Name='Current';      Ord=10;  Expr='SELECTEDMEASURE()' },
            @{ Name='YTD';          Ord=20;  Expr="CALCULATE ( SELECTEDMEASURE(), DATESYTD ( 'Dim Date'[Date] ) )" },
            @{ Name='PY';           Ord=30;  Expr="CALCULATE ( SELECTEDMEASURE(), SAMEPERIODLASTYEAR ( 'Dim Date'[Date] ) )" },
            @{ Name='YoY';          Ord=40;  Expr="SELECTEDMEASURE() - CALCULATE ( SELECTEDMEASURE(), SAMEPERIODLASTYEAR ( 'Dim Date'[Date] ) )" },
            @{ Name='YoY %';        Ord=50;  Expr="VAR _py = CALCULATE ( SELECTEDMEASURE(), SAMEPERIODLASTYEAR ( 'Dim Date'[Date] ) ) RETURN DIVIDE ( SELECTEDMEASURE() - _py, _py )"; Fmt='"+0.0%;-0.0%;0.0%"' },
            @{ Name='Trailing 12M'; Ord=60;  Expr="CALCULATE ( SELECTEDMEASURE(), DATESINPERIOD ( 'Dim Date'[Date], MAX ( 'Dim Date'[Date] ), -12, MONTH ) )" },
            @{ Name='Last 30 Days'; Ord=70;  Expr="CALCULATE ( SELECTEDMEASURE(), DATESINPERIOD ( 'Dim Date'[Date], MAX ( 'Dim Date'[Date] ), -30, DAY ) )" },
            @{ Name='Last 90 Days'; Ord=80;  Expr="CALCULATE ( SELECTEDMEASURE(), DATESINPERIOD ( 'Dim Date'[Date], MAX ( 'Dim Date'[Date] ), -90, DAY ) )" }
        )
        foreach ($i in $items) {
            $ci = New-Object Microsoft.AnalysisServices.Tabular.CalculationItem
            $ci.Name = $i.Name
            $ci.Expression = $i.Expr
            $ci.Ordinal = $i.Ord
            if ($i.Fmt) {
                $fsd = New-Object Microsoft.AnalysisServices.Tabular.FormatStringDefinition
                $fsd.Expression = $i.Fmt
                $ci.FormatStringDefinition = $fsd
            }
            $cg.CalculationItems.Add($ci)
            Write-Host "  item   $($i.Name)"
        }
    } else {
        Write-Host "  (already exists)"
    }

    # --- Helper to create a field-parameter calculated table --------------
    function New-FieldParameter {
        param(
            [string]$TableName,
            [string]$DisplayColumnName,
            [int]$Kind,   # 2 = measure param, 1 = field param
            [object[]]$Rows # each: @{ Name='...'; Ref='NAMEOF(...)' }
        )

        if ($model.Tables.ContainsName($TableName)) {
            Write-Host "  param '$TableName' exists; skipping"
            return
        }

        $tbl = New-Object Microsoft.AnalysisServices.Tabular.Table
        $tbl.Name = $TableName

        # Build source expression
        $lines = @()
        for ($i = 0; $i -lt $Rows.Count; $i++) {
            $r = $Rows[$i]
            $label = $r.Name -replace '"', '""'
            $lines += "    ( `"$label`", $($r.Ref), $i )"
        }
        $expr = "{`n$($lines -join ",`n")`n}"

        $part = New-Object Microsoft.AnalysisServices.Tabular.Partition
        $part.Name = $TableName
        $part.Mode = [Microsoft.AnalysisServices.Tabular.ModeType]::Import
        $src = New-Object Microsoft.AnalysisServices.Tabular.CalculatedPartitionSource
        $src.Expression = $expr
        $part.Source = $src
        $tbl.Partitions.Add($part)

        # Display column (Value1)
        $cDisplay = New-Object Microsoft.AnalysisServices.Tabular.CalculatedTableColumn
        $cDisplay.Name = $DisplayColumnName
        $cDisplay.DataType = [Microsoft.AnalysisServices.Tabular.DataType]::String
        $cDisplay.SourceColumn = "[Value1]"
        $tbl.Columns.Add($cDisplay)

        # Hidden "Fields" column (Value2) - holds NAMEOF() reference
        $cFields = New-Object Microsoft.AnalysisServices.Tabular.CalculatedTableColumn
        $cFields.Name = "$DisplayColumnName Fields"
        $cFields.DataType = [Microsoft.AnalysisServices.Tabular.DataType]::String
        $cFields.SourceColumn = "[Value2]"
        $cFields.IsHidden = $true
        $ann = New-Object Microsoft.AnalysisServices.Tabular.Annotation
        $ann.Name = 'ParameterMetadata'
        $ann.Value = "{`"version`":3,`"kind`":$Kind}"
        $cFields.Annotations.Add($ann)
        $tbl.Columns.Add($cFields)

        # Hidden Order column (Value3)
        $cOrder = New-Object Microsoft.AnalysisServices.Tabular.CalculatedTableColumn
        $cOrder.Name = "$DisplayColumnName Order"
        $cOrder.DataType = [Microsoft.AnalysisServices.Tabular.DataType]::Int64
        $cOrder.SourceColumn = "[Value3]"
        $cOrder.IsHidden = $true
        $tbl.Columns.Add($cOrder)

        # Sort display by order
        $cDisplay.SortByColumn = $cOrder

        $model.Tables.Add($tbl)
        Write-Host "  param '$TableName' created with $($Rows.Count) rows (kind=$Kind)"
    }

    # --- STAGE 5: _Metric (measure selector) ------------------------------
    Write-Host ""
    Write-Host "Stage 5: Creating '_Metric' field parameter..."
    $metricRows = @(
        @{ Name='Sermons';            Ref="NAMEOF ( '_Measures'[Sermon Count] )" },
        @{ Name='Bible References';   Ref="NAMEOF ( '_Measures'[Bible Reference Count] )" },
        @{ Name='Verse References';   Ref="NAMEOF ( '_Measures'[Verse Reference Count] )" },
        @{ Name='Themes';             Ref="NAMEOF ( '_Measures'[Theme Count] )" },
        @{ Name='Churches w/ Sermons';Ref="NAMEOF ( '_Measures'[Churches With Sermons] )" },
        @{ Name='Ingest Attempts';    Ref="NAMEOF ( '_Measures'[Ingest Attempts] )" }
    )
    New-FieldParameter -TableName '_Metric' -DisplayColumnName 'Metric' -Kind 2 -Rows $metricRows

    # --- STAGE 6: _Dim Pivot (column selector) ----------------------------
    Write-Host ""
    Write-Host "Stage 6: Creating '_Dim Pivot' field parameter..."
    $dimRows = @(
        @{ Name='Preacher';     Ref="NAMEOF ( 'Fact Sermons'[Preacher] )" },
        @{ Name='Series';       Ref="NAMEOF ( 'Fact Sermons'[SeriesName] )" },
        @{ Name='Denomination'; Ref="NAMEOF ( 'Dim Churches'[Denomination] )" },
        @{ Name='State';        Ref="NAMEOF ( 'Dim Churches'[State] )" },
        @{ Name='Year';         Ref="NAMEOF ( 'Dim Date'[Year] )" },
        @{ Name='Year-Month';   Ref="NAMEOF ( 'Dim Date'[YearMonthLabel] )" }
    )
    New-FieldParameter -TableName '_Dim Pivot' -DisplayColumnName 'Pivot' -Kind 1 -Rows $dimRows

    # --- COMMIT -----------------------------------------------------------
    Write-Host ""
    Write-Host "Saving all changes..."
    $model.SaveChanges()
    Write-Host "Done."

    # Summary
    Write-Host ""
    Write-Host "Post-refactor state:"
    foreach ($t in ($model.Tables | Sort-Object Name)) {
        $kind = if ($t.CalculationGroup) { 'calcgroup' } elseif ($t.Name -like '_*') { 'helper' } elseif ($t.Name -like 'Dim *') { 'dim' } elseif ($t.Name -like 'Fact *') { 'fact' } else { 'other' }
        $mc = $t.Measures.Count
        Write-Host ("  [{0,-9}] {1,-28} {2} measures" -f $kind, $t.Name, $mc)
    }
} finally {
    if ($server.Connected) { $server.Disconnect() }
}
