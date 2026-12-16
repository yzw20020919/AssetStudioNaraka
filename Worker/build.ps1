param(
    [string]$AssetStudioDirectory = 'E:\Game\3D\AssetStudio',
    [string]$OutputDirectory = (Join-Path $PSScriptRoot 'bin')
)
$ErrorActionPreference = 'Stop'
$source = (Resolve-Path -LiteralPath $AssetStudioDirectory).Path
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$null = New-Item -ItemType Directory -Path $OutputDirectory -Force
$output = (Resolve-Path -LiteralPath $OutputDirectory).Path
$null = New-Item -ItemType Directory -Path (Join-Path $output 'x64') -Force
$managed = @('AssetStudio.dll', 'AssetStudioUtility.dll', 'AssetStudioFBXWrapper.dll',
    'Newtonsoft.Json.dll', 'AssetStudio.PInvoke.dll', 'Texture2DDecoderWrapper.dll',
    'OpenTK.dll','Unity.Cecil.dll','Unity.CecilTools.dll','Unity.SerializationLogic.dll')
foreach ($file in $managed) { Copy-Item -LiteralPath (Join-Path $source $file) -Destination $output -Force }
foreach ($file in @('AssetStudioFBXNative.dll','Texture2DDecoderNative.dll','fmod.dll')) {
    Copy-Item -LiteralPath (Join-Path $source "x64\$file") -Destination (Join-Path $output 'x64') -Force
}
$references = $managed[0..3] | ForEach-Object { '/reference:' + (Join-Path $output $_) }
$files = Get-ChildItem -LiteralPath $PSScriptRoot -Filter '*.cs' | ForEach-Object FullName
& $csc /nologo /target:exe /platform:x64 /optimize+ /codepage:65001 /reference:System.Drawing.dll $references ("/out:" + (Join-Path $output 'NarakaWorker.exe')) $files
if ($LASTEXITCODE -ne 0) { throw "NarakaWorker compile failed ($LASTEXITCODE)" }
