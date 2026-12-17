param(
    [string]$Destination = 'E:\Game\3D\AssetStudioNaraka-2.1',
    [string]$ManagedStudio = 'E:\Game\3D\AssetStudio',
    [string]$NativeStudio = 'E:\Game\3D\AssetStudioC++'
)
$ErrorActionPreference = 'Stop'
$source = (Resolve-Path -LiteralPath $NativeStudio).Path
$target = [IO.Path]::GetFullPath($Destination).TrimEnd('\')
if ($target -eq $source -or $target.StartsWith($source + '\',[StringComparison]::OrdinalIgnoreCase) -or $target -eq (Resolve-Path -LiteralPath $ManagedStudio).Path) {
    throw '发布目录必须独立于原版程序。'
}
$cmake = (Get-Command cmake.exe -ErrorAction SilentlyContinue).Source
if (-not $cmake) {
    $cmake = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Microsoft Visual Studio\2022\BuildTools\Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin\cmake.exe'
}
Push-Location -LiteralPath $PSScriptRoot
try {
    & $cmake -S Native -B obj/native -G 'Visual Studio 17 2022' -A x64
    if ($LASTEXITCODE) { throw 'CMake 配置失败。' }
    & $cmake --build obj/native --config Release
    if ($LASTEXITCODE) { throw 'C++ 编译失败。' }
    & .\Worker\build.ps1 -AssetStudioDirectory $ManagedStudio
    if ($LASTEXITCODE) { throw '导出工具编译失败。' }
    dotnet publish .\NarakaAssetDesk.csproj -c Release -o $target --nologo
    if ($LASTEXITCODE) { throw '工作台构建失败。' }
    $copy = Join-Path $target 'AssetStudioC++'
    if (-not (Test-Path -LiteralPath $copy)) {
        Copy-Item -LiteralPath $source -Destination $copy -Recurse
        $config=Join-Path $copy 'assetstudio_config.ini'
        if (Test-Path -LiteralPath $config) {
            $content=[IO.File]::ReadAllText($config).Replace('dark_mode=false','dark_mode=true')
            [IO.File]::WriteAllText($config,$content,[Text.UTF8Encoding]::new($false))
        }
    }
    foreach ($file in 'AssetStudioNaraka.exe','NarakaMesh.exe','Worker\NarakaWorker.exe','AssetStudioC++\AssetStudioCLI.exe','AssetStudioC++\AssetStudioGUI.exe') {
        if (-not (Test-Path -LiteralPath (Join-Path $target $file))) { throw "没有找到 $file" }
    }
    Write-Output (Join-Path $target 'AssetStudioNaraka.exe')
}
finally { Pop-Location }
