using System.Buffers.Binary;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Text;

namespace NarakaAssetDesk;

internal static class OfficialArchive
{
    private const string Url = "https://d90na.gdl.easebar.com/global/green/Naraka_2026-11-17-22-00.zip";
    private const string MemberPrefix = "Naraka/program/NarakaBladepoint_Data/StreamingAssets/";
    private const long ZipSize = 102227547239L;
    private const int Chunk = 4 * 1024 * 1024;
    private static readonly HttpClient Client = new() { Timeout = TimeSpan.FromMinutes(3) };
    private static readonly string Root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "NarakaAssetDesk", "archive-20261117", "StreamingAssets");
    private sealed record Entry(string Key, long Offset, long Size, uint Crc);
    private static readonly Lazy<Dictionary<string, Entry>> Catalog = new(LoadCatalog);
    private static readonly uint[] CrcTable = Enumerable.Range(0,256).Select(i => {
        uint value = (uint)i;
        for (int b = 0; b < 8; b++) value = (value & 1) == 1 ? (value >> 1) ^ 0xedb88320U : value >> 1;
        return value;
    }).ToArray();

    private static Dictionary<string, Entry> LoadCatalog()
    {
        // Offsets and CRC32 are from the ZIP64 central directory of the pinned official release.
        using var file = typeof(OfficialArchive).Assembly.GetManifestResourceStream("NarakaAssetDesk.Archive.20261117")
            ?? throw new InvalidDataException("程序缺少官方归档目录。");
        using var unpack = new GZipStream(file, CompressionMode.Decompress);
        using var reader = new StreamReader(unpack, Encoding.ASCII);
        var result = new Dictionary<string, Entry>(StringComparer.OrdinalIgnoreCase);
        while (reader.ReadLine() is string line)
        {
            var p = line.Split('\t');
            result.Add(p[0], new Entry(p[0], long.Parse(p[1], CultureInfo.InvariantCulture),
                long.Parse(p[2], CultureInfo.InvariantCulture), Convert.ToUInt32(p[3], 16)));
        }
        return result;
    }

    private static Entry? Find(string localPath)
    {
        string key = Path.GetRelativePath(Root, Path.GetFullPath(localPath)).Replace('\\', '/');
        return Catalog.Value.GetValueOrDefault(key);
    }

    private static bool ValidFile(string path, Entry entry, CancellationToken token)
    {
        using var input = File.OpenRead(path);
        if (input.Length != entry.Size) return false;
        var buffer = new byte[131072];
        uint crc = uint.MaxValue;
        int read;
        while ((read = input.Read(buffer)) != 0)
        {
            token.ThrowIfCancellationRequested();
            crc = UpdateCrc(crc, buffer, read);
        }
        return ~crc == entry.Crc;
    }

    public static string Probe(string localPath)
    {
        var entry = Find(localPath);
        if (entry == null) return "归档缺包";
        if (new FileInfo(localPath) is not { Exists: true } cached || cached.Length != entry.Size)
            return "官方归档可取";
        var state = IndexExporter.Probe(localPath);
        // A search only examines directories. Verify unreadable cache entries before offering a repair.
        if (state != "目录可读")
        {
            try { if (!ValidFile(localPath, entry, CancellationToken.None)) return "官方归档可取"; }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
        return state;
    }

    public static long DownloadBytes(IEnumerable<string> localPaths) =>
        localPaths.Distinct(StringComparer.OrdinalIgnoreCase).Sum(path =>
            Find(path) is Entry entry && Probe(path) == "官方归档可取"
                ? entry.Size - (new FileInfo(path + ".partial") is { Exists: true } p && p.Length < entry.Size ? p.Length : 0)
                : 0L);

    public static async Task<string> GetIndexAsync(IProgress<string> progress, CancellationToken token)
    {
        string path = Path.Combine(Root, "AppRes.info");
        await FetchAsync([path], progress, token);
        return path;
    }

    public static async Task FetchAsync(IEnumerable<string> localPaths, IProgress<string> progress, CancellationToken token)
    {
        var paths = localPaths.Distinct(StringComparer.OrdinalIgnoreCase).ToArray();
        int ready = 0;
        string? firstError = null;
        for (int i = 0; i < paths.Length; i++)
        {
            token.ThrowIfCancellationRequested();
            try
            {
                var entry = Find(paths[i]) ?? throw new FileNotFoundException("官方归档中没有这个资源。", paths[i]);
                await EnsureFile(paths[i], entry, $"文件 {i + 1}/{paths.Length}", progress, token);
                ready++;
            }
            catch (Exception ex) when (paths.Length > 1 && !token.IsCancellationRequested &&
                ex is IOException or InvalidDataException or HttpRequestException or OperationCanceledException)
            {
                firstError ??= ex.Message;
                progress.Report($"未取得 {Path.GetFileName(paths[i])}。{ex.Message}");
            }
        }
        if (ready == 0 && firstError != null) throw new IOException(firstError);
    }

    private static async Task EnsureFile(string path, Entry entry, string label, IProgress<string> progress, CancellationToken token)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        using var reservation = new FileStream(path + ".download.lock", FileMode.OpenOrCreate, FileAccess.Write,
            FileShare.None, 1, FileOptions.DeleteOnClose);
        if (File.Exists(path))
        {
            progress.Report("校验本地归档　" + entry.Key);
            if (await Task.Run(() => ValidFile(path, entry, token), token)) return;
            string backup = path + ".invalid-" + Guid.NewGuid().ToString("N");
            File.Move(path, backup);
            progress.Report($"缓存校验失败，已保留原文件 {Path.GetFileName(backup)}，正在重新获取。");
        }

        string partial = path + ".partial";
        if (new FileInfo(partial) is { Exists: true } file && file.Length >= entry.Size)
        {
            if (await Task.Run(() => ValidFile(partial, entry, token), token))
            {
                File.Move(partial, path);
                return;
            }
            File.Move(partial, partial + ".invalid-" + Guid.NewGuid().ToString("N"));
        }
        bool resumed = File.Exists(partial);
        for (;;)
        {
            await Download(path, entry, label, progress, token);
            progress.Report("校验官方归档文件　" + entry.Key);
            if (await Task.Run(() => ValidFile(partial, entry, token), token))
            {
                File.Move(partial, path);
                return;
            }
            File.Move(partial, partial + ".invalid-" + Guid.NewGuid().ToString("N"));
            if (!resumed) throw new InvalidDataException("下载与归档 CRC32 不符：" + entry.Key);
            progress.Report("续传文件校验失败，将完整下载　" + entry.Key);
            resumed = false;
        }
    }

    private static async Task<HttpResponseMessage> Range(long first, long last, CancellationToken token)
    {
        using var request = new HttpRequestMessage(HttpMethod.Get, Url);
        request.Headers.Range = new RangeHeaderValue(first, last);
        request.Headers.AcceptEncoding.ParseAdd("identity");
        var response = await Client.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, token);
        var range = response.Content.Headers.ContentRange;
        if (response.StatusCode == HttpStatusCode.PartialContent && range?.From == first && range.To == last && range.Length == ZipSize)
            return response;
        var status = response.StatusCode;
        response.Dispose();
        throw new HttpRequestException($"官方归档未返回所需版本的文件范围（HTTP {(int)status}）。");
    }

    private static async Task Download(string path, Entry entry, string label, IProgress<string> progress, CancellationToken token)
    {
        string name = MemberPrefix + entry.Key;
        using var header = await Range(entry.Offset, entry.Offset + 29 + name.Length, token);
        byte[] bytes = await header.Content.ReadAsByteArrayAsync(token);
        if (bytes.Length != 30 + name.Length || BinaryPrimitives.ReadUInt32LittleEndian(bytes) != 0x04034b50 ||
            BinaryPrimitives.ReadUInt16LittleEndian(bytes.AsSpan(8)) != 0 ||
            BinaryPrimitives.ReadUInt16LittleEndian(bytes.AsSpan(26)) != name.Length ||
            Encoding.ASCII.GetString(bytes, 30, name.Length) != name)
            throw new InvalidDataException("官方归档条目与版本目录不一致：" + entry.Key);
        long dataStart = entry.Offset + 30 + name.Length + BinaryPrimitives.ReadUInt16LittleEndian(bytes.AsSpan(28));
        string partial = path + ".partial";
        using (var output = new FileStream(partial, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None, 131072, true))
        {
            output.Position = output.Length;
            while (output.Position < entry.Size)
            {
                token.ThrowIfCancellationRequested();
                long start = output.Position;
                int batch = (int)Math.Min(4L, (entry.Size - start + Chunk - 1) / Chunk);
                progress.Report($"下载{label}　{entry.Key}　{start / 1048576d:N1} / {entry.Size / 1048576d:N1} MiB");
                var parts = await Task.WhenAll(Enumerable.Range(0, batch).Select(i =>
                {
                    long from = start + i * (long)Chunk;
                    long to = Math.Min(from + Chunk, entry.Size);
                    return ReadChunk(dataStart + from, dataStart + to - 1, token);
                }));
                foreach (var part in parts) await output.WriteAsync(part, token);
            }
        }
        token.ThrowIfCancellationRequested();
    }

    private static async Task<byte[]> ReadChunk(long first, long last, CancellationToken token)
    {
        for (int attempt = 1; ; attempt++)
        {
            try
            {
                using var timeout = CancellationTokenSource.CreateLinkedTokenSource(token);
                timeout.CancelAfter(TimeSpan.FromMinutes(3));
                using var response = await Range(first, last, timeout.Token);
                using var stream = await response.Content.ReadAsStreamAsync(timeout.Token);
                var bytes = new byte[checked((int)(last - first + 1))];
                await stream.ReadExactlyAsync(bytes, timeout.Token);
                return bytes;
            }
            catch (Exception ex) when (attempt < 3 && !token.IsCancellationRequested &&
                ex is HttpRequestException or IOException or OperationCanceledException)
            {
                await Task.Delay(TimeSpan.FromSeconds(attempt), token);
            }
        }
    }

    private static uint UpdateCrc(uint crc, byte[] bytes, int count)
    {
        for (int i = 0; i < count; i++) crc = CrcTable[(crc ^ bytes[i]) & 255] ^ (crc >> 8);
        return crc;
    }
}
