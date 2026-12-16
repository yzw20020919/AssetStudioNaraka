using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using AssetStudio;

namespace NarakaWorker
{
    internal static class SkinExport
    {
        // Indices refer to the ModelConverter structures consumed by the native FBX exporter.
        public static object Save(ModelConverter model, string folder, string basename, out long rows)
        {
            int slots = 0;
            foreach (var mesh in model.MeshList)
            {
                if (mesh.BoneList == null || mesh.BoneList.Count == 0) continue;
                foreach (var sub in mesh.SubmeshList)
                foreach (var v in sub.VertexList)
                {
                    if (v.Weights == null || v.BoneIndices == null) continue;
                    slots = Math.Max(slots, Math.Max(v.Weights.Length, v.BoneIndices.Length));
                }
            }
            var meshes = new List<object>();
            rows = 0;
            string weightFile = slots == 0 ? null : basename + ".weights.csv";
            using (var writer = weightFile == null ? null : new StreamWriter(Path.Combine(folder, weightFile), false, new UTF8Encoding(true)))
            {
                if (writer != null)
                {
                    writer.Write("MeshIndex,SubmeshIndex,VertexIndex");
                    for (int j = 0; j < slots; j++) writer.Write(",BoneIndex{0},Weight{0}", j);
                    writer.WriteLine();
                }
                for (int i = 0; i < model.MeshList.Count; i++)
                {
                    var mesh = model.MeshList[i];
                    var bones = new List<object>();
                    for (int b = 0; mesh.BoneList != null && b < mesh.BoneList.Count; b++)
                    {
                        var bone = mesh.BoneList[b];
                        bones.Add(new {
                            Index = b, Path = bone == null ? null : bone.Path,
                            BindMatrix = bone == null ? null : MatrixRows(bone.Matrix)
                        });
                    }
                    meshes.Add(new {
                        MeshIndex = i, mesh.Path,
                        SubmeshVertexCounts = mesh.SubmeshList.Select(s => s.VertexList.Count).ToArray(),
                        SubmeshMaterials = mesh.SubmeshList.Select(s => s.Material).ToArray(), Bones = bones,
                        Billboard = BillboardChannels.Read(mesh)
                    });
                    if (writer == null || bones.Count == 0) continue;
                    for (int s = 0; s < mesh.SubmeshList.Count; s++)
                    {
                        var verts = mesh.SubmeshList[s].VertexList;
                        for (int v = 0; v < verts.Count; v++)
                        {
                            var vertex = verts[v];
                            writer.Write("{0},{1},{2}", i, s, v);
                            for (int j = 0; j < slots; j++)
                            {
                                writer.Write(',');
                                if (vertex.BoneIndices != null && j < vertex.BoneIndices.Length) writer.Write(vertex.BoneIndices[j]);
                                writer.Write(',');
                                if (vertex.Weights != null && j < vertex.Weights.Length)
                                    writer.Write(vertex.Weights[j].ToString("G9", CultureInfo.InvariantCulture));
                            }
                            writer.WriteLine();
                            rows++;
                        }
                    }
                }
            }
            return new {
                WeightCsv = weightFile,
                IndexSpace = "AssetStudio.ModelConverter: MeshList[MeshIndex].SubmeshList[SubmeshIndex].VertexList[VertexIndex], before FBX serialization. Zero-based. BoneIndex is local to this mesh's BoneList. Importers may reorder vertices.",
                MatrixSpace = "AssetStudio.ImportedBone.Matrix in ModelConverter coordinates; stored as [row][column].",
                ValueFormat = "Source float32 values written with 9 significant digits. Empty cells indicate absent components. Rows include all vertices of meshes with a bone list; weights are not renormalized.",
                VertexRows = rows, Meshes = meshes
            };
        }

        private static float[][] MatrixRows(AssetStudio.Matrix4x4 value)
        {
            var matrix = new float[4][];
            for (int r = 0; r < 4; r++)
            {
                matrix[r] = new float[4];
                for (int c = 0; c < 4; c++) matrix[r][c] = value[r, c];
            }
            return matrix;
        }
    }
}
