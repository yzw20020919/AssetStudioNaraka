using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using AssetStudio;
using Newtonsoft.Json;
using UnityObject = AssetStudio.Object;

namespace NarakaWorker
{
    internal sealed class CatalogItem
    {
        public string Id, Name, Kind, Source, LogicalPath;
        public string[] LogicalPaths;
        [JsonIgnore] public UnityObject Asset;
    }

    internal sealed class AssetCatalog
    {
        public readonly List<CatalogItem> Items = new List<CatalogItem>();

        private static bool IsRawName(string path)
        {
            string name = Path.GetFileName(path);
            return name.EndsWith(".assets", StringComparison.OrdinalIgnoreCase)
                || (name.StartsWith("CAB-", StringComparison.OrdinalIgnoreCase) && !name.Contains("."));
        }

        private static bool IsBundleName(string path)
        {
            string name = Path.GetFileName(path);
            string ext = Path.GetExtension(name).ToLowerInvariant();
            return ext == ".bundle" || ext == ".assetbundle" || ext == ".unity3d"
                || ((name.Length == 16 || name.Length == 32 || name.Length == 64) && name.All(Uri.IsHexDigit));
        }

        private static bool IsUnityFs(string path)
        {
            byte[] expected = { 85, 110, 105, 116, 121, 70, 83, 0 };
            using (var input = File.OpenRead(path))
            {
                foreach (var value in expected) if (input.ReadByte() != value) return false;
                return true;
            }
        }

        // Each UnityFS container owns its internal CAB namespace. Two bundles may contain identical member filenames.
        public static IEnumerable<string[]> SourceGroups(string source)
        {
            if (File.Exists(source))
            {
                if (!IsRawName(source) && !IsUnityFs(source))
                    throw new InvalidDataException("此文件不是标准 UnityFS 包或独立 CAB/.assets。当前版本的游戏专用包格式尚不受支持。");
                yield return new[] { source };
                yield break;
            }
            if (!Directory.Exists(source)) throw new DirectoryNotFoundException("找不到所选资源路径：" + source);
            var raw = new List<string>();
            var bundles = new List<string>();
            foreach (string path in Directory.GetFiles(source).OrderBy(p => p, StringComparer.OrdinalIgnoreCase))
            {
                if (IsRawName(path))
                {
                    if (IsUnityFs(path)) bundles.Add(path);
                    else raw.Add(path);
                }
                else if (IsBundleName(path) && IsUnityFs(path)) bundles.Add(path);
            }
            if (raw.Count == 0 && bundles.Count == 0)
                throw new InvalidDataException("目录中没有可读取的 CAB、.assets 或标准 UnityFS 包。游戏专用容器需先转换为可读资源。");
            if (raw.Count > 0) yield return raw.ToArray();
            foreach (string bundle in bundles) yield return new[] { bundle };
        }

        public AssetCatalog(AssetsManager manager, string[] paths)
        {
            bool bundle = paths.Length == 1 && IsUnityFs(paths[0]);
            if (!bundle)
                foreach (string path in paths)
                {
                    try { SerializedCompatibility.Preload(manager, path); }
                    catch (InvalidDataException ex) { Console.Error.WriteLine(Path.GetFileName(path) + "：" + ex.Message); }
                    catch (IOException ex) { Console.Error.WriteLine(Path.GetFileName(path) + "：" + ex.Message); }
                }
            MaterialCompatibility.LoadFiles(manager, paths);
            var supplied = new HashSet<string>(paths, StringComparer.OrdinalIgnoreCase);
            var files = manager.assetsFileList.Where(f => supplied.Contains(bundle ? f.originalPath : f.fullName)).ToArray();
            if (files.Length == 0) throw new InvalidDataException("AssetStudio 未能读取所选文件中的序列化对象：" + Path.GetFileName(paths[0]));
            var missing = supplied.Except(files.Select(f => bundle ? f.originalPath : f.fullName), StringComparer.OrdinalIgnoreCase).ToArray();
            if (missing.Length > 0)
                Console.Error.WriteLine("未能读取 " + missing.Length + " 个文件：" + string.Join("、", missing.Take(6)));
            var logicalPaths = new Dictionary<UnityObject, List<string>>();
            foreach (var file in files)
            foreach (var ab in file.Objects.OfType<AssetBundle>())
            {
                if (ab.m_Container == null) continue;
                foreach (var entry in ab.m_Container)
                {
                    UnityObject obj;
                    if (!entry.Value.asset.TryGet(out obj)) continue;
                    List<string> aliases;
                    if (!logicalPaths.TryGetValue(obj, out aliases)) logicalPaths.Add(obj, aliases = new List<string>());
                    if (!aliases.Contains(entry.Key, StringComparer.OrdinalIgnoreCase)) aliases.Add(entry.Key);
                }
            }
            foreach (var file in files)
            foreach (var obj in file.Objects)
            {
                string kind, name;
                var game = obj as GameObject;
                if (game != null)
                {
                    if (game.m_Transform == null || !game.m_Transform.m_Father.IsNull || !HasRenderableMesh(game)) continue;
                    kind = "Model";
                    name = game.m_Name;
                }
                else
                {
                    if (obj is Texture2D) kind = "Texture";
                    else if (obj is Material || obj is TreeMaterial) kind = "Material";
                    else if (obj is AnimationClip) kind = "Animation";
                    else continue;
                    name = ((NamedObject)obj).m_Name;
                }
                List<string> aliases;
                logicalPaths.TryGetValue(obj, out aliases);
                string label = bundle ? Path.GetFileName(paths[0]) + "/" + file.fileName : file.fileName;
                Items.Add(new CatalogItem {
                    Id = label + ":" + obj.m_PathID.ToString(CultureInfo.InvariantCulture),
                    Name = string.IsNullOrEmpty(name) ? "(未命名)" : name,
                    Kind = kind, Source = label, LogicalPath = aliases == null ? "" : aliases[0],
                    LogicalPaths = aliases == null ? new string[0] : aliases.ToArray(), Asset = obj
                });
            }
            Items.Sort((a,b) => {
                int n = StringComparer.OrdinalIgnoreCase.Compare(a.Name,b.Name);
                return n != 0 ? n : StringComparer.Ordinal.Compare(a.Id,b.Id);
            });
        }

        private static bool HasRenderableMesh(GameObject root)
        {
            var pending = new Stack<GameObject>();
            var seen = new HashSet<GameObject>();
            pending.Push(root);
            while (pending.Count != 0)
            {
                var node = pending.Pop();
                if (!seen.Add(node)) continue;
                Mesh mesh;
                if (node.m_SkinnedMeshRenderer != null && node.m_SkinnedMeshRenderer.m_Mesh.TryGet(out mesh)) return true;
                if (node.m_MeshRenderer != null && node.m_MeshFilter != null && node.m_MeshFilter.m_Mesh.TryGet(out mesh)) return true;
                if (node.m_Transform == null || node.m_Transform.m_Children == null) continue;
                foreach (var ptr in node.m_Transform.m_Children)
                {
                    Transform child;
                    GameObject go;
                    if (ptr.TryGet(out child) && child.m_GameObject.TryGet(out go)) pending.Push(go);
                }
            }
            return false;
        }
    }
}
