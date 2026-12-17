using Microsoft.Win32;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;

namespace NarakaAssetDesk;

public partial class MainWindow
{
    // null means automatic, [] explicitly disables companions.
    private string[]? companions;

    private void FinishChanged(object sender, SelectionChangedEventArgs e)
    {
        UpdateFinishControls();
    }

    private void UpdateFinishControls()
    {
        if (DetailZone == null || PartsButton == null) return;
        Channels.IsEnabled=Split.IsEnabled=FinishMode.SelectedIndex>0;
        DetailZone.IsEnabled = FinishMode.SelectedIndex >= 2;
        PartsButton.IsEnabled = FinishMode.SelectedIndex != 0;
    }

    private void PartsMenu(object sender, RoutedEventArgs e)
    {
        var menu = new ContextMenu { PlacementTarget=PartsButton, Placement=PlacementMode.Bottom };
        void Option(string name, bool active, Action onClick)
        {
            var item = new MenuItem { Header=name, IsChecked=active };
            item.Click += (_,_) => onClick();
            menu.Items.Add(item);
        }
        void Choose(string[]? paths)
        {
            companions = paths;
            PartsButton.Content = paths == null ? "自动补件 ▾" : paths.Length == 0 ? "不补件 ▾" : $"补件 {paths.Length} ▾";
            PartsButton.ToolTip = paths == null ? "按角色和网格验证本地参考，缺失时保留已有部件" :
                paths.Length == 0 ? "只处理当前模型" : string.Join("\n",paths);
        }
        Option("自动匹配本地参考和预设脸", companions == null, () => Choose(null));
        Option("选择发型、面部或参考工程…", companions?.Length>0, () => {
            var pick = new OpenFileDialog { Multiselect=true, Title="选择同角色补件或匹配的材质参考，支持多选",
                Filter="部件与参考|*.json;*.fbx;*.blend" };
            if (pick.ShowDialog(this)==true)
                Choose(pick.FileNames.DistinctBy(p=>Path.ChangeExtension(p,null),StringComparer.OrdinalIgnoreCase).ToArray());
        });
        Option("不补件", companions?.Length==0, () => Choose([]));
        menu.IsOpen=true;
    }

    private FinishOptions CaptureOptions() => new(FinishMode.SelectedIndex-1,
        DetailZone.SelectedIndex switch { 1=>"feet", 2=>"arms", _=>"both" }, companions,Channels.IsChecked==true,Split.IsChecked==true);

    private async void FinishLocal(object sender, RoutedEventArgs e)
    {
        if (running!=null) return;
        var pick = new OpenFileDialog { Title="选择角色 .blend，或已导出的 FBX 与配对 JSON 中任意一份",
            Filter="角色模型|*.blend;*.fbx;*.json", Multiselect=true };
        if (pick.ShowDialog(this)!=true) return;
        if (FinishMode.SelectedIndex==0) FinishMode.SelectedIndex=1;
        var dest = new OpenFolderDialog { Title="选择衍生版本存放位置，程序会新建子目录", InitialDirectory=Path.GetDirectoryName(pick.FileNames[0])! };
        if (dest.ShowDialog(this)!=true) return;
        string? blender = FaceProfiles.FindBlender();
        if (blender==null)
        {
            var app = new OpenFileDialog { Title="选择 Blender", Filter="Blender|blender.exe" };
            if (app.ShowDialog(this)!=true) return;
            blender = app.FileName;
        }
        var inputs=pick.FileNames.Select(p=>Path.GetExtension(p).Equals(".fbx",StringComparison.OrdinalIgnoreCase)
                ? Path.ChangeExtension(p,".json") : p).Distinct(StringComparer.OrdinalIgnoreCase).ToArray();
        var options=CaptureOptions();
        await DoAsync("正在准备独立模型副本…",async token=>{
            var output=Path.Combine(dest.FolderName,$"模型处理_{DateTime.Now:yyyyMMdd_HHmmss}_{Guid.NewGuid().ToString("N")[..6]}");
            var status=await BlenderExport.BuildAsync(blender, inputs, output, options, ReportProgress(token), token);
            settings=settings with { LastExport=output }; Remember();
            Status.Text=status;
        });
    }

    private async Task FinishExport(string folder, string summary, CancellationToken token)
    {
        Status.Text=summary;
        var options=CaptureOptions();
        if (options.Level<0 || !Directory.Exists(folder)) return;
        var files=Directory.EnumerateFiles(folder,"*.fbx",SearchOption.AllDirectories)
            .Select(f=>Path.ChangeExtension(f,".json")).Where(File.Exists).ToArray();
        if (files.Length==0) return;
        string? blender=FaceProfiles.FindBlender();
        if (blender==null)
        {
            Status.Text="已保存原文件。未找到 Blender，可用「处理本地…」指定程序后生成工程。";
            return;
        }
        string msg=await BlenderExport.BuildAsync(blender,files,Path.Combine(folder,"Blender"),options,ReportProgress(token),token);
        Status.Text=msg+"  "+summary;
    }
}

internal sealed record FinishOptions(int Level,string Area,string[]? Companions,bool Channels=false,bool Split=false);

internal static class BlenderExport
{
    private static readonly string Scripts = Path.Combine(AppContext.BaseDirectory,"Blender");
    private static string? OutfitName(string file)
    {
        if (Path.GetExtension(file).Equals(".blend",StringComparison.OrdinalIgnoreCase)) return null;
        if (!File.Exists(file)) throw new FileNotFoundException($"缺少同名清单 {Path.GetFileName(file)}。请同时保存 FBX 和 JSON。");
        using var doc=JsonDocument.Parse(File.ReadAllText(file));
        var d=doc.RootElement;
        var schema=d.GetProperty("Schema").GetString();
        if (schema!="NarakaAssetDesk.Model/1" && !(schema=="NarakaAssetDesk.BlenderReadback/1" &&
            !d.TryGetProperty("Processing",out _) && d.TryGetProperty("Source",out var source) &&
            source.ValueKind==JsonValueKind.Object && source.TryGetProperty("Name",out _))) return null;
        return d.GetProperty("Source").GetProperty("Name").GetString();
    }

    private static string[] Registered(string name)
    {
        string path=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "NarakaAssetDesk","model-references.json");
        if (File.Exists(path))
        {
            var db=JsonSerializer.Deserialize<Dictionary<string,string[]>>(File.ReadAllText(path));
            if(db?.GetValueOrDefault(name) is {} registered)return registered;
        }
        string? reference=name.ToLowerInvariant() switch
        {
            "ch_f_ming_weiqing_lv_ss1"=>@"E:\3D\Projekt\ch_f_ming_weiqing_lv_ss1_卫青_SS1_v01\基准备份\ch_f_ming_weiqing_lv_ss1_预设装配_原比例.blend",
            "ch_f_ming_jiyingying_lv_ss1"=>OutfitLibrary.Project(name),
            "ch_f_ming_fengzhao_lv_s1_billboard" or "ch_f_ming_fengzhao_lv_s1_billboard_ui"=>OutfitLibrary.Project("ch_f_ming_fengzhao_lv_s1"),
            _=>null
        };
        return reference!=null && File.Exists(reference) ? [reference] : [];
    }

    private static async Task<JsonDocument> BuildOne(string blender,string input,string output,FinishOptions options,
        string[] extra,CancellationToken token)
    {
        var start=new ProcessStartInfo(blender) { WorkingDirectory=Scripts, UseShellExecute=false,
            CreateNoWindow=true, RedirectStandardOutput=true, RedirectStandardError=true,
            StandardOutputEncoding=Encoding.UTF8,StandardErrorEncoding=Encoding.UTF8 };
        foreach (string arg in new[]{"-b","--factory-startup","--disable-autoexec","--python-exit-code","5",
            "-P", Path.Combine(Scripts,"build_character.py"),"--","--input",input,"--output",output,
            "--level",options.Level.ToString(),"--area",options.Area})
            start.ArgumentList.Add(arg);
        if (options.Channels) start.ArgumentList.Add("--channels");
        if (options.Split) start.ArgumentList.Add("--split");
        foreach (var path in extra)
        {
            start.ArgumentList.Add("--companion");
            start.ArgumentList.Add(path);
        }
        start.Environment["PYTHONUTF8"]="1";
        start.Environment["PYTHONDONTWRITEBYTECODE"]="1";
        token.ThrowIfCancellationRequested();
        using var proc=Process.Start(start) ?? throw new IOException("未能启动 Blender。");
        var stdout=proc.StandardOutput.ReadToEndAsync();
        var stderr=proc.StandardError.ReadToEndAsync();
        using var stop=token.Register(()=> {
            try { if (!proc.HasExited) proc.Kill(true); }
            catch (InvalidOperationException) { }
            catch (System.ComponentModel.Win32Exception) { }
        });
        await proc.WaitForExitAsync();
        string logs=await stdout+"\n"+await stderr;
        token.ThrowIfCancellationRequested();
        string pathReport=Path.Combine(output,"处理记录.json");
        if (proc.ExitCode!=0 || !File.Exists(pathReport))
        {
            Directory.CreateDirectory(output);
            await File.WriteAllTextAsync(Path.Combine(output,"错误日志.txt"),logs,token);
            var reason=logs.Split('\n',StringSplitOptions.TrimEntries|StringSplitOptions.RemoveEmptyEntries)
                .LastOrDefault(line=>line.Contains("Error:") || line.Contains("Exception:"));
            throw new InvalidDataException(reason ?? $"Blender 退出码 {proc.ExitCode}，详见错误日志。");
        }
        return JsonDocument.Parse(await File.ReadAllBytesAsync(pathReport,token));
    }

    internal static async Task<string> BuildAsync(string blender,string[] inputs,string output,FinishOptions options,
        IProgress<string> progress,CancellationToken token)
    {
        var summary=new List<object>();
        var profiles=new Dictionary<string,string>();
        int ok=0, warnings=0, failed=0;
        string? first=null;
        if (Directory.Exists(output)) throw new IOException("衍生版本目录已存在，原文件保留。");
        Directory.CreateDirectory(output);
        for (int i=0;i<inputs.Length;i++)
        {
            token.ThrowIfCancellationRequested();
            var input=inputs[i];
            var stem=Path.GetFileNameWithoutExtension(input);
            string label=$"{i+1:D3}_"+(stem.Length>48 ? stem[..48] : stem);
            string folder=Path.Combine(output,label);
            progress.Report($"Blender 处理 {i+1} / {inputs.Length}　{stem}");
            try
            {
                string? name=OutfitName(input);
                string[] parts=options.Companions ?? [];
                string? profileNote=null;
                if (options.Companions==null && name!=null)
                {
                    try { parts=Registered(name); }
                    catch(Exception ex) when(ex is IOException or JsonException or UnauthorizedAccessException)
                    {profileNote="本地配套登记表不可用。"+ex.Message;}
                    if(WardrobeIndex.Id(name) is {} code)
                    {
                        // Use a single local model per part family only. Let the importer verify identity and rig fit.
                        var characterStem=code.Split("_lv_")[0];
                        var same=inputs.Where(p=>p!=input && p.EndsWith(".json",StringComparison.OrdinalIgnoreCase))
                            .Where(p=>Path.GetFileName(p).StartsWith(characterStem+"_",StringComparison.OrdinalIgnoreCase));
                        foreach(var family in new[]{"hair","face","ornament","scalp"})
                        {
                            var models=same.Where(p=>Path.GetFileName(p).Contains("_"+family+"_",StringComparison.OrdinalIgnoreCase)).Take(2).ToArray();
                            if(models.Length==1)parts=[..parts,models[0]];
                            if(models.Length>1)profileNote="发现多个配套候选，未猜测搭配，请在自动补件中选择。";
                        }
                        parts=parts.Distinct(StringComparer.OrdinalIgnoreCase).ToArray();
                    }
                    var match=Regex.Match(name,@"^ch_f_(?:[a-z]+_)?(onmyoji|hanhaimomin)_lv_", RegexOptions.IgnoreCase);
                    if (match.Success && FaceProfiles.Resolve(match.Groups[1].Value) is {} profile)
                    {
                        try
                        {
                            if (!profiles.TryGetValue(profile.Key,out string? preset))
                            {
                                string result=await FaceProfiles.ExportAsync(profile,blender,output,token);
                                var fbx=Directory.EnumerateFiles(result,"*.fbx").Single();
                                preset=Path.ChangeExtension(fbx,".json");
                                profiles[profile.Key]=preset;
                            }
                            parts=[..parts,preset];
                        }
                        catch (Exception ex) when (ex is not OperationCanceledException)
                        {
                            profileNote="预设脸生成失败，已保留衣装。"+ex.Message;
                        }
                    }
                }
                using var doc=await BuildOne(blender,input,folder,options,parts,token);
                var root=doc.RootElement;
                var split=root.TryGetProperty("Split",out var splitResult) ? splitResult.Clone() : (JsonElement?)null;
                var images=root.TryGetProperty("OriginalImages",out var img) ? img.GetInt32() : 0;
                var notes=root.GetProperty("Warnings").EnumerateArray().Select(n=>n.GetString()).ToList();
                if (profileNote!=null) notes.Add(profileNote);
                if (notes.Count!=0) { warnings++;first??=notes.First(); }
                ok++;
                summary.Add(new {Source=Path.GetFileName(input),Folder=label, Success=true,Warnings=notes,Split=split,OriginalImages=images,
                    Blend=root.GetProperty("BlendFile").GetString(),Fbx=root.TryGetProperty("FbxFile",out var f)?f.GetString():null});
            }
            catch (Exception ex) when (ex is not OperationCanceledException)
            {
                failed++;
                first??=ex.Message;
                summary.Add(new {Source=Path.GetFileName(input),Folder=label,Success=false,Error=ex.Message});
            }
        }
        await File.WriteAllTextAsync(Path.Combine(output,"处理汇总.json"),
            JsonSerializer.Serialize(summary,new JsonSerializerOptions{WriteIndented=true}),token);
        string msg=$"已生成 {ok} 份 Blender 工程，{warnings} 份有提示，{failed} 份失败。";
        return msg+(first==null?"":first+"　")+output;
    }
}


