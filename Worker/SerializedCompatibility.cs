using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using AssetStudio;

namespace NarakaWorker
{
    internal static class SerializedCompatibility
    {
        // The shipped 0.15 reader treats v21 managed-reference types as ordinary types.
        // Preload v21 metadata before the object loop for those types and extended materials.
        // The same single-file loader preserves external CAB resolution.
        private static readonly MethodInfo LoadAsset = typeof(AssetsManager).GetMethod("LoadAssetsFile",
            BindingFlags.Instance | BindingFlags.NonPublic, null, new[] { typeof(string), typeof(EndianBinaryReader) }, null);

        public static void Preload(AssetsManager manager, string path)
        {
            using (var input = new BinaryReader(File.OpenRead(path)))
            {
                var stream = input.BaseStream;
                byte[] header = input.ReadBytes(20);
                if (header.Length < 20 || BigEndian32(header, 8) != 21 || header[16] != 0) return;
                long end = 20L + BigEndian32(header, 0);
                if (end > stream.Length || end > BigEndian32(header, 12))
                    throw new InvalidDataException("CAB 元数据范围无效：" + path);
                SkipString(input, end);
                Skip(stream, 4, end);
                if (!input.ReadBoolean()) return;
                int types = Count(input);
                bool extendedMaterial = false;
                for (int i = 0; i < types; i++)
                {
                    int cls = input.ReadInt32();
                    Skip(stream, 3 + (cls == 114 ? 32 : 16), end);
                    if (SkipTree(input, end, cls == (int)ClassIDType.Material)) extendedMaterial = true;
                    Skip(stream, 4L * Count(input), end);
                }
                int objects = Count(input);
                if (objects > 0) Align4(stream, end);
                Skip(stream, 20L * objects, end);
                int scripts = Count(input);
                for (int i = 0; i < scripts; i++)
                {
                    Skip(stream, 4, end);
                    Align4(stream, end);
                    Skip(stream, 8, end);
                }
                int externals = Count(input);
                for (int i = 0; i < externals; i++)
                {
                    SkipString(input, end);
                    Skip(stream, 20, end);
                    SkipString(input, end);
                }
                int refs = Count(input);
                if (refs == 0 && !extendedMaterial) return;
                using (var metadata = new MemoryStream())
                using (var output = new BinaryWriter(metadata, System.Text.Encoding.UTF8, true))
                {
                    int prefix = checked((int)stream.Position);
                    stream.Position = 0;
                    output.Write(input.ReadBytes(prefix));
                    var scriptIds = new List<byte[]>();
                    for (int i = 0; i < refs; i++)
                    {
                        int cls = input.ReadInt32();
                        output.Write(cls);
                        output.Write(input.ReadByte());
                        short scriptIndex = input.ReadInt16();
                        output.Write(scriptIndex);
                        byte[] scriptId = cls == 114 || scriptIndex >= 0 ? input.ReadBytes(16) : null;
                        scriptIds.Add(scriptId);
                        if (cls == 114) output.Write(scriptId);
                        long start = stream.Position;
                        Skip(stream, 16, end);
                        SkipTree(input, end);
                        int size = checked((int)(stream.Position - start));
                        stream.Position = start;
                        output.Write(input.ReadBytes(size));
                        SkipString(input, end); // class name
                        SkipString(input, end); // namespace
                        SkipString(input, end); // assembly
                        output.Write(0); // ordinary types carry a dependency array at this position
                    }
                    output.Write(input.ReadBytes(checked((int)(end - stream.Position))));
                    output.Flush();
                    metadata.Position = 0;
                    using (var compatibleReader = new EndianBinaryReader(metadata))
                    {
                        LoadAsset.Invoke(manager, new object[] { path, compatibleReader });
                        var file = manager.assetsFileList.FirstOrDefault(f => string.Equals(f.fullName, path, StringComparison.OrdinalIgnoreCase));
                        if (file == null || file.m_RefTypes.Count != refs)
                            throw new InvalidDataException("无法读取 CAB 托管引用类型表：" + path);
                        // Object byte ranges and resource paths still reference the exact original file.
                        file.reader = new EndianBinaryReader(File.OpenRead(path), EndianType.LittleEndian);
                        for (int i = 0; i < refs; i++) file.m_RefTypes[i].m_ScriptID = scriptIds[i];
                    }
                }
            }
        }

        private static uint BigEndian32(byte[] b, int p)
        {
            return ((uint)b[p] << 24) | ((uint)b[p + 1] << 16) | ((uint)b[p + 2] << 8) | b[p + 3];
        }

        private static int Count(BinaryReader input)
        {
            int n = input.ReadInt32();
            if (n < 0) throw new InvalidDataException("CAB 表项数量无效。");
            return n;
        }

        private static bool SkipTree(BinaryReader input, long end, bool inspectMaterial = false)
        {
            int nodes = Count(input), strings = Count(input);
            Skip(input.BaseStream, 32L * nodes + strings, end);
            if (!inspectMaterial) return false;
            // This custom field lives in the type tree's local string table. This is
            // just a metadata hint. MaterialCompatibility checks the full layout.
            input.BaseStream.Position -= strings;
            return System.Text.Encoding.UTF8.GetString(input.ReadBytes(strings))
                .IndexOf("disabledShaderPassNames\0", StringComparison.Ordinal) >= 0;
        }

        private static void SkipString(BinaryReader input, long end)
        {
            while (input.BaseStream.Position < end) if (input.ReadByte() == 0) return;
            throw new InvalidDataException("CAB 字符串不完整。");
        }

        private static void Align4(Stream s, long end) { Skip(s, (4 - (s.Position & 3)) & 3, end); }

        private static void Skip(Stream s, long size, long end)
        {
            if (size < 0 || size > end - s.Position) throw new InvalidDataException("CAB 元数据字段超出范围。");
            s.Position += size;
        }
    }
}
