using System;
using System.Collections.Generic;
using System.Drawing.Imaging;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using AssetStudio;

namespace NarakaWorker
{
    internal static class AssetExport
    {
        private static string SafeName(string text)
        {
            var invalid = Path.GetInvalidFileNameChars();
            string clean = new string(text.Select(c => Array.IndexOf(invalid, c) < 0 ? c : '_').ToArray());
            clean = clean.Substring(0, Math.Min(56, clean.Length)).Trim().Trim('.');
            return clean.Length == 0 ? "asset" : clean;
        }

        public static string Write(CatalogItem item, string output, ModelLods lod)
        {
            string hash;
            using (var sha = SHA256.Create())
                hash = BitConverter.ToString(sha.ComputeHash(Encoding.UTF8.GetBytes(item.Id)), 0, 6).Replace("-", "");
            string basename = SafeName(item.Name) + (item.Kind == "Model" ? lod.FileSuffix(item.Name) : "") + "_" + hash;
            string parent = Path.Combine(output, item.Kind);
            Directory.CreateDirectory(parent);
            string stage = Path.Combine(parent, ".working-" + Guid.NewGuid().ToString("N").Substring(0, 10));
            Directory.CreateDirectory(stage);
            try
            {
                string detail;
                switch (item.Kind)
                {
                    case "Model": detail = SaveModel(item, stage, basename, hash, lod); break;
                    case "Texture": detail = SaveTexture((Texture2D)item.Asset, stage); break;
                    case "Material": detail = SaveMaterial((NamedObject)item.Asset, stage); break;
                    case "Animation": detail = SaveAnimation((AnimationClip)item.Asset, stage); break;
                    default: throw new NotSupportedException(item.Kind);
                }
                if (item.Kind != "Model")
                    Program.WriteJson(Path.Combine(stage, "source.json"), new { item.Id, item.Name, item.Kind, item.Source, item.LogicalPath, Detail = detail });
                for (int version = 1; ; version++)
                {
                    string dest = Path.Combine(parent, version == 1 ? basename : basename + "_" + version);
                    try { Directory.Move(stage, dest); return Path.GetFileName(dest) + " · " + detail; }
                    catch (IOException) { if (!Directory.Exists(dest) && !File.Exists(dest)) throw; }
                }
            }
            finally
            {
                if (Directory.Exists(stage)) Directory.Delete(stage, true);
            }
        }

        private static string SaveModel(CatalogItem item, string folder, string basename, string objectHash, ModelLods lod)
        {
            var obj = (GameObject)item.Asset;
            List<object> prefabBindings;
            object lodSelection;
            ModelReferences sourceDependencies;
            var model = lod.Convert(item, out lodSelection, out sourceDependencies, out prefabBindings);
            if (model.MeshList == null || model.MeshList.Count == 0)
                throw new InvalidDataException("模型依赖缺失或网格转换结果为空。");
            // The FBX writer also uses texture names as paths. Keep every attachment in this item's directory.
            var textureNames = new Dictionary<string, string>(StringComparer.Ordinal);
            var attachments = new List<object>();
            for (int i = 0; i < model.TextureList.Count; i++)
            {
                var texture = model.TextureList[i];
                if (texture.Data == null || texture.Data.Length == 0)
                    throw new InvalidDataException("模型引用了缺少像素的导出纹理：" + texture.Name);
                string safe = "tex_" + objectHash + "_" + i + "_" + SafeName(Path.GetFileNameWithoutExtension(texture.Name)) + ".png";
                textureNames[texture.Name] = safe;
                attachments.Add(sourceDependencies.BindImage(texture.Name, safe));
                texture.Name = safe;
            }
            foreach (var material in model.MaterialList)
            {
                if (material.Textures == null) continue;
                foreach (var slot in material.Textures)
                {
                    string safe;
                    if (slot.Name != null && textureNames.TryGetValue(slot.Name, out safe)) slot.Name = safe;
                }
            }
            string fbx = Path.Combine(folder, basename + ".fbx");
            // FBX system units are specified in centimetres. Keep Unity's metre-space
            // coordinates, bind poses and animation translations under the same unit.
            const float centimetresPerUnit = 100f;
            ModelExporter.ExportFbx(fbx, model, true, 0.25f, true, true, true, true, false, 10, centimetresPerUnit, 3, false);
            if (!File.Exists(fbx) || new FileInfo(fbx).Length < 27) throw new IOException("FBX 未写入。");
            // Save explicit sibling images even when the FBX SDK embeds them internally.
            foreach (var texture in model.TextureList)
                File.WriteAllBytes(Path.Combine(folder, texture.Name), texture.Data);
            int skins = model.MeshList.Count(m => m.BoneList != null && m.BoneList.Count > 0);
            long vertices;
            var skin = SkinExport.Save(model, folder, basename, out vertices);
            string sha256;
            using (var stream = File.OpenRead(fbx))
            using (var sha = SHA256.Create())
                sha256 = BitConverter.ToString(sha.ComputeHash(stream)).Replace("-", "").ToLowerInvariant();
            Program.WriteJson(Path.Combine(folder, basename + ".json"), new {
                Schema = "NarakaAssetDesk.Model/1",
                FbxFile = Path.GetFileName(fbx), FbxSha256 = sha256,
                FbxUnitScaleFactor = centimetresPerUnit,
                Source = new { item.Id, item.Name, item.Kind, item.Source, item.LogicalPath, PathId = obj.m_PathID.ToString(), UnityVersion = obj.assetsFile.unityVersion },
                LodSelection = lodSelection, Geometry = skin,
                FbxMaterials = model.MaterialList.Select(m => new {
                    m.Name,
                    Slots = m.Textures == null ? null : m.Textures.Select(t => new {
                        t.Dest, TextureName = t.Name, File = model.TextureList.Any(image => image.Name == t.Name) ? t.Name : null, t.Offset, t.Scale
                    }).ToArray()
                }).ToArray(),
                FbxTextureFiles = attachments,
                FbxAnimations = model.AnimationList.Select(a => new { a.Name, a.SampleRate }).ToArray(),
                UnityDependencies = sourceDependencies,
                PrefabMaterialMatches = prefabBindings
            });
            string info = string.Format("FBX · {0} 个网格，{1} 个网格有骨骼绑定，{2} 张关联贴图，{3} 段关联动画",
                model.MeshList.Count, skins, model.TextureList.Count, model.AnimationList.Count);
            return vertices > 0 ? info + "；顶点权重表 " + vertices + " 行" : info;
        }

        private static string SaveTexture(Texture2D texture, string folder)
        {
            string why = null;
            string format = texture.m_TextureFormat.ToString();
            bool floatData = format.IndexOf("Float", StringComparison.OrdinalIgnoreCase) >= 0
                || format.IndexOf("Half", StringComparison.OrdinalIgnoreCase) >= 0;
            if (!floatData)
            {
                try
                {
                    using (var bmp = texture.ConvertToBitmap(true))
                    {
                        if (bmp == null) why = "当前解码器不支持";
                        else bmp.Save(Path.Combine(folder, "texture.png"), ImageFormat.Png);
                    }
                }
                catch (Exception ex) { why = ex.GetBaseException().Message; }
            }
            if (floatData || why != null)
            {
                string png = Path.Combine(folder, "texture.png");
                if (File.Exists(png)) File.Delete(png);
                byte[] bytes = texture.image_data.GetData();
                if (bytes == null || bytes.Length == 0) throw new InvalidDataException("纹理像素数据或 .resS 文件缺失。");
                File.WriteAllBytes(Path.Combine(folder, "texture-native.bin"), bytes);
            }
            Program.WriteJson(Path.Combine(folder, "texture.json"), new {
                Name = texture.m_Name, Width = texture.m_Width, Height = texture.m_Height,
                UnityFormat = format, UnityFormatCode = (int)texture.m_TextureFormat, MipCount = texture.m_MipCount,
                Payload = floatData || why != null ? "texture-native.bin" : "texture.png",
                Reason = floatData ? "保留浮点纹理的原始精度与 mip 数据" : why
            });
            return string.Format("{0} · {1} × {2} · {3}", floatData || why != null ? "Unity 原始纹理像素" : "PNG", texture.m_Width, texture.m_Height, format);
        }

        private static string SaveMaterial(NamedObject material, string folder)
        {
            var value = material.ToType();
            if (value != null && value.Count != 0)
                Program.WriteJson(Path.Combine(folder, "material.json"), value);
            else
            {
                var native = material as Material;
                if (native == null)
                    throw new InvalidDataException("原始材质类型树缺失：" + material.assetsFile.fileName + ":" + material.m_PathID);
                Program.WriteJson(Path.Combine(folder, "material.json"), new {
                    Name = native.m_Name, ShaderFileID = native.m_Shader.m_FileID,
                    ShaderPathID = native.m_Shader.m_PathID.ToString(), SavedProperties = native.m_SavedProperties
                });
            }
            return "Unity 材质属性 JSON";
        }

        private static string SaveAnimation(AnimationClip clip, string folder)
        {
            byte[] bytes = clip.GetRawData();
            if (bytes == null || bytes.Length == 0) throw new InvalidDataException("动画序列化对象为空。");
            File.WriteAllBytes(Path.Combine(folder, "animation-unity-object.bin"), bytes);
            Program.WriteJson(Path.Combine(folder, "animation.json"), new {
                Schema = "NarakaAssetDesk.Animation/2",
                Name = clip.m_Name, SampleRate = clip.m_SampleRate, IsLegacy = clip.m_Legacy,
                SourceUnityVersion = clip.assetsFile.unityVersion, ByteCount = bytes.Length, SourceFile = clip.assetsFile.fileName,
                PathId = clip.m_PathID.ToString(), RawObjectFile = "animation-unity-object.bin",
                FbxBindingStatus = "IndependentClip", Compressed = clip.m_Compressed,
                StartTime = clip.m_MuscleClip == null ? (float?)null : clip.m_MuscleClip.m_StartTime,
                StopTime = clip.m_MuscleClip == null ? (float?)null : clip.m_MuscleClip.m_StopTime,
                RotationCurves = clip.m_RotationCurves, PositionCurves = clip.m_PositionCurves,
                EulerCurves = clip.m_EulerCurves, ScaleCurves = clip.m_ScaleCurves, FloatCurves = clip.m_FloatCurves,
                MecanimSamples = AnimationSamples.Read(clip)
            });
            return "独立 Unity AnimationClip · 原始对象、源曲线、采样和绑定信息";
        }
    }
}
