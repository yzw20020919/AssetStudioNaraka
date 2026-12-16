using System.IO;
using System.Reflection;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using NarakaAssetDesk;

static class QA
{
    static MainWindow w=null!;
    static readonly string root=Directory.CreateTempSubdirectory("NarakaStudioQA-").FullName;
    static T C<T>(string n) where T:FrameworkElement => (T)(w.FindName(n) ?? ((Viewer)w.FindName("Preview")).FindName(n))!;
    static void Check(bool ok,string desc) { if(!ok)throw new Exception(desc);Console.WriteLine("OK "+desc); }
    static async Task Wait()
    {
        for (int i=0;i<1800 && !C<Button>("Read").IsEnabled;i++) await Task.Delay(50);
        await w.Dispatcher.InvokeAsync(()=>{},DispatcherPriority.ApplicationIdle);
        Check(C<Button>("Read").IsEnabled,C<TextBlock>("Status").Text);
    }
    static async Task Click(string n)
    {
        var btn=C<Button>(n);
        if (!btn.IsEnabled) throw new Exception(n+" disabled");
        btn.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        await Wait();
    }
    static async Task Save(string name)
    {
        w.UpdateLayout();
        await Task.Delay(260);
        var b=new RenderTargetBitmap((int)w.ActualWidth,(int)w.ActualHeight,96,96,PixelFormats.Pbgra32);
        b.Render(w);
        var png=new PngBitmapEncoder();
        png.Frames.Add(BitmapFrame.Create(b));
        using var f=File.Create(Path.Combine(root,name+".png"));
        png.Save(f);
    }
    static async Task Test()
    {
        Check(C<ComboBox>("FinishMode").SelectedIndex==1 && !C<ComboBox>("DetailZone").IsEnabled,"material defaults");
        C<ComboBox>("FinishMode").SelectedIndex=3;
        Check(C<ComboBox>("DetailZone").IsEnabled && C<Button>("PartsButton").IsEnabled,"close-up controls");
        if(Environment.GetEnvironmentVariable("NARAKA_FINISH_TEST") is { Length: >0 } samplePath)
        {
            string dest=Directory.CreateDirectory(Path.Combine(root,"test")).FullName;
            foreach(string file in Directory.EnumerateFiles(Path.GetDirectoryName(samplePath)!))
                File.Copy(file,Path.Combine(dest,Path.GetFileName(file)));
            await Save("closeup");
            w.Width=1080;w.Height=665;
            await Task.Delay(180);
            await Save("compact");
            var method=typeof(MainWindow).GetMethod("FinishExport",BindingFlags.NonPublic|BindingFlags.Instance)!;
            await (Task)method.Invoke(w,[dest,"质量验证",CancellationToken.None])!;
            Console.WriteLine(C<TextBlock>("Status").Text);
            var output=Path.Combine(dest,"Blender");
            var model=Directory.EnumerateFiles(output,"*.blend",SearchOption.AllDirectories)
                .Single(x=>Path.GetFileName(x).EndsWith("_近景2.blend"));
            Check(File.Exists(Path.ChangeExtension(model,".fbx")) && File.Exists(Path.ChangeExtension(model,".json")),"paired derivative");
            using var log=System.Text.Json.JsonDocument.Parse(File.ReadAllText(Path.Combine(Path.GetDirectoryName(model)!,"处理记录.json")));
            var info=log.RootElement;
            Check(info.GetProperty("detail").GetProperty("meshes").GetArrayLength()>0,"rounded meshes");
            Check(info.GetProperty("FbxCheck").GetProperty("MaxWeightError").GetDouble()<0.0001,"weights");
            Console.WriteLine(info.GetProperty("FbxCheck"));
            return;
        }
        C<ComboBox>("FinishMode").SelectedIndex=1;
        var grid=C<DataGrid>("Table");
        C<TextBox>("Query").Text="南宫锦";
        await Click("Read");
        Check(grid.Items.Count>0,"index");
        var target=grid.Items.Cast<AssetRow>().First(x=>x.Name=="ch_f_fengzhao_hair02_lv_s4_mrav.png");
        grid.SelectedItem=target;grid.ScrollIntoView(target);
        await Click("Look");
        await Save("image");
        Check(C<Image>("Photo").Source is BitmapSource b && b.PixelWidth==512 && b.PixelHeight==512,"512x512");
        Check(C<TextBlock>("Status").Text.Contains("AssetStudio C++"), "native CLI");
        C<ComboBox>("Channel").SelectedIndex=5;
        await Task.Delay(400);
        Check(C<Image>("Photo").Source is BitmapSource a && a.Format==PixelFormats.Bgra32,"alpha");
        var sample=@"E:\3D\Projekt\其他角色提取\土御门胡桃\土御门胡桃_标准服装与默认脸.fbx";
        typeof(MainWindow).GetMethod("ShowFile",BindingFlags.NonPublic|BindingFlags.Instance)!.Invoke(w,[sample]);
        await Wait();
        await Save("model");
        Check(C<ComboBox>("Parts").Items.Count>1,"FBX "+C<TextBlock>("Detail").Text);
        await Click("Pair");
        Check(C<TextBox>("Code").Text.Contains("{"),"JSON");
        C<TextBox>("Search").Text="\"";
        typeof(Viewer).GetMethod("SearchJson",BindingFlags.NonPublic|BindingFlags.Instance)!.Invoke(C<Viewer>("Preview"),[null,null]);
        Check(C<TextBox>("Code").SelectionLength==1,"search");
        await Save("json");
        C<ComboBox>("IndexOrigin").SelectedIndex=0;
        C<TextBox>("Query").Text=target.Name;
        await Click("Read");
        var local=grid.Items.Cast<AssetRow>().First(x=>x.Location==target.Location);
        Check(local.DirectoryStatus=="F728","version diagnosis");
        grid.SelectedItem=local;
        await Click("ArchiveLookup");
        Check(grid.SelectedItem is AssetRow old && old.Location==local.Location && old.DirectoryStatus=="目录可读","same path in archive");
        C<TextBox>("Query").Text="妖刀姬";
        await Click("ShowFace");
        Check(C<TextBlock>("FileName").Text.Contains("面部") && C<ComboBox>("Parts").Items.Count>1,"saved face");
        await Click("LibraryNav");
        C<ComboBox>("SourcePath").Text=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile),@"Documents\Codex\2026-11-20\e-game-3d\work\yoto");
        C<TextBox>("Query").Text="ch_f_japan_yaodaoji_lv_ss1";
        await Click("Read");
        foreach(AssetRow r in grid.Items) Console.WriteLine($"{r.Name} {r.Kind} {r.Location}");
        var ss1=grid.Items.Cast<AssetRow>().First(x=>x.Name=="ch_f_japan_yaodaoji_lv_ss1" && x.Kind=="Model" && x.Location.EndsWith(".fbx"));
        grid.SelectedItem=ss1;
        for(int i=0;i<2;i++) {
            C<ComboBox>("Form").SelectedIndex=i;
            await Click("Look");
            Check(C<TextBlock>("FileName").Text.Contains(i==0?"ss1_A_":"ss1_B_"),"form suffix");
            Check(C<CheckBox>("UseMaps").IsChecked==true,"maps linked");
            await Save("ss"+i);
            Check(C<ComboBox>("Parts").Items.Count==(i==0?11:9),"ss1 "+C<TextBlock>("Detail").Text);
            await Click("Pair");
            Check(C<TextBox>("Code").Text.Contains("LodSelection"),"paired JSON");
        }
        await Click("IndexNav");
        C<TextBox>("Query").Text="ch_f_japan_onmyoji_lv_s0.fbx";
        await Click("Read");
        var row=grid.Items.Cast<AssetRow>().First(x=>x.Name=="ch_f_japan_onmyoji_lv_s0.fbx" && x.Kind=="Model");
        grid.SelectedItem=row;
        if (row.DirectoryStatus=="目录可读") {
            await Click("Look");
            await Save("indexModel");
            Check(C<ComboBox>("Parts").Items.Count>1 && C<TextBlock>("FileName").Text.Contains("onmyoji"),"index FBX");
        }
    }
    [STAThread] static int Main()
    {
        Console.WriteLine(root);
        var app=new App();app.InitializeComponent();
        typeof(Application).GetFields(BindingFlags.NonPublic|BindingFlags.Instance).Single(f=>f.Name.Contains("startupUri",StringComparison.OrdinalIgnoreCase)).SetValue(app,null);
        app.ShutdownMode=ShutdownMode.OnExplicitShutdown;
        int code=1;
        w=new MainWindow();
        typeof(MainWindow).GetField("settingsPath",BindingFlags.NonPublic|BindingFlags.Instance)!.SetValue(w,Path.Combine(root,"pref","settings.json"));
        w.WindowStartupLocation=WindowStartupLocation.Manual;w.WindowStyle=WindowStyle.None;w.ResizeMode=ResizeMode.NoResize;
        w.ShowInTaskbar=false; w.ShowActivated=false;w.Top=-30000;w.Left=-30000;w.Width=1420;w.Height=810;
        w.Loaded+=(s,e)=>w.Dispatcher.BeginInvoke(async ()=>{
            try { await Test();code=0; } catch(Exception ex) {Console.Error.WriteLine(ex);Console.Error.WriteLine("STATUS "+C<TextBlock>("Status").Text);}
            finally { if(w.IsLoaded) w.Close();app.Shutdown();}
        },DispatcherPriority.ApplicationIdle);
        w.Show();app.Run();return code;
    }
}
