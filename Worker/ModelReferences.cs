using System;
using System.Collections.Generic;
using System.Linq;
using AssetStudio;

namespace NarakaWorker
{
    internal sealed class ModelReferences
    {
        public List<object> Renderers { get; private set; }
        public object[] Materials { get; private set; }
        public List<object> SharedColorMatches { get; private set; }

        private sealed class MapSlot
        {
            public string Slot, Role, UnityFormat, File;
            public object Texture, Scale, Offset;
            internal Texture2D Source;
        }

        // Convert material texture names to the exact safe sibling filenames
        // written by AssetExport. Do not merge ambiguous names across CABs.
        private readonly Dictionary<string, List<MapSlot>> bySource =
            new Dictionary<string, List<MapSlot>>(StringComparer.Ordinal);

        private static string Role(string slot, string source)
        {
            if (slot == "_MainTex" || slot == "_BaseMap") return "BaseColor";
            if (slot == "_BumpMap" || slot == "_NormalMap") return "Normal";
            if (slot == "_SpecGlossMap" && source.EndsWith("_mrav", StringComparison.OrdinalIgnoreCase)) return "MRAV";
            if (slot == "_TillingChannelMask") return "DetailMask";
            if (slot == "_AdvIDTex" || slot == "_MaskTexture" || slot == "_ClothFeatureTexture") return "Mask";
            if (slot == "_EmissionMap") return "Emission";
            return "Other";
        }

        private void Track(string sourceName, MapSlot map)
        {
            List<MapSlot> slots;
            if (!bySource.TryGetValue(sourceName, out slots))
                bySource.Add(sourceName, slots = new List<MapSlot>());
            slots.Add(map);
        }

        public object BindImage(string sourceName, string file)
        {
            List<MapSlot> slots;
            string format = null, role = null;
            int? width = null, height = null;
            if (bySource.TryGetValue(sourceName, out slots) && slots.All(m => m.Source == slots[0].Source))
            {
                var source = slots[0].Source;
                if (source != null)
                {
                    width = source.m_Width;
                    height = source.m_Height;
                    format = source.m_TextureFormat.ToString();
                }
                role = slots.All(m => m.Role == slots[0].Role) ? slots[0].Role : "Other";
                foreach (var m in slots) m.File = file;
            }
            return new { SourceName = sourceName, File = file, UnityFormat = format, Role = role, Width = width, Height = height };
        }

        private static float? Number(UnityPropertySheet props, string key)
        {
            if (props == null || props.m_Floats == null) return null;
            foreach (var pair in props.m_Floats)
                if (pair.Key == key) return pair.Value;
            return null;
        }

        // Unity file IDs are relative to the object storing the pointer.
        // Keep them even when the referenced CAB is absent from the user's input.
        private static object Describe<T>(SerializedFile owner, PPtr<T> pointer, T resolved) where T : AssetStudio.Object
        {
            if (pointer == null) return null;
            string target = resolved == null ? null : resolved.assetsFile.fileName;
            if (target == null && pointer.m_FileID == 0) target = owner.fileName;
            if (target == null && pointer.m_FileID > 0 && owner.m_Externals != null && pointer.m_FileID <= owner.m_Externals.Count)
                target = owner.m_Externals[pointer.m_FileID - 1].fileName;
            var named = resolved as NamedObject;
            return new {
                FileId = pointer.m_FileID, PathId = pointer.m_PathID.ToString(),
                TargetFile = target, Name = named == null ? null : named.m_Name,
                Status = pointer.IsNull ? "empty" : resolved == null ? "unresolved" : "resolved"
            };
        }

        public static ModelReferences Read(GameObject root, Dictionary<SkinnedMeshRenderer, Renderer> applied, ModelConverter model)
        {
            var result = new ModelReferences();
            var sharedSlots = new Dictionary<Material, MapSlot>();
            var renderers = new List<object>();
            var materials = new Dictionary<Material, object>();
            var pending = new Stack<KeyValuePair<GameObject, string>>();
            var seen = new HashSet<GameObject>();
            pending.Push(new KeyValuePair<GameObject, string>(root, root.m_Name));
            while (pending.Count != 0)
            {
                var node = pending.Pop();
                var go = node.Key;
                if (!seen.Add(go)) continue;
                foreach (var renderer in new Renderer[] { go.m_MeshRenderer, go.m_SkinnedMeshRenderer })
                {
                    if (renderer == null) continue;
                    var skinned = renderer as SkinnedMeshRenderer;
                    var meshRef = skinned != null ? skinned.m_Mesh : go.m_MeshFilter == null ? null : go.m_MeshFilter.m_Mesh;
                    Mesh mesh = null;
                    if (meshRef != null) meshRef.TryGet(out mesh);
                    // Keep the FBX object's original slots and distinguish those actually
                    // bound from the prefab, including external texture file references.
                    Renderer slotOwner = renderer;
                    if (skinned != null && applied.ContainsKey(skinned)) slotOwner = applied[skinned];
                    var slots = new List<object>();
                    if (slotOwner.m_Materials != null)
                    foreach (var materialRef in slotOwner.m_Materials)
                    {
                        Material mat = null;
                        if (materialRef != null) materialRef.TryGet(out mat);
                        slots.Add(Describe(slotOwner.assetsFile, materialRef, mat));
                        if (mat == null || materials.ContainsKey(mat)) continue;
                        var maps = new List<object>();
                        var props = mat.m_SavedProperties;
                        if (props != null && props.m_TexEnvs != null)
                        foreach (var property in props.m_TexEnvs)
                        {
                            var env = property.Value;
                            if (env == null) continue;
                            Texture tex = null;
                            if (env.m_Texture != null) env.m_Texture.TryGet(out tex);
                            var image = tex as Texture2D;
                            var map = new MapSlot {
                                Slot = property.Key, Texture = Describe(mat.assetsFile, env.m_Texture, tex),
                                Scale = env.m_Scale, Offset = env.m_Offset, Source = image,
                                UnityFormat = image == null ? null : image.m_TextureFormat.ToString(),
                                Role = Role(property.Key, image == null ? "" : image.m_Name ?? "")
                            };
                            maps.Add(map);
                            if (image != null && !string.IsNullOrEmpty(image.m_Name))
                                result.Track(image.m_Name + ".png", map);
                            else if (property.Key == "_MainTex") sharedSlots[mat] = map;
                        }
                        materials[mat] = new {
                            File = mat.assetsFile.fileName, PathId = mat.m_PathID.ToString(), Name = mat.m_Name,
                            TextureSlots = maps, Cutoff = Number(props, "_Cutoff"), Mode = Number(props, "_Mode"),
                            Floats = props == null ? null : props.m_Floats, Colors = props == null ? null : props.m_Colors
                        };
                    }
                    renderers.Add(new {
                        Node = node.Value, File = renderer.assetsFile.fileName, PathId = renderer.m_PathID.ToString(),
                        Mesh = Describe(renderer.assetsFile, meshRef, mesh),
                        MaterialSlots = slotOwner == renderer ? slots : (renderer.m_Materials ?? new PPtr<Material>[0])
                            .Select(p => Describe(renderer.assetsFile, p, (Material)null)).ToList(),
                        AppliedMaterialSlots = slotOwner == renderer ? null : slots
                    });
                }
                if (go.m_Transform == null || go.m_Transform.m_Children == null) continue;
                foreach (var childRef in go.m_Transform.m_Children.Reverse())
                {
                    Transform transform;
                    GameObject child;
                    if (childRef.TryGet(out transform) && transform.m_GameObject.TryGet(out child))
                        pending.Push(new KeyValuePair<GameObject, string>(child, node.Value + "/" + child.m_Name));
                }
            }
            result.Renderers = renderers;
            result.Materials = materials.Values.ToArray();
            result.SharedColorMatches = SharedColors.Apply(model, materials.Keys, (material, name) => {
                MapSlot map;
                if (sharedSlots.TryGetValue(material, out map)) result.Track(name, map);
            });
            string body = SharedColors.AttachS1Body(root, model);
            if (body != null)
            {
                var map = new MapSlot {
                    Slot = "_MainTex", Role = "BaseColor", Scale = new Vector2(1, 1), Offset = Vector2.Zero,
                    Texture = new { TargetFile = SharedColors.BodyTextureCab, PathId = SharedColors.BodyTextureId,
                        Name = "female_body01_d", Status = "registry" }
                };
                result.Track(body, map);
                result.Materials = result.Materials.Concat(new object[] { new {
                    File = "CAB-5398f91c8d78e26a9f723feeea69e151", PathId = "5487863331224306465",
                    Name = "female_Body", IsFallback = true, TextureSlots = new[] { map },
                    Floats = new object[0], Colors = new object[0]
                } }).ToArray();
                result.SharedColorMatches.Add(new { Material = "female_Body", Slot = "_MainTex",
                    TargetFile = SharedColors.BodyTextureCab, PathId = SharedColors.BodyTextureId,
                    SourceName = body, Reason = "S1VerifiedMaterialPointer" });
            }
            return result;
        }
    }
}
