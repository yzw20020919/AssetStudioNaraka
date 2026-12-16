using System.Buffers;
using System.Buffers.Binary;
using System.IO;
using System.Text;

namespace NarakaAssetDesk;

internal static class BundleReader
{
    private const int Page = 4096;
    private const int MaxDirectory = 64 * 1024 * 1024;
    private const int MaxBlock = 128 * 1024 * 1024;
    private sealed record Block(int Size, int PackedSize, int Method);
    private sealed record Member(long Start, long End, string Name);

    public static void Unpack(string bundlePath, string emptyOutputDirectory, CancellationToken token)
    {
        token.ThrowIfCancellationRequested();
        using var file = File.OpenRead(bundlePath);
        var target = Directory.CreateDirectory(emptyOutputDirectory);
        if (target.EnumerateFileSystemInfos().Any())
            throw new IOException("资源包解压需要独立的空目录。");

        var created = new List<string>();
        try
        {
            ReadLayout(file, token, out var paged, out var blocks, out var members);
            WriteMembers(file, blocks, members, paged, target.FullName, created, token);
            foreach (string path in created.Where(IsSerialized)) CheckSerializedHeader(path);
        }
        catch
        {
            foreach (string path in created) File.Delete(path);
            throw;
        }
    }

    internal static void CheckDirectory(string path)
    {
        using var file = File.OpenRead(path);
        ReadLayout(file, CancellationToken.None, out _, out _, out _);
    }

    private static void ReadLayout(FileStream file, CancellationToken token, out bool paged,
        out List<Block> blocks, out List<Member> members)
    {
        Span<byte> signature = stackalloc byte[8];
        file.ReadExactly(signature);
        paged = signature.SequenceEqual(new byte[] { 0x15,0x1e,0x1c,0x0d,0x0d,0x23,0x21,0 });
        if (!paged && !signature.SequenceEqual("UnityFS\0"u8)) throw Invalid("未识别的资源包签名。");
        byte[] directory = ReadDirectory(file, paged, out long dataLimit, token);
        ReadEntries(directory, paged, out blocks, out members);
        long end = file.Position;
        foreach (var block in blocks)
        {
            end = checked(end + block.PackedSize);
            if (end > dataLimit) throw Invalid("数据块超出包文件边界。");
            if (paged) end = Align(end, Page);
        }
    }

    private static byte[] ReadDirectory(FileStream file, bool paged, out long dataLimit, CancellationToken token)
    {
        long version = ReadNumber(file, 4);
        string engine = ReadName(file);
        ReadName(file);
        long packageSize = ReadNumber(file, 8);
        int packedSize = CheckedSize(ReadNumber(file, 4), MaxDirectory);
        long declaredSize = ReadNumber(file, 4);
        long flags = ReadNumber(file, 4);
        if (version < 6 || version > 8) throw Invalid($"未知资源包格式版本 {version}。");
        dataLimit = file.Length;

        if (paged)
        {
            if (version != 7 || engine != "5.x.x" || file.Length < Page * 2 || (file.Position + 2) > Page)
                throw Invalid("不支持此版本的分页包头。");
            long layout = ReadNumber(file, 2);
            // The 0x0032 layout counts 150 extra bytes in the packed length and
            // 130 in the expanded length. Alignment applies to the payload alone.
            if (flags == 0x246 && layout == 0x0032)
            {
                int actualPacked = CheckedSize(packedSize - 150L, MaxDirectory);
                int actualSize = CheckedSize(declaredSize - 130L, MaxDirectory);
                if (actualPacked > file.Length - Page || actualSize > actualPacked * 255L)
                    throw Invalid("分页目录长度与文件范围不符。");
                file.Position = Page;
                byte[] packed = new byte[actualPacked];
                file.ReadExactly(packed);
                file.Position = Align(file.Position, Page);
                return Expand(packed, actualSize, 6, true, token);
            }
            if (flags == 0x246 && layout == 0xf728)
                throw Invalid("此安装包使用 F728 分页目录。请切换到支持的 11 月 17 日官方归档。");
            file.Position = Page;
            int padded = checked((int)Align(packedSize, Page));
            byte[] input = new byte[padded];
            file.ReadExactly(input);
            try
            {
                int capacity = (int)Math.Min(MaxDirectory, padded * 255L);
                byte[] expanded = ArrayPool<byte>.Shared.Rent(capacity);
                try
                {
                    int written = DecodeLz4(input, expanded.AsSpan(0, capacity), true, token);
                    return expanded.AsSpan(0, written).ToArray();
                }
                finally { ArrayPool<byte>.Shared.Return(expanded); }
            }
            catch (InvalidDataException ex)
            {
                throw new InvalidDataException("此分页包的目录与已支持的普通 LZ4 格式不兼容。" + ex.Message, ex);
            }
        }

        if (packageSize != file.Length || (flags & 0x40) == 0 || (flags & ~0x3ffL) != 0)
            throw Invalid("不支持此 UnityFS 目录布局或长度。");
        if (version >= 7) file.Position = Align(file.Position, 16);
        long firstBlock = file.Position;
        bool atEnd = (flags & 0x80) != 0;
        if (atEnd)
        {
            dataLimit -= packedSize;
            if (dataLimit < firstBlock) throw Invalid("UnityFS 尾部目录超出文件范围。");
            file.Position = dataLimit;
        }
        int size = CheckedSize(declaredSize, MaxDirectory);
        var compressed = new byte[packedSize];
        file.ReadExactly(compressed);
        var info = Expand(compressed, size, (int)(flags & 63), false, token);
        if (atEnd) file.Position = firstBlock;
        if ((flags & 0x200) != 0) file.Position = Align(file.Position, 16);
        return info;
    }

    private static void ReadEntries(byte[] directory, bool paged, out List<Block> blocks, out List<Member> members)
    {
        using var stream = new MemoryStream(directory, false);
        stream.Position = 16;
        int count = CheckedSize(ReadNumber(stream, 4), 100000);
        blocks = new List<Block>(count);
        long total = 0;
        for (int i = 0; i < count; ++i)
        {
            int size = CheckedSize(ReadNumber(stream, 4), MaxBlock);
            int packed = CheckedSize(ReadNumber(stream, 4), MaxBlock);
            int method = (int)(ReadNumber(stream, 2) & 63);
            if (method != 0 && method != 2 && method != 3 && !(paged && method == 6))
                throw Invalid($"暂不支持压缩类型 {method}。");
            if (method == 0 && size != packed) throw Invalid("未压缩块长度不符。");
            blocks.Add(new Block(size, packed, method));
            total = checked(total + size);
        }
        count = CheckedSize(ReadNumber(stream, 4), 16384);
        members = new List<Member>(count);
        var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        for (int i = 0; i < count; ++i)
        {
            long start = ReadNumber(stream, 8);
            long length = ReadNumber(stream, 8);
            ReadNumber(stream, 4);
            string name = ReadName(stream);
            if (!SafeName(name) || !names.Add(name)) throw Invalid("资源目录包含无效或重复的文件名。");
            if (length <= 0 || start > total || length > total - start)
                throw Invalid("包内文件范围无效。");
            members.Add(new Member(start, start + length, name));
        }
        members.Sort((a,b) => a.Start.CompareTo(b.Start));
        for (int i = 1; i < members.Count; ++i)
            if (members[i].Start < members[i - 1].End) throw Invalid("包内文件范围重叠。");
        if (!members.Any(m => IsSerialized(m.Name))) throw Invalid("此包没有可读取的 CAB 或 .assets 文件。");
    }

    private static void WriteMembers(FileStream file, List<Block> blocks, List<Member> members, bool paged,
        string folder, List<string> created, CancellationToken token)
    {
        long offset = 0;
        int current = 0;
        FileStream? dest = null;
        try
        {
            foreach (var block in blocks)
            {
                token.ThrowIfCancellationRequested();
                var packed = new byte[block.PackedSize];
                file.ReadExactly(packed);
                if (paged) file.Position = Align(file.Position, Page);
                var bytes = Expand(packed, block.Size, block.Method, paged, token);
                long end = offset + bytes.Length;
                while (current < members.Count && members[current].Start < end)
                {
                    var member = members[current];
                    if (dest == null)
                    {
                        var path = Path.Combine(folder, member.Name);
                        dest = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None);
                        created.Add(path);
                    }
                    long from = Math.Max(offset, member.Start);
                    long to = Math.Min(end, member.End);
                    dest.Write(bytes.AsSpan((int)(from - offset), (int)(to - from)));
                    if (to < member.End) break;
                    dest.Dispose();
                    dest = null;
                    current++;
                }
                offset = end;
            }
            if (current != members.Count) throw Invalid("资源内容不完整。");
        }
        finally { dest?.Dispose(); }
    }

    private static byte[] Expand(byte[] input, int size, int method, bool paged, CancellationToken token)
    {
        if (method == 0 && size == input.Length) return input;
        if (method != 2 && method != 3 && !(paged && method == 6))
            throw Invalid($"不支持的压缩类型或块长度（类型 {method}）。");
        var output = new byte[size];
        if (DecodeLz4(input, output, false, token) != size) throw Invalid("LZ4 解压长度不符。");
        return output;
    }

    private static int DecodeLz4(ReadOnlySpan<byte> data, Span<byte> output, bool padded, CancellationToken token)
    {
        int pos = 0, written = 0;
        int nextCancellationCheck = 0;
        while (pos < data.Length)
        {
            if (pos >= nextCancellationCheck)
            {
                token.ThrowIfCancellationRequested();
                nextCancellationCheck = pos + 65536;
            }
            byte tag = data[pos++];
            int literal = Length(data, ref pos, tag >> 4);
            if (literal > data.Length-pos || literal > output.Length-written) throw Invalid("LZ4 文字段越界。");
            data.Slice(pos,literal).CopyTo(output[written..]);
            pos += literal;
            written += literal;
            if (pos == data.Length) break;
            if (padded && data[pos..].Length < 2 && data[pos] == 0) break;
            if (pos > data.Length - 2) throw Invalid("LZ4 偏移量不完整。");
            int distance = BinaryPrimitives.ReadUInt16LittleEndian(data[pos..]);
            if (padded && distance == 0 && data[pos..].IndexOfAnyExcept((byte)0) < 0) break;
            if (distance <= 0 || distance > written) throw Invalid("LZ4 引用偏移量无效。");
            pos += 2;
            int match = checked(4 + Length(data, ref pos, tag & 15));
            if (match > output.Length-written) throw Invalid("LZ4 匹配段越界。");
            // Grow the repeated pattern in chunks, including overlapping LZ4 back-references.
            int available = distance;
            while (match > 0)
            {
                int take = Math.Min(match, available);
                output.Slice(written-available,take).CopyTo(output[written..]);
                written += take;
                available += take;
                match -= take;
            }
        }
        return written;
    }

    private static int Length(ReadOnlySpan<byte> data, ref int pos, int value)
    {
        if (value != 15) return value;
        int next;
        do
        {
            if (pos >= data.Length) throw Invalid("LZ4 长度字段不完整。");
            next = data[pos++];
            value = checked(value + next);
        } while (next == 255);
        return value;
    }

    private static void CheckSerializedHeader(string path)
    {
        using var file = File.OpenRead(path);
        long metadata = ReadNumber(file,4), size = ReadNumber(file,4);
        long version = ReadNumber(file,4), dataStart = ReadNumber(file,4);
        if (version >= 22)
        {
            file.Position = 20;
            metadata = ReadNumber(file,4);
            size = ReadNumber(file,8);
            dataStart = ReadNumber(file,8);
        }
        if (version < 9 || version > 30 || size != file.Length || metadata < 1 || dataStart < metadata || dataStart > size)
            throw Invalid($"解析后的 {Path.GetFileName(path)} 未通过 Unity 序列化文件头校验。");
    }

    private static bool IsSerialized(string path)
    {
        string n = Path.GetFileName(path);
        return n.EndsWith(".assets", StringComparison.OrdinalIgnoreCase) ||
            (n.StartsWith("CAB-", StringComparison.OrdinalIgnoreCase) && !n.Contains('.'));
    }

    private static bool SafeName(string name)
    {
        if (name.Length == 0 || name[0] == '.' || name.EndsWith('.') ||
            !name.All(c => char.IsAsciiLetterOrDigit(c) || c is '-' or '_' or '.')) return false;
        string stem = name.Split('.')[0].ToUpperInvariant();
        return !(stem is "CON" or "PRN" or "AUX" or "NUL" ||
            (stem.Length == 4 && (stem.StartsWith("COM") || stem.StartsWith("LPT")) && char.IsAsciiDigit(stem[3])));
    }

    private static string ReadName(Stream stream)
    {
        Span<byte> bytes = stackalloc byte[255];
        for (int i = 0; i < bytes.Length; i++)
        {
            int b = stream.ReadByte();
            if (b == 0) return Encoding.ASCII.GetString(bytes[..i]);
            if (b < 32 || b > 126) throw Invalid("资源包名称字段无效。");
            bytes[i] = (byte)b;
        }
        throw Invalid("资源包名称过长。");
    }

    private static long ReadNumber(Stream stream, int length)
    {
        Span<byte> bytes = stackalloc byte[8];
        try { stream.ReadExactly(bytes[..length]); }
        catch (EndOfStreamException) { throw Invalid("资源包或块目录不完整。"); }
        return length switch
        {
            2 => BinaryPrimitives.ReadUInt16BigEndian(bytes),
            4 => BinaryPrimitives.ReadUInt32BigEndian(bytes),
            8 => checked((long)BinaryPrimitives.ReadUInt64BigEndian(bytes)),
            _ => throw new ArgumentOutOfRangeException(nameof(length))
        };
    }

    private static int CheckedSize(long n,int limit) => n > 0 && n <= limit ? (int)n : throw Invalid("资源条目数量或大小超出支持范围。");
    private static long Align(long value,int align) => checked((value + align-1)/align*align);
    private static InvalidDataException Invalid(string message) => new(message);
}
