using System.Diagnostics;
using System.IO;
using System.Windows;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Media.Media3D;

namespace NarakaAssetDesk;

internal sealed record MeshPart(string Name, string Slot, MeshGeometry3D Mesh, ImageBrush? Map, ImageBrush? Opaque);
internal static class MeshReader
{
    internal static BitmapSource Decode(Stream stream, int limit = 8192)
    {
        var frame = BitmapFrame.Create(stream, BitmapCreateOptions.DelayCreation, BitmapCacheOption.None);
        if (frame.PixelWidth < 1 || frame.PixelHeight < 1 || frame.PixelWidth > 32768 || frame.PixelHeight > 32768)
            throw new InvalidDataException("图片尺寸超出预览范围。");
        var image = new BitmapImage();
        stream.Position = 0;
        image.BeginInit();
        image.CacheOption = BitmapCacheOption.OnLoad;
        image.StreamSource = stream;
        if (frame.PixelWidth > limit || frame.PixelHeight > limit)
        {
            if (frame.PixelWidth >= frame.PixelHeight) image.DecodePixelWidth = limit;
            else image.DecodePixelHeight = limit;
        }
        image.EndInit();
        image.Freeze();
        return image;
    }

    private static Stream Sibling(string path,string name)
    {
        if (name.IndexOfAny(Path.GetInvalidFileNameChars())>=0 ||
            Path.GetExtension(name).ToLowerInvariant() is not (".png" or ".jpg" or ".jpeg" or ".bmp" or ".tiff" or ".tif"))
            throw new NotSupportedException();
        var file=new FileInfo(Path.Combine(Path.GetDirectoryName(Path.GetFullPath(path))!,name));
        if (!file.Exists || file.Length>64*1024*1024 || file.Attributes.HasFlag(FileAttributes.ReparsePoint))
            throw new FileNotFoundException();
        return file.OpenRead();
    }

    public static List<MeshPart> Load(string path, CancellationToken token)
    {
        var psi = new ProcessStartInfo(Path.Combine(AppContext.BaseDirectory,"NarakaMesh.exe")) {
            UseShellExecute=false, CreateNoWindow=true, RedirectStandardOutput=true, RedirectStandardError=true
        };
        psi.ArgumentList.Add(path);
        using var process = Process.Start(psi) ?? throw new IOException("无法启动 C++ FBX 读取器。");
        void Stop() { try { if (!process.HasExited) process.Kill(); } catch (InvalidOperationException) {} }
        using var registration = token.Register(Stop);
        var errors = process.StandardError.ReadToEndAsync();
        try
        {
            using var r = new BinaryReader(new BufferedStream(process.StandardOutput.BaseStream, 128*1024));
            string Name() => System.Text.Encoding.UTF8.GetString(r.ReadBytes(r.ReadInt32()));
            if (r.ReadUInt32() != 0x324D524E) throw new InvalidDataException("模型数据无效。");
            var parts = new List<MeshPart>();
            for (int count; (count=r.ReadInt32())!=0;)
            {
                token.ThrowIfCancellationRequested();
                var name = Name();
                var slot = Name();
                var textureName=Path.GetFileName(Name());
                var image = r.ReadBytes(r.ReadInt32());
                ImageBrush? map = null, opaque = null;
                if (image.Length>0 || textureName.Length>0)
                {
                    try
                    {
                        // Only accept ordinary sibling images, ignoring absolute paths, URIs and nested paths in FBX.
                        using Stream bytes = image.Length>0 ? new MemoryStream(image) : Sibling(path,textureName);
                        var imageSource=Decode(bytes,2048);
                        map = new ImageBrush(imageSource) { ViewportUnits=BrushMappingMode.Absolute, TileMode=TileMode.Tile };
                        map.Freeze();
                        // Unity often stores a tint mask or gloss in A. Preserve RGB even where alpha is zero.
                        var rgba=new FormatConvertedBitmap(imageSource,PixelFormats.Bgra32,null,0);
                        int w=rgba.PixelWidth,h=rgba.PixelHeight;
                        byte[] raw=new byte[w*h*4];
                        rgba.CopyPixels(raw,w*4,0);
                        var rgb=BitmapSource.Create(w,h,96,96,PixelFormats.Bgr32,null,raw,w*4);
                        opaque=new ImageBrush(rgb) { ViewportUnits=BrushMappingMode.Absolute, TileMode=TileMode.Tile };
                        opaque.Freeze();
                    }
                    catch(Exception ex) when (ex is IOException or NotSupportedException or FormatException or ArgumentException or UnauthorizedAccessException) { /* Unsupported embedded image: keep geometry. */ }
                }
                int n = checked(count*3);
                var pos = new Point3DCollection(n);
                var norm = new Vector3DCollection(n);
                var uv = new PointCollection(n);
                var indices = new Int32Collection(n);
                for(int i=0;i<n;i++)
                {
                    pos.Add(new Point3D(r.ReadSingle(), r.ReadSingle(), r.ReadSingle()));
                    norm.Add(new Vector3D(r.ReadSingle(), r.ReadSingle(), r.ReadSingle()));
                    uv.Add(new Point(r.ReadSingle(), r.ReadSingle()));
                    indices.Add(i);
                }
                var mesh = new MeshGeometry3D { Positions=pos, Normals=norm, TextureCoordinates=uv, TriangleIndices=indices };
                mesh.Freeze();
                parts.Add(new MeshPart(name,slot,mesh,map,opaque));
            }
            process.WaitForExit();
            if (process.ExitCode!=0) throw new InvalidDataException("模型读取失败。");
            if (parts.Count==0) throw new InvalidDataException("此文件没有可显示的三角面。");
            return parts;
        }
        catch (EndOfStreamException)
        {
            process.WaitForExit();
            token.ThrowIfCancellationRequested();
            throw new InvalidDataException("C++ 读取 FBX 失败。"+errors.Result);
        }
        finally { Stop(); }
    }
}
