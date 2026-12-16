param(
    [Parameter(Mandatory=$true)][string]$Source,
    [string]$Worker = (Join-Path $PSScriptRoot '..\bin\NarakaWorker.exe'),
    [string]$Output = (Join-Path $env:TEMP ('NarakaWorkerQA-' + [guid]::NewGuid().ToString('N')))
)
# Use the standalone 2026-11-17 CAB with its .resS to exercise the shared
# body fallback, or a directory also containing the shared material CAB.
$ErrorActionPreference = 'Stop'
$Source = (Resolve-Path -LiteralPath $Source).Path
$Worker = (Resolve-Path -LiteralPath $Worker).Path
$Output = (New-Item -ItemType Directory -Path $Output).FullName
$cab = 'CAB-ea2fdea91947129e20f7a2c84e831c51'
$model = $cab + ':-7070155674098988272'
$negative = $cab + ':-2916926467397244865'
$request = Join-Path $Output 'request.json'
$catalog = Join-Path $Output 'catalog.json'
ConvertTo-Json -InputObject @($model) | Set-Content -Encoding UTF8 -LiteralPath $request
ConvertTo-Json -InputObject @($negative) | Set-Content -Encoding UTF8 -LiteralPath (Join-Path $Output 'other.json')
function Assert-Export([bool]$condition, [string]$problem) {
    if (!$condition) { throw "$problem ($Output)" }
}

# Test a resident process, including restoration of hidden renderers and
# correct selection after reading all layers and an unrelated costume.
$modes = '0','1','2','3','all','other','highest'
$commands = foreach ($mode in $modes) {
    $req = if ($mode -eq 'other') { Join-Path $Output 'other.json' } else { $request }
    $lod = if ($mode -eq 'other') { 'highest' } else { $mode }
    ConvertTo-Json -InputObject @('export',$Source,$req,(Join-Path $Output $mode),'--lod',$lod) -Compress
}
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$results = @($commands | & $Worker serve $Source $catalog)
Assert-Export ($LASTEXITCODE -eq 0 -and $results[0] -eq 'READY' -and
    @($results | Where-Object { $_ -eq 'DONE 0' }).Count -eq $modes.Count) 'Worker export failed'
foreach ($mode in $modes) {
    $file = Get-Item -Path (Join-Path $Output "$mode\Model\*\*.json")
    $manifest = Get-Content -Raw -Encoding UTF8 -LiteralPath $file.FullName | ConvertFrom-Json
    $fbx = Join-Path $file.DirectoryName $manifest.FbxFile
    Assert-Export ($manifest.FbxFile -eq ($file.BaseName + '.fbx') -and
        (Get-FileHash -LiteralPath $fbx).Hash -eq $manifest.FbxSha256) "FBX pairing $mode"
    $refs = $manifest.UnityDependencies
    if ($mode -eq 'other') {
        Assert-Export ($manifest.Source.Id -eq $negative -and
            @($refs.SharedColorMatches | Where-Object Reason -eq 'S1VerifiedMaterialPointer').Count -eq 0) 'S1 fallback on S0'
        continue
    }
    $geometry = $manifest.Geometry
    $parts = @($geometry.Meshes.Path | ForEach-Object { $_.Split('/')[-1] })
    Assert-Export ($manifest.Source.Id -eq $model -and $manifest.LodSelection.Mode -eq $mode) "Wrong source or LOD $mode"
    Assert-Export ($parts.Count -eq $manifest.LodSelection.SelectedRenderers) "Renderer count $mode"
    $weights = Join-Path $file.DirectoryName $geometry.WeightCsv
    Assert-Export (([IO.File]::ReadAllLines($weights)).Length -eq $geometry.VertexRows + 1) "CSV rows $mode"
    $fine = $mode -in 'highest','0','all'
    $coarse = $mode -in '1','2','3','all'
    foreach ($prefix in 'cloth01','cloth02') {
        Assert-Export (($parts -contains ($prefix + '_billboard')) -eq $fine) "Detail ornaments $mode"
        Assert-Export (($parts -contains ($prefix + '_01_L1')) -eq $coarse) "Fallback ornaments $mode"
        Assert-Export (($parts -contains ($prefix + '_cb')) -eq $fine) "Fabric $mode"
    }
    $bodies = @($geometry.Meshes | Where-Object { $_.Path -match '/body(_L[1-3])?$' })
    Assert-Export ($bodies.Count -gt 0 -and
        @($bodies | Where-Object { $_.SubmeshMaterials[0] -ne 'female_Body' }).Count -eq 0) "Body binding $mode"
    if ($mode -eq 'all') {
        Assert-Export ($parts.Count -eq $manifest.LodSelection.SourceRenderers) 'All mode lost renderers'
    }
    if (!$fine -or $mode -eq 'all') { continue }
    Assert-Export ($parts.Count -eq 19 -and $geometry.VertexRows -eq 33351) "Unexpected S1 highest geometry $mode"
    $cards = @($geometry.Meshes | Where-Object Billboard)
    Assert-Export ($cards.Count -eq 3 -and ($cards.Billboard | Measure-Object VertexCount -Sum).Sum -eq 2948) 'Card count'
    foreach ($card in $cards) {
        $b = $card.Billboard
        $n = $b.VertexCount
        Assert-Export ($b.Positions.Count -eq $n -and $b.UV0.Count -eq $n -and
            $b.UV1.Count -eq $n -and $b.UV2.Count -eq $n -and $b.Triangles.Count * 2 -eq $n) "Channels $($card.Path)"
    }
    $textures = $manifest.FbxTextureFiles
    Assert-Export (@($textures | Where-Object { $_.Role -eq 'Normal' -and $_.UnityFormat -eq 'BC5' }).Count -eq 3) 'Normal formats'
    Assert-Export (@($textures | Where-Object Role -eq 'MRAV').Count -eq 3) 'MRAV count'
    $attached = @($refs.Materials.TextureSlots | Where-Object File)
    foreach ($texture in $textures) {
        Assert-Export ($attached.File -contains $texture.File -and
            (Test-Path -LiteralPath (Join-Path $file.DirectoryName $texture.File) -PathType Leaf)) "Missing $($texture.File)"
    }
}
Write-Output "All S1 export checks passed. $Output"
