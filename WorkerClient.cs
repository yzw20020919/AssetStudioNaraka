using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;

namespace NarakaAssetDesk;

internal sealed record CabItem(string Id, string Name, string Kind, string Source, string? LogicalPath = null, string[]? LogicalPaths = null);
internal sealed record ScanResult(List<CabItem> Items, string Warnings);
internal sealed record ExportReport(int Exported, int Failed, string[]? Messages, string[]? ExportedIds);
internal sealed record ExportOutcome(string Folder, ExportReport Report);

internal static class WorkerClient
{
    private static readonly JsonSerializerOptions JsonOptions = new() { PropertyNameCaseInsensitive = true };

    public static async Task<ScanResult> ScanAsync(string folder, CancellationToken token)
    {
        var scratch = Directory.CreateTempSubdirectory("NarakaDesk-scan-");
        try
        {
            var catalog = Path.Combine(scratch.FullName, "catalog.json");
            var resident=await CabSession.Scan(folder,catalog,JsonOptions,token);
            if (resident!=null) return resident;
            var (exitCode, error) = await RunAsync(["scan", folder, catalog], token);
            if (exitCode != 0 || !File.Exists(catalog))
                throw new InvalidDataException(string.IsNullOrWhiteSpace(error) ? "读取器未生成对象列表。" : error);
            await using var file = File.OpenRead(catalog);
            var items = await JsonSerializer.DeserializeAsync<List<CabItem>>(file, JsonOptions, token)
                   ?? throw new InvalidDataException("目录数据无效。");
            return new ScanResult(items, error);
        }
        finally { RemoveTemporary(scratch.FullName); }
    }

    public static async Task<ExportOutcome> ExportAsync(string source, IReadOnlyList<string> ids, string destination, CancellationToken token, string lod = "highest", string form = "a")
    {
        var job = Guid.NewGuid().ToString("N");
        string stage = Path.Combine(destination, ".NarakaDesk-" + job);
        var scratch = Directory.CreateTempSubdirectory("nd-");
        try
        {
            Directory.CreateDirectory(stage);
            var request = Path.Combine(scratch.FullName, "request.json");
            await File.WriteAllTextAsync(request, JsonSerializer.Serialize(ids), token);
            // The .NET Framework FBX writer needs short absolute output paths.
            string workerOutput = Directory.CreateDirectory(Path.Combine(scratch.FullName, "out")).FullName;
            string[] command=["export",source,request,workerOutput,"--lod",lod,"--form",form];
            var (exitCode, error) = await CabSession.Export(command,token) ?? await RunAsync(command,token);
            var summary = Path.Combine(workerOutput, "export-result.json");
            if (!File.Exists(summary)) throw new InvalidDataException(string.IsNullOrWhiteSpace(error) ? "读取器未生成导出报告。" : error);
            var report = JsonSerializer.Deserialize<ExportReport>(await File.ReadAllTextAsync(summary, token), JsonOptions)
                         ?? throw new InvalidDataException("导出报告无效。");
            if (report.Exported + report.Failed != ids.Count || (exitCode != 0 && report.Failed == 0))
                throw new InvalidDataException("导出进程异常结束。 " + error);
            foreach (var file in Directory.EnumerateFiles(workerOutput, "*", SearchOption.AllDirectories))
            {
                token.ThrowIfCancellationRequested();
                string target = Path.Combine(stage, Path.GetRelativePath(workerOutput, file));
                Directory.CreateDirectory(Path.GetDirectoryName(target)!);
                await using var input = File.OpenRead(file);
                await using var output = new FileStream(target, FileMode.CreateNew, FileAccess.Write, FileShare.None);
                await input.CopyToAsync(output, token);
            }
            token.ThrowIfCancellationRequested();
            string final = Path.Combine(destination, $"角色资源_{DateTime.Now:yyyyMMdd_HHmmss}_{job[..6]}");
            Directory.Move(stage, final);
            return new ExportOutcome(final, report);
        }
        finally { RemoveTemporary(scratch.FullName); RemoveTemporary(stage); }
    }

    private static async Task<(int ExitCode, string Message)> RunAsync(string[] arguments, CancellationToken token)
    {
        string exe = Path.Combine(AppContext.BaseDirectory, "Worker", "NarakaWorker.exe");
        if (!File.Exists(exe)) throw new FileNotFoundException("缺少 Worker 目录中的 NarakaWorker.exe。请从完整的发布目录启动。", exe);
        using var proc = new Process { StartInfo = new ProcessStartInfo(exe) {
            WorkingDirectory = Path.GetDirectoryName(exe)!, UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardError = true, RedirectStandardOutput = true,
            StandardErrorEncoding = Encoding.UTF8, StandardOutputEncoding = Encoding.UTF8 } };
        foreach (string part in arguments) proc.StartInfo.ArgumentList.Add(part);
        token.ThrowIfCancellationRequested();
        proc.Start();
        var stderr = proc.StandardError.ReadToEndAsync();
        var stdout = proc.StandardOutput.ReadToEndAsync();
        using var cancel = token.Register(() => { try { if (!proc.HasExited) proc.Kill(true); } catch (InvalidOperationException) {} catch (System.ComponentModel.Win32Exception) {} });
        await proc.WaitForExitAsync();
        var error = await stderr;
        var info = await stdout;
        token.ThrowIfCancellationRequested();
        var message = string.IsNullOrWhiteSpace(error) ? info : error;
        return (proc.ExitCode, message.Trim());
    }

    private static void RemoveTemporary(string directory)
    {
        try { if (Directory.Exists(directory)) Directory.Delete(directory, true); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }
}
