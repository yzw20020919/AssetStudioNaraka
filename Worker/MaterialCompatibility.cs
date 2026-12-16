using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using AssetStudio;

namespace NarakaWorker
{
    internal sealed class TreeMaterial : NamedObject
    {
        public TreeMaterial(ObjectReader reader) : base(reader) { }
    }

    internal static class MaterialCompatibility
    {
        private static bool PassNameLayout(ObjectInfo info, out int extra, out int props)
        {
            extra = props = -1;
            if (info.classID != (int)ClassIDType.Material || info.serializedType == null) return false;
            var nodes = info.serializedType.m_Nodes;
            if (nodes == null) return false;
            extra = nodes.FindIndex(n => n.m_Level == 1 && n.m_Name == "disabledShaderPassNames" && n.m_Type == "vector");
            props = nodes.FindIndex(n => n.m_Level == 1 && n.m_Name == "m_SavedProperties");
            return extra > 0 && props > extra && nodes.Skip(extra + 1).Take(props - extra - 1).All(n => n.m_Level > 1);
        }

        private static bool DeferMaterial(ObjectInfo info)
        {
            int extra, props;
            return PassNameLayout(info, out extra, out props);
        }

        // AssetStudio 0.15 reads the extra vector as the property sheet, then interprets
        // unrelated bytes as array lengths. Defer only this layout until Restore can
        // parse it with a compatible view. The original object table keeps its order.
        public static void LoadFiles(AssetsManager manager, string[] paths)
        {
            var deferred = new Dictionary<SerializedFile, List<ObjectInfo>>();
            try
            {
                foreach (var file in manager.assetsFileList)
                {
                    if (!file.m_Objects.Any(DeferMaterial)) continue;
                    deferred.Add(file, file.m_Objects);
                    file.m_Objects = file.m_Objects.Where(info => !DeferMaterial(info)).ToList();
                }
                manager.LoadFiles(paths);
            }
            finally
            {
                foreach (var pair in deferred) pair.Key.m_Objects = pair.Value;
            }
            foreach (var file in manager.assetsFileList) Restore(file);
        }

        private static void Restore(SerializedFile file)
        {
            foreach (var info in file.m_Objects)
            {
                if (info.classID != (int)ClassIDType.Material) continue;
                try
                {
                    AssetStudio.Object existing;
                    if (file.ObjectsDic.TryGetValue(info.m_PathID, out existing))
                    {
                        var native = existing as Material;
                        if (native != null)
                        {
                            var corrected = ReadWithPassNames(native, info);
                            if (corrected != null && !SameTextureSlots(native.m_SavedProperties, corrected.m_SavedProperties))
                                native.m_SavedProperties = corrected.m_SavedProperties;
                        }
                        continue;
                    }
                    var source = new ObjectReader(file.reader, file, info);
                    var tree = new TreeMaterial(source);
                    file.AddObject(ReadWithPassNames(tree, info) ?? (AssetStudio.Object)tree);
                }
                catch (Exception error)
                {
                    Console.Error.WriteLine("无法补读材质 " + file.fileName + ":" + info.m_PathID
                        + " — " + error.GetBaseException().Message);
                }
            }
        }

        // Some 2019.4 materials add a second string vector between the disabled passes and
        // the property sheet. Let the existing converter read a compatible view while
        // preserving the unmodified source reader for ToType(), object bytes and PPtr owners.
        private static bool SameTextureSlots(UnityPropertySheet left, UnityPropertySheet right)
        {
            var a = left == null ? null : left.m_TexEnvs;
            var b = right == null ? null : right.m_TexEnvs;
            if (a == null || b == null) return a == b;
            if (a.Length != b.Length) return false;
            for (int i = 0; i < a.Length; i++)
            {
                var x = a[i].Value;
                var y = b[i].Value;
                if (a[i].Key != b[i].Key) return false;
                if (x == null || y == null) { if (x != y) return false; continue; }
                if (!x.m_Scale.Equals(y.m_Scale) || !x.m_Offset.Equals(y.m_Offset)) return false;
                var p = x.m_Texture;
                var q = y.m_Texture;
                if (p == null || q == null) { if (p != q) return false; continue; }
                if (p.m_FileID != q.m_FileID || p.m_PathID != q.m_PathID) return false;
            }
            return true;
        }

        private static Material ReadWithPassNames(NamedObject tree, ObjectInfo info)
        {
            int extra, props;
            if (!PassNameLayout(info, out extra, out props)) return null;
            var nodes = info.serializedType.m_Nodes;
            try
            {
                var source = tree.reader;
                int start = PrefixSize(nodes, extra, source);
                int end = PrefixSize(nodes, props, source);
                byte[] bytes = tree.GetRawData();
                if (start < 0 || start >= end || end >= bytes.Length) return null;
                using (var data = new MemoryStream())
                {
                    data.Write(bytes, 0, start);
                    data.Write(bytes, end, bytes.Length - end);
                    using (var input = new EndianBinaryReader(data, source.endian))
                    {
                        var view = new ObjectInfo { m_PathID = info.m_PathID, byteSize = checked((uint)data.Length),
                            classID = info.classID, typeID = info.typeID, serializedType = info.serializedType };
                        var reader = new ObjectReader(input, tree.assetsFile, view);
                        var material = new Material(reader);
                        if (reader.Position != data.Length) return null;
                        material.reader = source;
                        material.byteSize = info.byteSize;
                        return material;
                    }
                }
            }
            catch (Exception error)
            {
                Console.Error.WriteLine("材质采用原始类型树读取 " + tree.assetsFile.fileName + ":" + tree.m_PathID
                    + " — " + error.GetBaseException().Message);
                return null;
            }
        }

        private static int PrefixSize(List<TypeTreeNode> nodes, int count, ObjectReader source)
        {
            TypeTreeHelper.ReadType(nodes.GetRange(0, count), source);
            return checked((int)(source.Position - source.byteStart));
        }
    }
}
