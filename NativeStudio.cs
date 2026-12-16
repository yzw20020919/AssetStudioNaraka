using System.ComponentModel;
using System.Diagnostics;
using System.IO;

namespace NarakaAssetDesk;

internal static class NativeStudio
{
    private static readonly string StudioFolder = Path.Combine(AppContext.BaseDirectory, "AssetStudioC++");

    public static void Open(string? folder)
    {
        string exe = Path.Combine(StudioFolder, "AssetStudioGUI.exe");
        if (!File.Exists(exe)) throw new FileNotFoundException("未找到随附的 AssetStudioC++ 图形程序。", exe);
        var start = new ProcessStartInfo(exe) { WorkingDirectory = StudioFolder, UseShellExecute = false };
        if (!string.IsNullOrWhiteSpace(folder))
        {
            if (!Directory.Exists(folder)) throw new DirectoryNotFoundException("CAB 目录不存在，无法打开 " + folder);
            // Some GUI builds ignore positional arguments. The caller also displays the CAB path.
            start.ArgumentList.Add(Path.GetFullPath(folder));
        }
        using var process = Process.Start(start) ?? throw new InvalidOperationException("无法启动 AssetStudioC++。");
    }

    public static async Task<string?> TryTextureAsync(string source, string name, string destination, CancellationToken token)
    {
        token.ThrowIfCancellationRequested();
        string exe = Path.Combine(StudioFolder, "AssetStudioCLI.exe");
        if (!File.Exists(exe) || !Directory.Exists(source)) return null;
        string stem = Path.GetFileName(name);
        if (Path.GetExtension(stem).ToLowerInvariant() is ".png" or ".jpg" or ".jpeg" or ".tga" or ".tiff"
            or ".tif" or ".bmp" or ".dds" or ".psd" or ".exr" or ".hdr" or ".webp")
            stem = Path.GetFileNameWithoutExtension(stem);
        if (string.IsNullOrWhiteSpace(stem) || stem[0] is '-' or '.' || stem.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0)
            return null;

        DirectoryInfo? scratch = null;
        try
        {
            scratch = Directory.CreateTempSubdirectory("NarakaDesk-texture-");
            var start = new ProcessStartInfo(exe)
            {
                WorkingDirectory = StudioFolder, UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardOutput = true, RedirectStandardError = true,
                ArgumentList = { "-o", scratch.FullName, "-g", "Naraka", "-t", "0", "-c", "28", "--group", "4",
                                 "--allow-duplicate", "-f", stem, Path.GetFullPath(source) }
            };
            using var process = Process.Start(start);
            if (process == null) return null;
            using var limit = CancellationTokenSource.CreateLinkedTokenSource(token);
            limit.CancelAfter(TimeSpan.FromMinutes(2));
            using var cancel = limit.Token.Register(() =>
            {
                try { if (!process.HasExited) process.Kill(true); }
                catch (InvalidOperationException) { }
                catch (Win32Exception) { }
            });
            var match = CheckMatchAsync(process.StandardOutput);
            var errors = process.StandardError.BaseStream.CopyToAsync(Stream.Null);
            await Task.WhenAll(process.WaitForExitAsync(), match, errors).ConfigureAwait(false);
            token.ThrowIfCancellationRequested();
            if (limit.IsCancellationRequested || process.ExitCode != 0 || !await match.ConfigureAwait(false)) return null;

            // The native filter is a substring search. Never pick the first of several outputs.
            string[] files = Directory.GetFiles(scratch.FullName, "*.png");
            if (files.Length != 1 || !string.Equals(Path.GetFileName(files[0]), stem + ".png", StringComparison.OrdinalIgnoreCase)
                || !HasPngSignature(files[0])) return null;
            Directory.CreateDirectory(destination);
            string target = Path.Combine(destination, Path.GetFileName(files[0]));
            token.ThrowIfCancellationRequested();
            File.Move(files[0], target);
            return target;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or Win32Exception or InvalidOperationException)
        {
            token.ThrowIfCancellationRequested();
            return null;
        }
        finally
        {
            try { scratch?.Delete(true); }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
    }

    // Two assets with identical names can still produce one file. Require the CLI's count as well.
    private static async Task<bool> CheckMatchAsync(StreamReader log)
    {
        bool single = false;
        while (await log.ReadLineAsync().ConfigureAwait(false) is string line)
            if (line.Contains("[INFO] Exporting 1 assets (filter matched from ", StringComparison.Ordinal)) single = true;
        return single;
    }

    private static bool HasPngSignature(string file)
    {
        using var stream = File.OpenRead(file);
        if (stream.Length < 45) return false;
        Span<byte> data = stackalloc byte[8];
        stream.ReadExactly(data);
        if (data[0] != 0x89 || !data[1..].SequenceEqual("PNG\r\n\u001a\n"u8)) return false;
        stream.Seek(-8, SeekOrigin.End);
        stream.ReadExactly(data);
        return data[..4].SequenceEqual("IEND"u8);
    }
}
