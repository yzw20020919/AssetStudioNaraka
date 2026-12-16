using System.Diagnostics;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace NarakaAssetDesk;

internal static class FaceProfiles
{
    internal sealed record Profile(string Hero,string Key);
    private static readonly string Folder = Path.Combine(AppContext.BaseDirectory, "FaceProfiles");
    private static readonly Lazy<Dictionary<string,string>> Profiles = new(() => {
        string file = Path.Combine(Folder, "profiles.json");
        return File.Exists(file) ? JsonSerializer.Deserialize<Dictionary<string,string>>(File.ReadAllText(file)) ?? [] : [];
    });

    internal static Profile? Resolve(string query)
    {
        foreach (string term in GameIndex.Terms(query))
            if (Profiles.Value.TryGetValue(term, out var key)) return new Profile(term,key);
        return null;
    }

    internal static string? FindBlender()
    {
        var candidates = new List<string> { @"E:\3D\Blender\blender.exe" };
        foreach (string path in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(Path.PathSeparator))
            if (Path.IsPathFullyQualified(path)) candidates.Add(Path.Combine(path, "blender.exe"));
        string foundation = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "Blender Foundation");
        if (Directory.Exists(foundation))
            candidates.AddRange(Directory.EnumerateDirectories(foundation, "Blender*").OrderDescending()
                .Select(dir => Path.Combine(dir, "blender.exe")));
        return candidates.FirstOrDefault(File.Exists);
    }

    internal static async Task<string> ExportAsync(Profile profile, string blender, string destination, CancellationToken token)
    {
        string job = Guid.NewGuid().ToString("N");
        string stage = Directory.CreateDirectory(Path.Combine(destination, ".nd-face-" + job)).FullName;
        try
        {
            var start = new ProcessStartInfo(blender) { WorkingDirectory = Folder, UseShellExecute = false,
                CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true,
                StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8 };
            foreach (string arg in new[] { "-b","--factory-startup","--disable-autoexec","--python-exit-code","5","-P",
                Path.Combine(Folder, "face_build.py"),"--",profile.Key }) start.ArgumentList.Add(arg);
            start.Environment["NARAKA_FACE_OUTPUT"] = stage;
            start.Environment["PYTHONUTF8"] = "1";
            token.ThrowIfCancellationRequested();
            using var proc = Process.Start(start) ?? throw new IOException("Blender 未启动。");
            var stdout = proc.StandardOutput.ReadToEndAsync();
            var stderr = proc.StandardError.ReadToEndAsync();
            using var registration = token.Register(() => { try { if (!proc.HasExited) proc.Kill(true); }
                catch (InvalidOperationException) { } catch (System.ComponentModel.Win32Exception) { } });
            await proc.WaitForExitAsync();
            var logs = (await stdout) + "\n" + (await stderr);
            token.ThrowIfCancellationRequested();
            if (proc.ExitCode != 0) throw new InvalidDataException("Blender 生成失败。 " +
                string.Join(" ", logs.Split('\n', StringSplitOptions.RemoveEmptyEntries).TakeLast(4)));
            string dir = Path.Combine(stage, profile.Hero);
            string fbx = Directory.EnumerateFiles(dir,"*.fbx").Single();
            using var metadata = JsonDocument.Parse(await File.ReadAllBytesAsync(Path.ChangeExtension(fbx, ".json"), token));
            string sha;
            await using (var input = File.OpenRead(fbx))
                sha = Convert.ToHexString(await SHA256.HashDataAsync(input, token));
            if (metadata.RootElement.GetProperty("FbxFile").GetString() != Path.GetFileName(fbx) ||
                !sha.Equals(metadata.RootElement.GetProperty("FbxSha256").GetString(), StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("面部 FBX 配对校验失败。");
            string final = Path.Combine(destination, profile.Hero + "_面部_" + job[..8]);
            Directory.Move(dir, final);
            return final;
        }
        finally
        {
            try { Directory.Delete(stage,true); } catch (IOException) { } catch (UnauthorizedAccessException) { }
        }
    }
}
