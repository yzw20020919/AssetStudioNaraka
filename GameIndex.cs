using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Text;
using System.Threading;

namespace NarakaAssetDesk;

public sealed record IndexEntry(string Name, string Kind, string LogicalPath, string Bundle, string LocalPath);

public static class GameIndex
{
    private static readonly UTF8Encoding Utf8 = new(false, true);

    // The aliases include production names used by character meshes and fashion prefabs.
    private static readonly string[][] CharacterTerms =
    {
        new[] { "妖刀姬", "yaodaoji", "yotohime" },
        new[] { "宁红夜", "ninghongye", "mangjianke", "viperning" },
        new[] { "迦南", "jianan", "hanhaimomin" },
        new[] { "土御门胡桃", "胡桃", "hutao", "onmyoji" },
        new[] { "特木尔", "temuer", "caoyuan" },
        new[] { "季沧海", "jicanghai", "haoxia" },
        new[] { "天海", "tianhai", "youseng" },
        new[] { "崔三娘", "cuisanniang", "haikou" },
        new[] { "岳山", "yueshan", "guanningtieqi" },
        new[] { "无尘", "wuchen", "wuchen_fox" },
        new[] { "顾清寒", "guqinghan", "xiakenv" },
        new[] { "武田信忠", "wutianxinzhong", "wutian", "japan_samurai" },
        new[] { "殷紫萍", "yinziping" },
        new[] { "沈妙", "shenmiao", "shenjiying" },
        new[] { "胡为", "huwei" },
        new[] { "季莹莹", "jiyingying" },
        new[] { "玉玲珑", "yulinglong" },
        new[] { "哈迪", "hadi" },
        new[] { "魏轻", "卫青", "weiqing" },
        new[] { "刘炼", "liulian" },
        new[] { "张起灵", "zhangqiling" },
        new[] { "席拉", "xila" },
        new[] { "蓝梦", "lanmeng" },
        new[] { "万钧", "wanjun" },
        new[] { "李寻欢", "lixunhuan" },
        new[] { "巫真", "wuzhen" },
        new[] { "甘璇", "ganxuan", "jiantianshi" },
        new[] { "叶修", "yexiu" },
        new[] { "南宫锦", "nangongjin", "fengzhao", "shenzhen" },
        new[] { "云庆", "yunqing", "taotie" }
    };

    public static IEnumerable<string> CharacterNames => CharacterTerms.Select(terms => terms[0]);
    public static string Hero(string code)
    {
        var stem = code.Split("_lv_")[0].Replace("_cn","")+"_";
        if(stem is "ch_m_tongyong_" or "ch_m_patient_")return "男通用";
        if(stem is "ch_f_tongyong_" or "ch_f_patient_")return "女通用";
        return CharacterTerms.FirstOrDefault(g => g.Skip(1).Any(k =>
            stem.EndsWith("_"+k+"_", StringComparison.OrdinalIgnoreCase)))?[0] ?? "未匹配";
    }

    public static IReadOnlyList<string> Terms(string query)
    {
        var token = query.Trim();
        foreach (var terms in CharacterTerms)
        {
            if (terms.Contains(token, StringComparer.OrdinalIgnoreCase))
                return Array.AsReadOnly(terms);
        }
        return new[] { token };
    }

    public static List<IndexEntry> Search(string indexFile, string query, CancellationToken cancellation,
        Func<string,bool>? include=null, Action<string[]>? readHeader=null)
    {
        cancellation.ThrowIfCancellationRequested();
        using var archive = ZipFile.OpenRead(indexFile);
        var data = archive.GetEntry("data") ?? throw new InvalidDataException("索引中缺少 data 条目。");
        using var stream = new BufferedStream(data.Open(), 128 * 1024);
        using var reader = new BinaryReader(stream, Utf8);
        if (reader.ReadInt32() != 1)
            throw new InvalidDataException("无法识别 AppRes.info 的索引版本。");

        // Version 1 header: build, timestamp, schema, target, platform, followed
        // by five 32-bit build fields and the number of bundle records.
        var header=Enumerable.Range(0,5).Select(_=>ReadText(reader)).ToArray();
        readHeader?.Invoke(header);
        reader.BaseStream.ReadExactly(stackalloc byte[16]);
        int pathTableVersion = reader.ReadInt32();
        if (pathTableVersion is not (1 or 2))
            throw new InvalidDataException("不支持此索引的路径表版本。");
        var bundleCount = reader.ReadInt32();
        if (bundleCount < 0 || bundleCount > data.Length / 87)
            throw new InvalidDataException("索引中的资源包数量无效。");

        var terms = Terms(query);
        var directory = Path.GetDirectoryName(Path.GetFullPath(indexFile))!;
        var matches = new List<IndexEntry>();
        for (int i = 0; i < bundleCount; i++)
        {
            cancellation.ThrowIfCancellationRequested();
            // Each bundle record has flags, a checksum, two hex digests,
            // a byte count, the bundle path, flags and the asset path count.
            if (reader.ReadByte() != 0 || reader.ReadUInt16() != 1)
                throw new InvalidDataException($"无法识别第 {i + 1} 个资源包的记录格式。");
            reader.ReadUInt32();
            ReadDigest(reader);
            ReadDigest(reader);
            reader.ReadUInt32();
            var bundle = ReadText(reader);
            if (Path.IsPathRooted(bundle) || bundle.Contains('\\') ||
                bundle.Split('/').Any(part => part is "" or "." or ".." ||
                    part.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0))
                throw new InvalidDataException("资源包路径无效。");
            var localPath = Path.Combine(directory, bundle.Replace('/', Path.DirectorySeparatorChar));
            if (reader.ReadInt32() != -1 || reader.ReadInt32() != pathTableVersion)
                throw new InvalidDataException($"无法识别资源包 {bundle} 的路径表。");
            var assetCount = reader.ReadUInt16();
            for (int j = 0; j < assetCount; j++)
            {
                if ((j & 255) == 0)
                    cancellation.ThrowIfCancellationRequested();
                var logicalPath = ReadText(reader);
                if (!logicalPath.StartsWith("assets/", StringComparison.OrdinalIgnoreCase) &&
                    !logicalPath.StartsWith("packages/", StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException($"资源包 {bundle} 中的逻辑资源路径无效。");
                if (include!=null && !include(logicalPath)) continue;
                foreach (var term in terms)
                {
                    if (!logicalPath.Contains(term, StringComparison.OrdinalIgnoreCase))
                        continue;
                    matches.Add(new IndexEntry(Path.GetFileName(logicalPath), Kind(logicalPath),
                        logicalPath, bundle, localPath));
                    break;
                }
            }
        }
        return matches;
    }

    private static string ReadText(BinaryReader reader)
    {
        int length = reader.Read7BitEncodedInt();
        if (length is < 0 or > 65535)
            throw new InvalidDataException("索引中的字符串长度无效。");
        var bytes = reader.ReadBytes(length);
        if (bytes.Length != length)
            throw new EndOfStreamException("索引在字符串中截断。");
        return Utf8.GetString(bytes);
    }

    private static void ReadDigest(BinaryReader reader)
    {
        if (reader.Read7BitEncodedInt() != 32)
            throw new InvalidDataException("索引中的哈希长度无效。");
        Span<byte> digest = stackalloc byte[32];
        reader.BaseStream.ReadExactly(digest);
        foreach (byte b in digest)
        {
            if (!char.IsAsciiHexDigit((char)b))
                throw new InvalidDataException("索引中的哈希值无效。");
        }
    }

    private static string Kind(string logicalPath)
    {
        var ext = Path.GetExtension(logicalPath).ToLowerInvariant();
        return ext switch
        {
            ".anim" or ".controller" or ".overridecontroller" or ".mask" => "Animation",
            ".fbx" or ".asset" when Path.GetFileName(logicalPath).Contains(
                "skeleton", StringComparison.OrdinalIgnoreCase) => "Skeleton",
            ".fbx" or ".mesh" or ".obj" => "Model",
            ".png" or ".tga" or ".dds" or ".jpg" or ".jpeg" or ".exr" or ".psd" or ".tif" or ".tiff" => "Texture",
            ".mat" => "Material",
            ".prefab" => "Prefab",
            _ => "Other"
        };
    }
}
