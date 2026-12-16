using System;
using System.Collections.Generic;
using System.Linq;
using AssetStudio;

namespace NarakaWorker
{
    // Keep the FBX geometry, skin and source coordinates unchanged. The FBX
    // exporter can drop secondary UV channels. Copy their values before they
    // become inaccessible and let a downstream reader validate its own order.
    internal static class BillboardChannels
    {
        private static bool Tagged(string name)
        {
            return name != null && name.IndexOf("_billboard", StringComparison.OrdinalIgnoreCase) >= 0;
        }

        private static bool Finite(float value)
        {
            return !float.IsNaN(value) && !float.IsInfinity(value);
        }

        private static bool HasUv(ImportedVertex vertex, int channel)
        {
            return vertex.UV != null && channel < vertex.UV.Length &&
                vertex.UV[channel] != null && vertex.UV[channel].Length == 2 &&
                Finite(vertex.UV[channel][0]) && Finite(vertex.UV[channel][1]);
        }

        private static bool Coincident(Vector3 a, Vector3 b)
        {
            const float tolerance = 1e-6f;
            return Math.Abs(a.X - b.X) <= tolerance && Math.Abs(a.Y - b.Y) <= tolerance &&
                Math.Abs(a.Z - b.Z) <= tolerance;
        }

        public static object Read(ImportedMesh mesh)
        {
            // Some model roots end in _billboard even though most of their
            // children are ordinary mesh objects, including full skirt panels.
            if (!Tagged((mesh.Path ?? "").Split('/').Last()) &&
                !mesh.SubmeshList.Any(s => Tagged(s.Material))) return null;
            var vertices = new List<ImportedVertex>();
            var triangles = new List<int[]>();
            foreach (var sub in mesh.SubmeshList)
            {
                int start = vertices.Count;
                var list = sub.VertexList;
                if (list == null || list.Count % 4 != 0 || sub.FaceList == null ||
                    sub.FaceList.Count != list.Count / 2) return null;
                foreach (var v in list)
                {
                    if (!HasUv(v, 0) || !HasUv(v, 1)) return null;
                    vertices.Add(v);
                }
                foreach (var face in sub.FaceList)
                {
                    int[] tri = face.VertexIndices;
                    if (tri == null || tri.Length != 3 ||
                        tri.Any(i => i < 0 || i >= list.Count) ||
                        !Coincident(list[tri[0]].Vertex, list[tri[1]].Vertex) ||
                        !Coincident(list[tri[0]].Vertex, list[tri[2]].Vertex)) return null;
                    // A valid card must acquire area when expanded by UV1.
                    var a = list[tri[0]].UV[1];
                    var b = list[tri[1]].UV[1];
                    var c = list[tri[2]].UV[1];
                    float det = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
                    if (!Finite(det) || det == 0) return null;
                    triangles.Add(new[] { start + tri[0], start + tri[1], start + tri[2] });
                }
            }
            if (vertices.Count == 0) return null;
            return new {
                VertexCount = vertices.Count,
                IndexSpace = "ModelConverter submesh vertices concatenated in FBX order. Validate UV0 and triangle topology before applying offsets.",
                // AssetStudio's ModelConverter mirrors X for the FBX writer.
                // Reverse that conversion for source Unity-space positions.
                Positions = vertices.Select(v => new[] { -v.Vertex.X, v.Vertex.Y, v.Vertex.Z }).ToArray(),
                UV0 = vertices.Select(v => v.UV[0]).ToArray(),
                UV1 = vertices.Select(v => v.UV[1]).ToArray(),
                UV2 = vertices.All(v => HasUv(v, 2)) ? vertices.Select(v => v.UV[2]).ToArray() : null,
                Triangles = triangles
            };
        }
    }
}
