using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using AssetStudio;
using Newtonsoft.Json;

namespace NarakaWorker
{
    internal sealed class ExportResult
    {
        public int Exported;
        public int Failed;
        public List<string> ExportedIds = new List<string>();
        public List<string> Messages = new List<string>();
    }

    internal static class Program
    {
        public static readonly UTF8Encoding Utf8 = new UTF8Encoding(false);

        internal static void WriteJson(string path, object value)
        {
            path = Path.GetFullPath(path);
            Directory.CreateDirectory(Path.GetDirectoryName(path));
            string temp = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
            try
            {
                using (var writer = new StreamWriter(temp, false, Utf8))
                    JsonSerializer.Create(new JsonSerializerSettings { Formatting = Formatting.Indented }).Serialize(writer, value);
                if (File.Exists(path)) File.Replace(temp, path, null);
                else File.Move(temp, path);
            }
            finally { if (File.Exists(temp)) File.Delete(temp); }
        }

        private static void Export(AssetCatalog catalog, HashSet<string> pending, string output, ExportResult result, ModelLods lod)
        {
            foreach (var item in catalog.Items)
            {
                if (!pending.Remove(item.Id)) continue;
                try
                {
                    string name = AssetExport.Write(item, output, lod);
                    result.Exported++;
                    result.ExportedIds.Add(item.Id);
                    result.Messages.Add(name);
                }
                catch (Exception ex)
                {
                    result.Failed++;
                    result.Messages.Add("导出失败：" + item.Name + " (" + item.Id + ") — " + ex.GetBaseException().Message);
                }
            }
        }

        private static void ProcessSource(string source, string requestPath, string output, ExportResult result,
            ModelLods lod, AssetCatalog loaded)
        {
            bool scan = output == null;
            var allItems = new List<CatalogItem>();
            var pending = new HashSet<string>(StringComparer.Ordinal);
            if (!scan)
            {
                var ids = JsonConvert.DeserializeObject<string[]>(File.ReadAllText(requestPath, Encoding.UTF8));
                if (ids == null || ids.Length == 0) throw new InvalidDataException("请先选择要导出的资源。");
                pending.UnionWith(ids);
            }
            int read = 0;
            string failure = null;
            if (loaded != null) Export(loaded, pending, output, result, lod);
            else foreach (var group in AssetCatalog.SourceGroups(source))
            {
                var manager = new AssetsManager();
                try
                {
                    var catalog = new AssetCatalog(manager, group);
                    read++;
                    if (scan)
                    {
                        foreach (var item in catalog.Items) item.Asset = null;
                        allItems.AddRange(catalog.Items);
                    }
                    else Export(catalog, pending, output, result, lod);
                }
                catch (Exception ex)
                {
                    failure = "读取失败：" + Path.GetFileName(group[0]) + " — " + ex.GetBaseException().Message;
                    Console.Error.WriteLine(failure);
                    if (!scan) result.Messages.Add(failure);
                }
                finally { manager.Clear(); }
                if (!scan && pending.Count == 0) break;
            }
            if (scan)
            {
                if (read == 0) throw new InvalidDataException(failure ?? "未能读取资源。");
                WriteJson(requestPath, allItems);
            }
            else foreach (var id in pending)
            {
                result.Failed++;
                result.Messages.Add("当前资源库中找不到选定对象：" + id);
            }
        }

        private static string SourcePath(string path)
        {
            string full = Path.GetFullPath(path);
            return full.Length == Path.GetPathRoot(full).Length ? full : full.TrimEnd(Path.DirectorySeparatorChar);
        }

        private static int Serve(string path, string catalogPath)
        {
            string source = SourcePath(path);
            var groups = AssetCatalog.SourceGroups(source).Take(2).ToArray();
            if (groups.Length != 1)
                throw new InvalidDataException("常驻读取器仅支持单组资源，请使用普通读取模式。");

            // Reserve stdout for the two protocol messages, including when a dependency logs.
            var replies = Console.Out;
            Console.SetOut(Console.Error);
            var manager = new AssetsManager();
            try
            {
                var catalog = new AssetCatalog(manager, groups[0]);
                // CatalogItem.Asset is [JsonIgnore]. Keep those objects alive for subsequent exports.
                WriteJson(catalogPath, catalog.Items);
                using (var commands = new StreamReader(Console.OpenStandardInput(), Utf8))
                {
                    replies.WriteLine("READY");
                    replies.Flush();
                    string line;
                    while ((line = commands.ReadLine()) != null)
                    {
                        int code = 1;
                        try
                        {
                            var args = JsonConvert.DeserializeObject<string[]>(line);
                            if (args == null || args.Any(arg => arg == null))
                                throw new InvalidDataException("导出命令必须是字符串数组。");
                            code = Run(args, source, catalog);
                        }
                        catch (Exception ex) { Console.Error.WriteLine(ex.GetBaseException().Message); }
                        replies.WriteLine("DONE " + code);
                        replies.Flush();
                    }
                }
                return 0;
            }
            finally { manager.Clear(); }
        }

        public static int Main(string[] args)
        {
            Console.OutputEncoding = Utf8;
            CultureInfo.DefaultThreadCurrentCulture = CultureInfo.InvariantCulture;
            if (args.Length == 3 && args[0] == "serve")
            {
                try { return Serve(args[1], args[2]); }
                catch (Exception ex) { Console.Error.WriteLine(ex.GetBaseException().Message); return 1; }
            }
            return Run(args, null, null);
        }

        private static int Run(string[] args, string loadedSource, AssetCatalog loaded)
        {
            bool scan = loaded == null && args.Length == 3 && args[0] == "scan";
            bool export = args.Length >= 4 && args[0] == "export";
            ModelLods lod = null;
            if (!scan && (!export || !ModelLods.TryParse(args, out lod)))
            {
                Console.Error.WriteLine("scan|serve <资源目录或文件> <目录清单.json> | export <资源目录或文件> <选择.json> <输出目录> [--lod highest|0|1|2|3|all] [--form a|b|all]");
                return 1;
            }
            var result = new ExportResult();
            string output = null;
            try
            {
                string source = SourcePath(args[1]);
                if (loaded != null && !string.Equals(source, loadedSource, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("常驻读取器只能导出启动时加载的资源。");
                if (export)
                {
                    output = Path.GetFullPath(args[3]);
                    Directory.CreateDirectory(output);
                }
                ProcessSource(source, args[2], output, result, lod, loaded);
            }
            catch (Exception ex)
            {
                string message = ex.GetBaseException().Message;
                Console.Error.WriteLine(message);
                result.Failed++;
                result.Messages.Add(message);
            }
            if (export && output != null)
            {
                try { WriteJson(Path.Combine(output, "export-result.json"), result); }
                catch (Exception ex) { Console.Error.WriteLine(ex.Message); return 1; }
            }
            return result.Failed == 0 ? 0 : 1;
        }
    }
}
