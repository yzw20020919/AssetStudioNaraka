using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.CompilerServices;
using AssetStudio;

namespace NarakaWorker
{
    internal static class PrefabMaterials
    {
        private sealed class Candidate
        {
            public string Prefab, Node;
            public Renderer Renderer;
            public string[] Slots;
            public bool PartialMesh;
        }

        // Object identity includes the owning serialized file. Two CABs may reuse a PathID.
        private static readonly ConditionalWeakTable<AssetsManager, Dictionary<Mesh, List<Candidate>>> indexes =
            new ConditionalWeakTable<AssetsManager, Dictionary<Mesh, List<Candidate>>>();

        internal static IEnumerable<GameObject> Hierarchy(GameObject root)
        {
            var pending = new Stack<GameObject>();
            var seen = new HashSet<GameObject>();
            pending.Push(root);
            while (pending.Count != 0)
            {
                var node = pending.Pop();
                if (!seen.Add(node)) continue;
                yield return node;
                if (node.m_Transform == null || node.m_Transform.m_Children == null) continue;
                foreach (var ptr in node.m_Transform.m_Children)
                {
                    Transform t;
                    GameObject child;
                    if (ptr.TryGet(out t) && t.m_GameObject.TryGet(out child)) pending.Push(child);
                }
            }
        }

        private static bool HasReference(PPtr<Material>[] slots)
        {
            return slots != null && slots.Any(p => p != null && !p.IsNull);
        }

        private static string SlotId(SerializedFile owner, PPtr<Material> pointer)
        {
            if (pointer == null || pointer.IsNull) return "";
            string file = owner.fileName;
            if (pointer.m_FileID != 0)
                file = pointer.m_FileID > 0 && owner.m_Externals != null && pointer.m_FileID <= owner.m_Externals.Count
                    ? owner.m_Externals[pointer.m_FileID - 1].fileName
                    : file + "#" + pointer.m_FileID.ToString(CultureInfo.InvariantCulture);
            return file + ":" + pointer.m_PathID.ToString(CultureInfo.InvariantCulture);
        }

        private static void AddCandidate(Dictionary<Mesh, List<Candidate>> index, string prefab, string node, Renderer renderer, PPtr<Mesh> pointer)
        {
            Mesh mesh;
            if (renderer == null || !HasReference(renderer.m_Materials) || pointer == null || !pointer.TryGet(out mesh)) return;
            var slots = renderer.m_Materials.Select(p => SlotId(renderer.assetsFile, p)).ToArray();
            var batch = renderer.m_StaticBatchInfo;
            bool partial = renderer.m_SubsetIndices != null && renderer.m_SubsetIndices.Length > 0 ||
                batch != null && batch.subMeshCount > 0 &&
                (batch.firstSubMesh != 0 || mesh.m_SubMeshes == null || batch.subMeshCount != mesh.m_SubMeshes.Length);
            List<Candidate> matches;
            if (!index.TryGetValue(mesh, out matches))
                index.Add(mesh, matches = new List<Candidate>());
            matches.Add(new Candidate { Prefab = prefab, Node = node, Renderer = renderer, Slots = slots, PartialMesh = partial });
        }

        private static Dictionary<Mesh, List<Candidate>> BuildIndex(AssetsManager manager)
        {
            var result = new Dictionary<Mesh, List<Candidate>>();
            var prefabs = new HashSet<GameObject>();
            foreach (var file in manager.assetsFileList)
            foreach (var bundle in file.Objects.OfType<AssetBundle>())
            {
                if (bundle.m_Container == null) continue;
                foreach (var entry in bundle.m_Container)
                {
                    if (entry.Key == null || !entry.Key.EndsWith(".prefab", StringComparison.OrdinalIgnoreCase)) continue;
                    AssetStudio.Object asset;
                    if (!entry.Value.asset.TryGet(out asset)) continue;
                    var prefab = asset as GameObject;
                    if (prefab == null || !prefabs.Add(prefab)) continue;
                    foreach (var node in Hierarchy(prefab))
                    {
                        if (node.m_SkinnedMeshRenderer != null)
                            AddCandidate(result, entry.Key, node.m_Name, node.m_SkinnedMeshRenderer, node.m_SkinnedMeshRenderer.m_Mesh);
                        if (node.m_MeshFilter != null)
                            AddCandidate(result, entry.Key, node.m_Name, node.m_MeshRenderer, node.m_MeshFilter.m_Mesh);
                    }
                }
            }
            return result;
        }

        private static Material Resolve(PPtr<Material> pointer)
        {
            Material material;
            return pointer != null && !pointer.IsNull && pointer.TryGet(out material) ? material : null;
        }

        // For this archive we verified both the S1 prefab's external body
        // material pointer and that material's _MainTex in their owning CABs.
        // Do not infer missing skins from a generic "body" object name.
        internal static IEnumerable<string> MissingS1Bodies(GameObject root)
        {
            const string source = "CAB-ea2fdea91947129e20f7a2c84e831c51";
            const string expected = "CAB-5398f91c8d78e26a9f723feeea69e151:5487863331224306465";
            if (!source.Equals(root.assetsFile.fileName, StringComparison.OrdinalIgnoreCase) ||
                root.m_Name != "ch_f_ming_fengzhao_lv_s1_billboard" ||
                (root.m_PathID != -7070155674098988272L && root.m_PathID != 5132924955415223232L)) yield break;
            var index = indexes.GetValue(root.assetsFile.assetsManager, BuildIndex);
            foreach (var node in Hierarchy(root))
            {
                var renderer = node.m_SkinnedMeshRenderer;
                Mesh mesh;
                if (renderer == null || renderer.m_Mesh == null || !renderer.m_Mesh.TryGet(out mesh) ||
                    !(node.m_Name == "body" || node.m_Name == "body_L1" ||
                      node.m_Name == "body_L2" || node.m_Name == "body_L3")) continue;
                if (!HasReference(renderer.m_Materials))
                {
                    List<Candidate> matches;
                    if (!index.TryGetValue(mesh, out matches)) continue;
                    var exact = matches.Where(c => c.Node == node.m_Name &&
                        Path.GetFileNameWithoutExtension(c.Prefab) == root.m_Name && !c.PartialMesh).ToArray();
                    if (exact.Length != 1) continue;
                    var candidate = exact[0].Renderer as SkinnedMeshRenderer;
                    if (candidate == null) continue;
                    renderer = candidate;
                }
                var slots = renderer.m_Materials;
                if (slots.Length == 1 && expected.Equals(SlotId(renderer.assetsFile, slots[0]), StringComparison.OrdinalIgnoreCase) &&
                    Resolve(slots[0]) == null) yield return root.m_Name + "/" + node.m_Name;
            }
        }

        private static ModelConverter ConvertWithBindings(GameObject root, List<object> report,
            Dictionary<SkinnedMeshRenderer, Renderer> applied)
        {
            var nodes = Hierarchy(root).ToArray();
            var renderers = nodes.Select(g => g.m_SkinnedMeshRenderer).Where(r => r != null).ToArray();
            if (renderers.All(r => HasReference(r.m_Materials))) return new ModelConverter(root, "PNG", null);
            var original = new Dictionary<SkinnedMeshRenderer, PPtr<Material>[]>();
            var proposed = new Dictionary<SkinnedMeshRenderer, object>();
            var index = indexes.GetValue(root.assetsFile.assetsManager, BuildIndex);
            try
            {
                foreach (var renderer in renderers)
                {
                    Mesh mesh;
                    List<Candidate> matches;
                    if (HasReference(renderer.m_Materials) || renderer.m_Mesh == null || !renderer.m_Mesh.TryGet(out mesh)
                        || !index.TryGetValue(mesh, out matches)) continue;
                    // A gameplay prefab and its _ui preview often bind different materials to
                    // the very same Mesh. The _cb and _cf renderers can also reuse one
                    // Mesh. Keep equally specific but conflicting matches unresolved.
                    var exact = matches.Where(c => string.Equals(Path.GetFileNameWithoutExtension(c.Prefab),
                        root.m_Name, StringComparison.OrdinalIgnoreCase)).ToList();
                    GameObject node;
                    renderer.m_GameObject.TryGet(out node);
                    var sameNode = exact.Where(c => node != null && c.Node == node.m_Name).ToList();
                    var relevant = sameNode.Count > 0 ? sameNode : exact.Count > 0 ? exact : matches;
                    var match = relevant[0];
                    var conflict = relevant.FirstOrDefault(c => !c.Slots.SequenceEqual(match.Slots, StringComparer.OrdinalIgnoreCase));
                    var source = new {
                        MeshFile = mesh.assetsFile.fileName, MeshPathId = mesh.m_PathID.ToString(),
                        RendererFile = renderer.assetsFile.fileName, RendererPathId = renderer.m_PathID.ToString(),
                        Prefab = match.Prefab, PrefabFile = match.Renderer.assetsFile.fileName,
                        ExactPrefab = exact.Count > 0, PrefabNode = match.Node,
                        PrefabRendererPathId = match.Renderer.m_PathID.ToString(), MaterialIds = match.Slots
                    };
                    if (conflict != null)
                    {
                        report.Add(new { Status = "conflicting", Source = source, AlternativePrefab = conflict.Prefab });
                        continue;
                    }
                    var slots = match.Renderer.m_Materials;
                    if (relevant.Any(c => c.PartialMesh) || mesh.m_SubMeshes == null || slots.Length != mesh.m_SubMeshes.Length ||
                        slots.Any(p => Resolve(p) == null))
                    {
                        report.Add(new { Status = "incomplete", Source = source });
                        continue;
                    }
                    original.Add(renderer, renderer.m_Materials);
                    // Each PPtr retains its prefab's owning file for external file-ID resolution.
                    renderer.m_Materials = slots;
                    applied.Add(renderer, match.Renderer);
                    proposed.Add(renderer, source);
                }
                // ModelConverter identifies FBX materials by name. Never collapse distinct Unity materials.
                var namesInUse = nodes.SelectMany(g => new Renderer[] { g.m_SkinnedMeshRenderer, g.m_MeshRenderer })
                    .Where(r => r != null && r.m_Materials != null).SelectMany(r => r.m_Materials)
                    .Select(Resolve).Where(m => m != null).Distinct().GroupBy(m => m.m_Name);
                var collisions = new HashSet<string>(namesInUse.Where(g => g.Skip(1).Any()).Select(g => g.Key));
                foreach (var pair in proposed.ToArray())
                    if (pair.Key.m_Materials.Any(p => collisions.Contains(Resolve(p).m_Name)))
                    {
                        pair.Key.m_Materials = original[pair.Key];
                        original.Remove(pair.Key);
                        proposed.Remove(pair.Key);
                        applied.Remove(pair.Key);
                        report.Add(new { Status = "duplicate_material_name", Source = pair.Value });
                    }
                if (original.Count > 0)
                {
                    try
                    {
                        var model = new ModelConverter(root, "PNG", null);
                        if (model.TextureList.Any(t => t.Data == null || t.Data.Length == 0))
                            throw new System.IO.InvalidDataException("缺少材质所需的像素数据。");
                        foreach (var source in proposed.Values) report.Add(new { Status = "applied", Source = source });
                        return model;
                    }
                    catch (Exception ex)
                    {
                        if (ex is OutOfMemoryException) throw;
                        applied.Clear();
                        foreach (var source in proposed.Values)
                            report.Add(new { Status = "conversion_failed", Source = source, Error = ex.GetBaseException().Message });
                    }
                }
            }
            finally
            {
                foreach (var entry in original) entry.Key.m_Materials = entry.Value;
            }
            return new ModelConverter(root, "PNG", null);
        }

        public static ModelConverter Convert(CatalogItem item, out List<object> bindings, out ModelReferences dependencies)
        {
            bindings = new List<object>();
            var root = (GameObject)item.Asset;
            var paths = item.LogicalPaths ?? new[] { item.LogicalPath };
            var applied = new Dictionary<SkinnedMeshRenderer, Renderer>();
            var model = paths.Any(p => p != null && p.EndsWith(".fbx", StringComparison.OrdinalIgnoreCase))
                ? ConvertWithBindings(root, bindings, applied) : new ModelConverter(root, "PNG", null);
            dependencies = ModelReferences.Read(root, applied, model);
            return model;
        }
    }
}
