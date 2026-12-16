using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;

namespace NarakaAssetDesk;

// The window serializes jobs. Keep at most one CAB group resident, and release it
// before removing its temporary extraction directory or reading a changed source.
internal sealed class CabSession : IDisposable
{
    private static CabSession? current;
    private readonly Process process;
    private readonly string source, version;
    private readonly StringBuilder log = new();
    private ScanResult? result;
    private static string Version(string folder)
    {
        IEnumerable<string> paths=File.Exists(folder)? [folder] :
            Directory.EnumerateFiles(folder).Order(StringComparer.OrdinalIgnoreCase);
        return string.Join('\n',paths.Select(p=>{
            var file=new FileInfo(p);
            return $"{file.Name}|{file.Length}|{file.LastWriteTimeUtc.Ticks}";
        }));
    }
    private CabSession(string folder,string catalog,string stamp)
    {
        source=folder;
        version=stamp;
        var directory=Path.Combine(AppContext.BaseDirectory,"Worker");
        process=new Process { StartInfo=new ProcessStartInfo(Path.Combine(directory,"NarakaWorker.exe")) {
            WorkingDirectory=directory,CreateNoWindow=true,UseShellExecute=false,RedirectStandardInput=true,
            RedirectStandardError=true,RedirectStandardOutput=true,StandardInputEncoding=new UTF8Encoding(false),
            StandardErrorEncoding=Encoding.UTF8,StandardOutputEncoding=Encoding.UTF8,
            ArgumentList={"serve",folder,catalog}
        }};
        process.ErrorDataReceived+=(_,e)=> { lock(log) { if (e.Data!=null && log.Length<16384) log.AppendLine(e.Data); } };
        process.Start();
        process.BeginErrorReadLine();
    }
    private string Messages { get { lock(log) return log.ToString().Trim(); } }
    private bool Matches(string folder) => source.Equals(folder,StringComparison.OrdinalIgnoreCase) &&
        !process.HasExited && version==Version(folder);
    public static void Release(string? folder=null)
    {
        if(current!=null && (folder==null || current.source.Equals(folder,StringComparison.OrdinalIgnoreCase))) {
            var old=current;current=null;old.Dispose();
        }
    }
    public static async Task<ScanResult?> Scan(string folder,string catalog,JsonSerializerOptions options,CancellationToken token)
    {
        token.ThrowIfCancellationRequested();
        if(current?.Matches(folder)==true) return current.result;
        Release();
        var session=new CabSession(folder,catalog,Version(folder));
        try {
            string? response=await session.process.StandardOutput.ReadLineAsync(token);
            if(response!="READY") return null;
            await using var file=File.OpenRead(catalog);
            var items=await JsonSerializer.DeserializeAsync<List<CabItem>>(file,options,token)
                ?? throw new InvalidDataException("无法读取资源目录。");
            session.result=new ScanResult(items,session.Messages);
            current=session;
            return session.result;
        } finally { if(current!=session) session.Dispose(); }
    }
    public static async Task<(int ExitCode,string Message)?> Export(string[] args,CancellationToken token)
    {
        var session=current;
        if(session==null) return null;
        if(!session.Matches(args[1])) { Release(); return null; }
        try
        {
            token.ThrowIfCancellationRequested();
            await session.process.StandardInput.WriteLineAsync(JsonSerializer.Serialize(args).AsMemory(),token);
            await session.process.StandardInput.FlushAsync(token);
            string? response=await session.process.StandardOutput.ReadLineAsync(token);
            if(response is "DONE 0" or "DONE 1") return (response=="DONE 0"?0:1,session.Messages);
            throw new InvalidDataException("资源读取器意外退出，请重新读取。 "+session.Messages);
        }
        catch { Release();throw; }
    }
    public void Dispose()
    {
        try {
            process.StandardInput.Close();
            if(!process.WaitForExit(200)) { process.Kill(true);process.WaitForExit(2000); }
        } catch(Exception ex) when (ex is IOException or InvalidOperationException or System.ComponentModel.Win32Exception) {
            try { if(!process.HasExited) process.Kill(true); } catch(Exception) { }
        } finally { process.Dispose(); }
    }
}
