using System.IO;
using System.Text.Json;

namespace NarakaAssetDesk;

internal sealed record IndexExportResult(string OutputPath, int FilesSucceeded, int PathsMatched, int PathsFailed, string Detail);

internal static class IndexExporter
{
    private sealed record Package(string File, string Folder, List<AssetRow> Rows, HashSet<string> Members);
    private static readonly StringComparer IgnoreCase = StringComparer.OrdinalIgnoreCase;

    public static string Probe(string bundlePath)
    {
        try { BundleReader.CheckDirectory(bundlePath); return "目录可读"; }
        catch (Exception ex) when (ex is FileNotFoundException or DirectoryNotFoundException) { return "文件缺失"; }
        catch (InvalidDataException ex) when (ex.Message.Contains("F728",StringComparison.Ordinal)) { return "F728"; }
        catch (Exception ex) when (IsReadError(ex)) { return "目录未解码"; }
    }

    private static bool IsReadError(Exception ex) =>
        ex is InvalidDataException or IOException or OverflowException or UnauthorizedAccessException;

    public static Task<IndexExportResult> ExportAsync(IReadOnlyList<AssetRow> rows, string destination,
        IProgress<string> progress, CancellationToken token, string lod = "highest", string form = "a",
        IReadOnlyList<AssetRow>? context=null) =>
        Task.Run(() => ExportBatches(rows, destination, progress, token, lod, form,context), token);

    private static async Task<IndexExportResult> ExportBatches(IReadOnlyList<AssetRow> rows, string destination,
        IProgress<string> progress, CancellationToken token, string lod, string form,IReadOnlyList<AssetRow>? context)
    {
        const long budget = 3L * 1024 * 1024 * 1024;
        var batches = new List<List<AssetRow>>();
        var batch = new List<AssetRow>();
        long bytes = 0;
        int packages = 0;
        foreach (var group in rows.GroupBy(r => r.Id, IgnoreCase))
        {
            token.ThrowIfCancellationRequested();
            var file = new FileInfo(group.Key);
            long size = file.Exists ? file.Length : 0;
            if (packages > 0 && (bytes + size > budget || packages >= 32))
            {
                batches.Add(batch);
                batch = [];
                bytes = 0;
                packages = 0;
            }
            batch.AddRange(group);
            bytes += size;
            packages++;
        }
        if (batch.Count > 0) batches.Add(batch);
        if (batches.Count <= 1) return await ExportCore(rows, destination, progress, token, lod, form,context);

        string job = Guid.NewGuid().ToString("N");
        var stage = Directory.CreateDirectory(Path.Combine(destination,".nd-batch-" + job[..12]));
        try
        {
            var results = new List<IndexExportResult>();
            foreach (var part in batches)
            {
                progress.Report($"正在分批处理资源包　{results.Count + 1}/{batches.Count}");
                results.Add(await ExportCore(part, stage.FullName, progress, token, lod, form,context));
            }
            token.ThrowIfCancellationRequested();
            int files = results.Sum(r => r.FilesSucceeded);
            string output = "";
            if (files > 0)
            {
                await File.WriteAllTextAsync(Path.Combine(stage.FullName, "index-export-result.json"),
                    JsonSerializer.Serialize(results.Select(r => r with { OutputPath = Path.GetFileName(r.OutputPath) })), token);
                output = Path.Combine(destination, $"索引资源_{DateTime.Now:yyyyMMdd_HHmmss}_{job[..8]}");
                Directory.Move(stage.FullName, output);
            }
            return new IndexExportResult(output, files, results.Sum(r=>r.PathsMatched), results.Sum(r=>r.PathsFailed),
                results.Select(r=>r.Detail).FirstOrDefault(d=>d.Length>0) ?? "");
        }
        finally { RemoveStage(stage.FullName); }
    }

    // Load related, local textures into the same Unity object namespace. They are
    // not separate export requests and do not contribute to selected path counts.
    internal static IEnumerable<AssetRow> Dependencies(IReadOnlyList<AssetRow> rows,IReadOnlyList<AssetRow>? context)
    {
        if(context==null)yield break;
        var codes=rows.Where(x=>x.Kind is "Model" or "Prefab").Select(x=>WardrobeIndex.Id(x.Name))
            .OfType<string>().Distinct().ToArray();
        if(codes.Length==0)yield break;
        var loaded=rows.Select(r=>r.Id).ToHashSet(IgnoreCase);
        foreach(var r in context)
        {
            if(loaded.Contains(r.Id) || r.Kind is not ("Texture" or "Material") ||
                r.DirectoryStatus!="目录可读" || !File.Exists(r.Id))continue;
            if(codes.Any(code=>WardrobeIndex.Part(r.Location,code) is "衣装关联" or "身体候选"))
            {
                loaded.Add(r.Id);
                yield return r;
            }
        }
    }

    private static async Task<IndexExportResult> ExportCore(IReadOnlyList<AssetRow> rows, string destination,
        IProgress<string> progress, CancellationToken token, string lod,string form,IReadOnlyList<AssetRow>? context)
    {
        string job = Guid.NewGuid().ToString("N");
        string stage = Directory.CreateDirectory(Path.Combine(destination, ".NarakaDesk-index-" + job)).FullName;
        string scratch = Directory.CreateTempSubdirectory("nd-cab-").FullName;
        string payload = Directory.CreateDirectory(Path.Combine(stage, "export")).FullName;
        try
        {
            var dependencies=Dependencies(rows,context).ToArray();
            var groupRows=rows.Concat(dependencies).GroupBy(r=>r.Id,IgnoreCase).ToList();
            var packages = new List<Package>();
            var allNames = new HashSet<string>(IgnoreCase);
            var errors = new List<string>();
            bool collisions = false;
            int count = 0;
            foreach (var group in groupRows)
            {
                token.ThrowIfCancellationRequested();
                string packageName = group.First().Source;
                bool dependency=dependencies.Contains(group.First());
                string label=dependency?"联读本地依赖":"读取资源包";
                progress.Report($"{label} {++count:N0}/{groupRows.Count:N0}　{packageName}");
                string folder = Path.Combine(scratch, count.ToString());
                try
                {
                    BundleReader.Unpack(group.Key, folder, token);
                    var members = Directory.EnumerateFiles(folder).Select(p => Path.GetFileName(p)).ToHashSet(IgnoreCase);
                    if(dependency && members.Overlaps(allNames))
                    {
                        errors.Add("跳过重名依赖包 "+packageName);
                        continue;
                    }
                    collisions |= members.Overlaps(allNames);
                    allNames.UnionWith(members);
                    packages.Add(new Package(packageName, folder, dependency ? [] : group.ToList(), members));
                }
                catch (Exception ex) when (IsReadError(ex)) { errors.Add(packageName + "　" + ex.Message); }
            }

            int written = 0, matched = 0;
            async Task ExportPackages(string source, List<Package> batch)
            {
                progress.Report($"解析 {batch.Count:N0} 个资源包中的对象和引用…");
                var scan = await WorkerClient.ScanAsync(source, token);
                if (!string.IsNullOrWhiteSpace(scan.Warnings)) errors.Add(scan.Warnings);
                var byPath = scan.Items.SelectMany(item =>
                    (item.LogicalPaths ?? [item.LogicalPath ?? ""]).Select(path => (path, item)))
                    .Where(x => x.path.Length > 0).ToLookup(x => x.path, x => x.item, IgnoreCase);
                var requested = new List<(AssetRow Row, string[] Ids)>();
                foreach (var package in batch)
                foreach (var row in package.Rows)
                {
                    var ids = byPath[row.Location].Where(i => package.Members.Contains(i.Source))
                        .Select(i => i.Id).Distinct(StringComparer.Ordinal).ToArray();
                    if (ids.Length > 0) requested.Add((row, ids));
                    else errors.Add(package.File + "　找不到可导出对象　" + row.Location);
                }
                var selected = requested.SelectMany(x => x.Ids).Distinct(StringComparer.Ordinal).ToArray();
                if (selected.Length == 0) return;
                progress.Report($"正在写入 {selected.Length:N0} 个资源对象…");
                var outcome = await WorkerClient.ExportAsync(source, selected, payload, token, lod, form);
                if (outcome.Report.Failed > 0)
                    errors.AddRange((outcome.Report.Messages ?? []).Where(m => m.Contains("失败") || m.Contains("找不到")));
                var completed = (outcome.Report.ExportedIds ?? []).ToHashSet(StringComparer.Ordinal);
                if (completed.Count != outcome.Report.Exported)
                    throw new InvalidDataException("读取器的对象标识和导出数量不一致。");
                written += completed.Count;
                matched += requested.Count(x => x.Ids.All(completed.Contains));
                foreach (var item in requested.Where(x => !x.Ids.All(completed.Contains)))
                    errors.Add(item.Row.Source + "　对象导出失败或不完整　" + item.Row.Location);
            }

            if (collisions)
            {
                // Different packages can reuse internal CAB names. Keep those namespaces separate.
                errors.Add("所选资源包有重名内部文件，已分别加载各包；跨包依赖可能缺失。");
                foreach (var package in packages.Where(p=>p.Rows.Count!=0))
                {
                    token.ThrowIfCancellationRequested();
                    try { await ExportPackages(package.Folder, [package]); }
                    catch (Exception ex) when (IsReadError(ex)) { errors.Add(package.File + "　" + ex.Message); }
                }
            }
            else if (packages.Count > 0)
            {
                string shared = Directory.CreateDirectory(Path.Combine(scratch, "CAB")).FullName;
                foreach (var package in packages)
                foreach (string member in package.Members)
                {
                    token.ThrowIfCancellationRequested();
                    File.Move(Path.Combine(package.Folder, member), Path.Combine(shared, member));
                }
                // Loading the selected CABs together lets Unity resolve their external object references.
                try { await ExportPackages(shared, packages); }
                catch (Exception ex) when (IsReadError(ex)) { errors.Add(ex.Message); }
            }
            token.ThrowIfCancellationRequested();
            string output = "";
            if (written > 0)
            {
                await File.WriteAllTextAsync(Path.Combine(payload, "index-export-result.json"),
                    JsonSerializer.Serialize(new { SelectedPaths = rows.Count, SuccessfulPaths = matched,
                        FailedPaths = rows.Count - matched, ExportedObjects = written, Messages = errors,
                        LocalDependencies = collisions ? [] : packages.Where(x=>x.Rows.Count==0).Select(x=>x.File).ToArray() },
                        new JsonSerializerOptions { WriteIndented = true }), token);
                output = Path.Combine(destination, $"索引资源_{DateTime.Now:yyyyMMdd_HHmmss}_{job[..8]}");
                Directory.Move(payload, output);
            }
            return new IndexExportResult(output, written, matched, rows.Count - matched, errors.FirstOrDefault() ?? "");
        }
        finally
        {
            CabSession.Release();
            RemoveStage(scratch);
            RemoveStage(stage);
        }
    }

    private static void RemoveStage(string folder)
    {
        try { if (Directory.Exists(folder)) Directory.Delete(folder, true); }
        catch (IOException) { } catch (UnauthorizedAccessException) { }
    }
}
