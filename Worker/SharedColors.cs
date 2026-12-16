using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using AssetStudio;
using Newtonsoft.Json;

namespace NarakaWorker
{
    // A standalone CAB can refer to shared diffuse maps in a different CAB.
    // Use the supplied registry only for unresolved _MainTex pointers.
    internal static class SharedColors
    {
        private static readonly string directory = FindDirectory();
        private static readonly Dictionary<string, string> files = LoadIndex();

        private static string FindDirectory()
        {
            var worker = new DirectoryInfo(AppDomain.CurrentDomain.BaseDirectory);
            if (worker.Name.Equals("bin", StringComparison.OrdinalIgnoreCase) && worker.Parent != null)
                worker = worker.Parent;
            return Path.GetFullPath(Path.Combine(worker.FullName, "..", "FaceProfiles", "shared_colors"));
        }

        private static Dictionary<string, string> LoadIndex()
        {
            var result = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            string index = Path.Combine(directory, "index.json");
            if (!File.Exists(index)) return result;
            try
            {
                var entries = JsonConvert.DeserializeObject<Dictionary<string, string>>(File.ReadAllText(index));
                if (entries != null)
                    foreach (var pair in entries)
                        if (!string.IsNullOrEmpty(pair.Value) && pair.Value.IndexOfAny(Path.GetInvalidFileNameChars()) < 0 &&
                            pair.Value.EndsWith(".png", StringComparison.OrdinalIgnoreCase))
                            result[pair.Key] = pair.Value;
            }
            catch (JsonException ex) { Console.Error.WriteLine(ex.Message); }
            catch (IOException ex) { Console.Error.WriteLine(ex.Message); }
            catch (UnauthorizedAccessException ex) { Console.Error.WriteLine(ex.Message); }
            return result;
        }

        private static string Attach(ModelConverter model, string file)
        {
            string path = Path.Combine(directory, file);
            if (!File.Exists(path)) return null;
            byte[] bytes;
            try { bytes = File.ReadAllBytes(path); }
            catch (IOException) { return null; }
            catch (UnauthorizedAccessException) { return null; }
            if (!bytes.Take(8).SequenceEqual(new byte[] { 137, 80, 78, 71, 13, 10, 26, 10 })) return null;
            string name = file;
            for (int n = 1; model.TextureList.Any(t => string.Equals(t.Name, name, StringComparison.OrdinalIgnoreCase)); n++)
                name = "shared_" + n + "_" + file;
            using (var data = new MemoryStream(bytes)) model.TextureList.Add(new ImportedTexture(data, name));
            return name;
        }

        internal const string BodyTextureCab = "CAB-9b19aaab47b044427b948ab46df5762f";
        internal const string BodyTextureId = "-367321471771861468";

        public static string AttachS1Body(GameObject root, ModelConverter model)
        {
            string file;
            if (!files.TryGetValue(BodyTextureCab + ":" + BodyTextureId, out file) ||
                model.MaterialList.Any(m => m.Name == "female_Body")) return null;
            var paths = new HashSet<string>(PrefabMaterials.MissingS1Bodies(root), StringComparer.Ordinal);
            var meshes = model.MeshList.Where(m => paths.Contains(m.Path) && m.SubmeshList.Count == 1 &&
                string.IsNullOrEmpty(m.SubmeshList[0].Material)).ToArray();
            if (meshes.Length == 0) return null;
            string name = Attach(model, file);
            if (name == null) return null;
            model.MaterialList.Add(new ImportedMaterial {
                Name = "female_Body", Diffuse = new Color(1, 1, 1, 1),
                Textures = new List<ImportedMaterialTexture> {
                    new ImportedMaterialTexture { Name = name, Dest = 0, Scale = new Vector2(1, 1), Offset = Vector2.Zero }
                }
            });
            foreach (var mesh in meshes) mesh.SubmeshList[0].Material = "female_Body";
            return name;
        }

        public static List<object> Apply(ModelConverter model, IEnumerable<Material> materials,
            Action<Material, string> onAttach)
        {
            var attached = new List<object>();
            if (files.Count == 0) return attached;
            var images = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            foreach (var group in materials.GroupBy(m => m.m_Name))
            {
                if (group.Skip(1).Any()) continue;
                var mat = group.First();
                var props = mat.m_SavedProperties;
                if (props == null || props.m_TexEnvs == null) continue;
                var env = props.m_TexEnvs.Where(p => p.Key == "_MainTex").Select(p => p.Value).FirstOrDefault();
                if (env == null || env.m_Texture == null || env.m_Texture.IsNull) continue;
                var ptr = env.m_Texture;
                var externals = mat.assetsFile.m_Externals;
                Texture texture;
                if (ptr.m_FileID <= 0 || externals == null || ptr.m_FileID > externals.Count || ptr.TryGet(out texture)) continue;
                string target = externals[ptr.m_FileID - 1].fileName;
                string id = target + ":" + ptr.m_PathID;
                string file;
                if (!files.TryGetValue(id, out file)) continue;
                var imported = model.MaterialList.FirstOrDefault(m => m.Name == mat.m_Name);
                if (imported == null || imported.Textures != null && imported.Textures.Any(t => t.Dest == 0)) continue;
                string name;
                if (!images.TryGetValue(id, out name))
                {
                    name = Attach(model, file);
                    if (name == null) continue;
                    images.Add(id, name);
                }
                if (imported.Textures == null) imported.Textures = new List<ImportedMaterialTexture>();
                imported.Textures.Add(new ImportedMaterialTexture { Name = name, Dest = 0, Offset = env.m_Offset, Scale = env.m_Scale });
                onAttach(mat, name);
                attached.Add(new { Material = mat.m_Name, Slot = "_MainTex", TargetFile = target,
                    PathId = ptr.m_PathID.ToString(), SourceName = name });
            }
            return attached;
        }
    }
}
