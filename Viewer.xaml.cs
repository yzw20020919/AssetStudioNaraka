using System.IO;
using System.Text.Json;
using System.Text.Encodings.Web;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Media.Media3D;

namespace NarakaAssetDesk;

public partial class Viewer : UserControl
{
    public Viewer()
    {
        InitializeComponent();
        Surface.SizeChanged += (_,_) => { if (Scene.IsVisible && distance>0) PositionCamera(); };
    }
    internal event Action<string>? FileRequested;
    private string sibling = "";
    private List<MeshPart> meshes = [];
    private BitmapSource? bitmap;
    private double yaw, pitch, distance, radius;
    private Point3D center;
    private Point last;
    private int revision;
    private int DisplayedParts => Parts.SelectedIndex;
    private void Clear(object? s, RoutedEventArgs? e)
    {
        revision++;
        Type.Text="资源预览";
        FileName.Text="尚未打开文件";
        Detail.Text="";
        Tips.Text="预览不会更改原文件";
        Empty.Visibility=Visibility.Visible;
        MeshBar.Visibility=ImageBar.Visibility=JsonBar.Visibility=Code.Visibility=Surface.Visibility=
            Scene.Visibility=Tiles.Visibility=CloseBtn.Visibility=Pair.Visibility=Visibility.Collapsed;
        meshes=[];
        Parts.ItemsSource=null;
        Object3D.Content=null;
        bitmap=null;
        Photo.Source=null;
        Code.Clear();
        Search.Clear();
        sibling="";
        distance=0;
    }
    private void ShowPair(object sender, RoutedEventArgs e) => FileRequested?.Invoke(sibling);
    internal void ShowPath(string path)
    {
        Clear(null,null);
        Empty.Visibility=Visibility.Collapsed;
        CloseBtn.Visibility=Code.Visibility=Visibility.Visible;
        Type.Text="C++";
        FileName.Text="已准备好本地资源";
        Code.Text=path;
        Code.SelectAll();
        Tips.Text="若原生窗口未自动读取，请复制上方路径，在「文件」菜单加载该文件夹。临时目录会保留到定制版关闭。";
    }
    internal async Task OpenAsync(string path, CancellationToken token)
    {
        string ext=Path.GetExtension(path).ToLowerInvariant();
        if (!File.Exists(path)) throw new FileNotFoundException("文件不存在。",path);
        long size=new FileInfo(path).Length;
        List<MeshPart>? loaded=null;
        BitmapSource? picture=null;
        string? json=null;
        string itemInfo="";
        switch(ext)
        {
            case ".fbx":
                loaded=await Task.Run(()=>MeshReader.Load(path,token),token);
                break;
            case ".json":
                if (size>64L*1024*1024) throw new InvalidDataException("该 JSON 超过 64 MiB 预览限制。");
                (json,itemInfo)=await Task.Run(()=>{
                    using var doc=JsonDocument.Parse(File.ReadAllText(path),new JsonDocumentOptions{MaxDepth=128});
                    var root=doc.RootElement;
                    var count=root.ValueKind switch {
                        JsonValueKind.Object => $"{root.EnumerateObject().Count():N0} 个顶层字段",
                        JsonValueKind.Array => $"{root.GetArrayLength():N0} 项",
                        _ => root.ValueKind.ToString()
                    };
                    var text=JsonSerializer.Serialize(root,new JsonSerializerOptions {
                        WriteIndented=true, Encoder=JavaScriptEncoder.UnsafeRelaxedJsonEscaping, MaxDepth=128 });
                    return (text,count);
                },token);
                break;
            case ".png":case ".jpg":case ".jpeg":case ".bmp":case ".tif":case ".tiff":
                picture=await Task.Run(()=>{ using var file=File.OpenRead(path); return MeshReader.Decode(file); },token);
                break;
            default: throw new InvalidDataException("支持预览 FBX、PNG、JPEG、BMP、TIFF 和 JSON 文件。");
        }
        token.ThrowIfCancellationRequested();
        Clear(null,null);
        Empty.Visibility=Visibility.Collapsed;
        CloseBtn.Visibility=Visibility.Visible;
        FileName.Text=Path.GetFileName(path);
        Type.Text=ext[1..].ToUpperInvariant();
        var options = ext==".json" ? new[]{".fbx",".png",".jpg"} : new[]{".json"};
        sibling=options.Select(x=>Path.ChangeExtension(path,x)).FirstOrDefault(File.Exists) ?? "";
        if (sibling.Length>0) {
            Pair.Content="查看 "+Path.GetExtension(sibling)[1..].ToUpperInvariant();
            Pair.Visibility=Visibility.Visible;
        }
        if (loaded!=null)
        {
            meshes=loaded;
            MeshBar.Visibility=Scene.Visibility=Surface.Visibility=Visibility.Visible;
            UseAlpha.IsEnabled=UseMaps.IsEnabled=loaded.Any(m=>m.Map!=null);
            UseMaps.IsChecked=UseMaps.IsEnabled;
            Parts.ItemsSource=loaded.Select(p=>p.Name+(p.Slot!=""?"  /  "+p.Slot:"")).Prepend("全部部件").ToArray();
            Surface.UpdateLayout();
            Parts.SelectedIndex=0;
            Tips.Text="左键旋转　右键平移　滚轮缩放　双击复位";
        }
        else if (picture!=null)
        {
            ImageBar.Visibility=Tiles.Visibility=Surface.Visibility=Visibility.Visible;
            Channel.SelectedIndex=0;
            Photo.Source=bitmap=picture;
            Fit(null,null);
            Detail.Text=$"{picture.PixelWidth:N0} × {picture.PixelHeight:N0} px    /    {picture.Format}    /    {size/1024.0:N1} KiB";
            Tips.Text="滚轮缩放　拖动平移　双击适应窗口";
        }
        else
        {
            Code.Visibility=JsonBar.Visibility=Visibility.Visible;
            Code.Text=json;
            Code.ScrollToHome();
            Detail.Text=$"{itemInfo}    /    {size/1024.0:N1} KiB";
            Tips.Text="输入字段名或内容，按 Enter 逐项查找";
        }
    }
    private void RefreshMesh(object? sender, RoutedEventArgs e)
    {
        if (meshes.Count==0 || DisplayedParts<0) return;
        var list = DisplayedParts==0 ? meshes : new List<MeshPart>{meshes[DisplayedParts-1]};
        var group = new Model3DGroup();
        foreach (var part in list)
        {
            Brush brush = UseMaps.IsChecked==true && part.Map!=null
                ? UseAlpha.IsChecked==true ? part.Map : part.Opaque ?? part.Map
                : Brushes.LightSteelBlue;
            var material=new DiffuseMaterial(brush);
            group.Children.Add(new GeometryModel3D(part.Mesh,material) {BackMaterial=material});
        }
        group.Freeze();
        Object3D.Content=group;
        Detail.Text=$"{list.Count:N0} 个部件    /    {list.Sum(m=>m.Mesh.TriangleIndices.Count/3):N0} 三角面    /    {list.Count(m=>m.Map!=null)} 个已加载颜色贴图";
        if (sender!=UseMaps && sender!=UseAlpha) ResetCamera(null,null);
    }
    private void ResetCamera(object? s,RoutedEventArgs? e)
    {
        if (Object3D.Content is not Model3D obj) return;
        var b=obj.Bounds;
        center=new Point3D(b.X+b.SizeX/2,b.Y+b.SizeY/2,b.Z+b.SizeZ/2);
        radius=Math.Max(1e-6,Math.Max(b.SizeX,Math.Max(b.SizeY,b.SizeZ))/2);
        yaw=pitch=0;
        double aspect=Surface.ActualWidth/Math.Max(1,Surface.ActualHeight);
        distance=(Math.Max(b.SizeX,b.SizeY*aspect)*0.56/Math.Tan(Math.PI/10))+b.SizeZ/2+radius*0.02;
        PositionCamera();
    }
    private void PositionCamera()
    {
        var normal=new Vector3D(Math.Sin(yaw)*Math.Cos(pitch),Math.Sin(pitch),Math.Cos(yaw)*Math.Cos(pitch));
        Camera.Position=center+distance*normal;
        Camera.LookDirection=-normal;
        Camera.NearPlaneDistance=radius*0.001;
        Camera.FarPlaneDistance=distance+radius*12;
    }
    private void BeginDrag(object sender,MouseButtonEventArgs e)
    {
        if (e.ClickCount>1) { if (bitmap!=null) Fit(null,null); else ResetCamera(null,null);return; }
        last=e.GetPosition(Surface); Surface.CaptureMouse();
    }
    private void EndDrag(object sender,MouseButtonEventArgs e) => Surface.ReleaseMouseCapture();
    private void Drag(object sender,MouseEventArgs e)
    {
        if (!Surface.IsMouseCaptured) return;
        var p=e.GetPosition(Surface);
        var d=p-last; last=p;
        if (bitmap!=null) { Pan.X+=d.X;Pan.Y+=d.Y;return; }
        if (e.LeftButton==MouseButtonState.Pressed) { yaw-=d.X*0.009; pitch=Math.Clamp(pitch+d.Y*0.009,-1.55,1.55); }
        else {
            var right=Vector3D.CrossProduct(Camera.LookDirection,Camera.UpDirection); right.Normalize();
            var up=Vector3D.CrossProduct(right,Camera.LookDirection);
            center+=(-right*d.X+up*d.Y)*(distance*2*Math.Tan(Math.PI/10)/Math.Max(1,Surface.ActualWidth));
        }
        PositionCamera();
    }
    private void Zoom(object sender,MouseWheelEventArgs e)
    {
        double factor=Math.Pow(1.15,e.Delta/120.0);
        if (bitmap!=null)
        {
            var p=e.GetPosition(Surface);
            double z=Math.Clamp(Scale.ScaleX*factor,0.05,128);
            double ratio=z/Scale.ScaleX;
            Pan.X=Pan.X*ratio+(p.X-Surface.ActualWidth/2)*(1-ratio);
            Pan.Y=Pan.Y*ratio+(p.Y-Surface.ActualHeight/2)*(1-ratio);
            Scale.ScaleX=Scale.ScaleY=z;
        }
        else { distance=Math.Clamp(distance/factor,0.005*radius,500*radius);PositionCamera(); }
    }
    private void Fit(object? s,RoutedEventArgs? e) { Scale.ScaleX=Scale.ScaleY=1;Pan.X=Pan.Y=0; }
    private void ActualSize(object sender,RoutedEventArgs e)
    {
        if(bitmap==null) return;
        Fit(null,null);
        Scale.ScaleX=Scale.ScaleY=bitmap.PixelWidth/(Math.Max(1,Photo.ActualWidth)*VisualTreeHelper.GetDpi(this).DpiScaleX);
    }
    private async void SwitchChannel(object sender,SelectionChangedEventArgs e)
    {
        if (bitmap is not {} source) return;
        int key=++revision, mode=Channel.SelectedIndex;
        if (mode==0) { Photo.Source=source;return; }
        try {
            var channel=await Task.Run(()=>{
                int w=source.PixelWidth,h=source.PixelHeight;
                var pixels=new byte[checked(w*h*4)];
                new FormatConvertedBitmap(source,PixelFormats.Bgra32,null,0).CopyPixels(pixels,w*4,0);
                int offset=mode switch { 2=>2,3=>1,4=>0,_=>3 };
                for (int i=0;i<pixels.Length;i+=4) {
                    if (mode>1) pixels[i]=pixels[i+1]=pixels[i+2]=pixels[i+offset];
                    pixels[i+3]=255;
                }
                var output=BitmapSource.Create(w,h,source.DpiX,source.DpiY,PixelFormats.Bgra32,null,pixels,w*4);
                output.Freeze();
                return output;
            });
            if (key==revision) Photo.Source=channel;
        } catch(Exception ex) { if(key==revision) Tips.Text=ex.Message; }
    }
    private void SearchEnter(object s,KeyEventArgs e) { if(e.Key==Key.Enter) SearchJson(s,e); }
    private void SearchJson(object sender,RoutedEventArgs e)
    {
        if(Search.Text.Length==0) return;
        string text=Code.Text;
        int from=Code.SelectionStart+Code.SelectionLength;
        int i=text.IndexOf(Search.Text,from,StringComparison.OrdinalIgnoreCase);
        if (i<0) i=text.IndexOf(Search.Text,StringComparison.OrdinalIgnoreCase);
        if (i<0) { Tips.Text="没有匹配内容";return; }
        Code.Select(i,Search.Text.Length);
        int line=Code.GetLineIndexFromCharacterIndex(i);
        Code.ScrollToLine(Math.Max(0,line-3));
        Tips.Text=$"第 {line+1:N0} 行　按 Enter 查找下一处";
    }
}
