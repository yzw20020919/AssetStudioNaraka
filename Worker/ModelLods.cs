using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.RegularExpressions;
using AssetStudio;

namespace NarakaWorker
{
    internal sealed class ModelLods
    {
        private readonly string mode;
        private readonly string form;

        private ModelLods(string mode, string form)
        {
            this.mode = mode ?? "highest";
            this.form = form ?? (this.mode == "all" ? "all" : "a");
        }

        private static bool HasForms(string name)
        {
            const string dual = "ch_f_japan_yaodaoji_lv_ss1";
            return string.Equals(name, dual, StringComparison.OrdinalIgnoreCase) ||
                string.Equals(name, dual + "_ui", StringComparison.OrdinalIgnoreCase);
        }

        public string FileSuffix(string name)
        {
            string part = HasForms(name) ? "_" + form.ToUpperInvariant() : "";
            return mode == "highest" ? part : part + "_LOD" + mode.ToUpperInvariant();
        }

        public static bool TryParse(string[] args, out ModelLods options)
        {
            options = null;
            string mode = null, form = null;
            for (int i = 4; i < args.Length; i += 2)
            {
                if (i + 1 == args.Length) return false;
                string value = args[i + 1].ToLowerInvariant();
                if (args[i] == "--lod" && mode == null && new[] { "highest", "0", "1", "2", "3", "all" }.Contains(value))
                    mode = value;
                else if (args[i] == "--form" && form == null && new[] { "a", "b", "all" }.Contains(value))
                    form = value;
                else return false;
            }
            options = new ModelLods(mode, form);
            return true;
        }

        // Renderers on other transform branches and separately numbered parts (body02_01)
        // stay independent. The _cb/_cf variant can carry levels 0/1 of an untagged _L2/_L3.
        private static readonly Regex LevelSuffix = new Regex(@"_(?:lm1|l(?:od)?[0-9])$",
            RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);
        private static readonly Regex VariantSuffix = new Regex(@"_(?:cb|cf)$",
            RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

        private sealed class Part
        {
            public readonly GameObject Node;
            public readonly SkinnedMeshRenderer Skin;
            public readonly MeshRenderer Renderer;
            public readonly Mesh Mesh;
            public readonly string Component;
            public string LodGroup;
            public readonly string Variant;
            public readonly int Level;
            public readonly bool IsSimulation;
            public readonly bool IsEffect;
            public readonly string Form;
            public bool Selected;

            public Part(GameObject node, Mesh mesh, bool hasForms)
            {
                Node = node;
                Mesh = mesh;
                Skin = node.m_SkinnedMeshRenderer;
                Renderer = node.m_MeshRenderer;
                var name = node.m_Name ?? "";
                var suffix = LevelSuffix.Match(name);
                if (suffix.Success)
                {
                    Level = suffix.Value.Equals("_lm1", StringComparison.OrdinalIgnoreCase)
                        ? -1 : name[name.Length - 1] - '0';
                    name = name.Substring(0, suffix.Index);
                }
                IsSimulation = name.EndsWith("_sim", StringComparison.OrdinalIgnoreCase);
                Variant = VariantSuffix.Match(name).Value.ToLowerInvariant();
                Component = name.Substring(0, name.Length - Variant.Length);
                LodGroup = Component;
                IsEffect = name.StartsWith("fx_", StringComparison.OrdinalIgnoreCase);
                // _01 suffixes on other costumes can be ordinary accessories.
                if (hasForms) Form = Component.EndsWith("_01", StringComparison.Ordinal) ? "b" : "a";
            }

            public void SetVisible(bool visible)
            {
                Node.m_SkinnedMeshRenderer = visible ? Skin : null;
                Node.m_MeshRenderer = visible ? Renderer : null;
            }
        }

        private static Mesh GetMesh(GameObject node)
        {
            Mesh mesh;
            if (node.m_SkinnedMeshRenderer != null && node.m_SkinnedMeshRenderer.m_Mesh.TryGet(out mesh))
                return mesh;
            return node.m_MeshRenderer != null && node.m_MeshFilter != null &&
                node.m_MeshFilter.m_Mesh.TryGet(out mesh) ? mesh : null;
        }

        // On the S1 costume, the L1 skirt has fewer, already expanded ornaments.
        // These are the fallback for _billboard, not replacements for the _cb fabric.
        // Ordinary accessories elsewhere also use _01, so do not strip it globally.
        private static void PairSkirtOrnaments(string modelName, Part[] parts)
        {
            const string s1 = "ch_f_ming_fengzhao_lv_s1_billboard";
            if (!string.Equals(modelName, s1, StringComparison.OrdinalIgnoreCase) &&
                !string.Equals(modelName, s1 + "_ui", StringComparison.OrdinalIgnoreCase)) return;
            foreach (var siblings in parts.GroupBy(p => new {
                p.Node.assetsFile, p.Node.m_Transform.m_Father.m_FileID, p.Node.m_Transform.m_Father.m_PathID
            }))
            foreach (string stem in new[] { "cloth01", "cloth02" })
            {
                var low = siblings.Where(p => p.Node.m_Name == stem + "_01_L1").ToArray();
                var high = siblings.Where(p => p.Node.m_Name == stem + "_billboard").ToArray();
                if (low.Length != 1 || high.Length != 1 ||
                    !siblings.Any(p => p.Node.m_Name == stem + "_cb") ||
                    !siblings.Any(p => p.Node.m_Name == stem + "_cb_L1")) continue;
                var mesh = low[0].Mesh;
                if (mesh.m_VertexCount >= high[0].Mesh.m_VertexCount || mesh.m_VertexCount % 4 != 0 ||
                    mesh.m_Indices == null || mesh.m_Indices.Count != mesh.m_VertexCount / 4 * 6 ||
                    high[0].Mesh.m_UV1 == null) continue;
                low[0].LodGroup = high[0].Component;
            }
        }

        private void Select(Part[] parts)
        {
            var requested = parts.Where(p => form == "all" || p.Form == null || p.Form == form);
            if (mode == "all")
            {
                foreach (var part in requested) part.Selected = true;
                return;
            }

            // _lm1 is the additional high-detail level used by hair and scalp.
            // For an explicit missing level, prefer the closer level, then the finer of a tie.
            int target = mode == "highest" ? -1 : int.Parse(mode);
            var visible = requested.Where(p => !p.IsSimulation && !(p.Form != null && p.IsEffect));
            if (!visible.Any()) visible = requested;
            foreach (var group in visible.GroupBy(p => new {
                p.Node.assetsFile, p.Node.m_Transform.m_Father.m_FileID,
                p.Node.m_Transform.m_Father.m_PathID, p.LodGroup
            }))
            {
                int level = group.Select(p => p.Level).OrderBy(l => Math.Abs(l - target)).ThenBy(l => l).First();
                // In prefabs the _cf variant may redraw the identical _cb mesh with
                // a different cloth material. Keep both if they have distinct meshes.
                foreach (var part in group.Where(p => p.Level == level))
                    part.Selected = part.Variant != "_cf" ||
                        !group.Any(p => p.Level == level && p.Variant == "_cb" && p.Mesh == part.Mesh);
            }
        }

        public ModelConverter Convert(CatalogItem item, out object selection,
            out ModelReferences dependencies, out List<object> bindings)
        {
            var root = (GameObject)item.Asset;
            bool hasForms = HasForms(root.m_Name);
            var parts = (from node in PrefabMaterials.Hierarchy(root)
                         let mesh = GetMesh(node)
                         where mesh != null && mesh.m_VertexCount > 0
                         select new Part(node, mesh, hasForms)).ToArray();
            PairSkirtOrnaments(root.m_Name, parts);
            Select(parts);
            selection = new {
                Mode = mode,
                Form = hasForms ? form : null,
                SourceRenderers = parts.Length,
                SelectedRenderers = parts.Count(p => p.Selected),
                Parts = parts.Select(p => new {
                    Name = p.Node.m_Name, File = p.Node.assetsFile.fileName, PathId = p.Node.m_PathID.ToString(),
                    ParentTransformPathId = p.Node.m_Transform.m_Father.m_PathID.ToString(),
                    p.Component, p.LodGroup, p.Level, p.IsSimulation, p.IsEffect, p.Form, p.Selected
                }).ToArray()
            };

            // Limit only renderer references during conversion. All transforms, bones and children
            // are retained. Restore the in-memory catalog even if the FBX conversion fails.
            var excluded = parts.Where(p => !p.Selected).ToArray();
            try
            {
                foreach (var part in excluded) part.SetVisible(false);
                return PrefabMaterials.Convert(item, out bindings, out dependencies);
            }
            finally
            {
                foreach (var part in excluded) part.SetVisible(true);
            }
        }
    }
}
