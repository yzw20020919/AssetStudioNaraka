using System.IO;
using System.Text.RegularExpressions;
using System.Diagnostics;
using System.Windows;
using System.Windows.Input;
using Microsoft.Win32;

namespace NarakaAssetDesk;

internal record Fashion(string Code, string Hero, string Title, string Change,
    IndexEntry? NewFile, IndexEntry? OldFile, string Now, string Before);
internal record Inventory(string Version, Dictionary<string,IndexEntry> Items);

internal static class WardrobeIndex
{
    public static readonly string Home=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"NarakaAssetDesk");
    public static readonly string Archive=Path.Combine(Home,"archive-20261117","StreamingAssets","AppRes.info");
    private static readonly Regex Costume = new(@"^(ch_[fm]_[a-z0-9_]+_lv_[a-z]+\d+)(?:_(?:\d{2,3}|pre|hg|ty|new|billboard|ui|bieli|summit1g|wuxin98|qianming|cs_qunbai|shroud|nishuihan|lirik))*(?:\.fbx|\.prefab)?$",RegexOptions.IgnoreCase|RegexOptions.CultureInvariant|RegexOptions.NonBacktracking);
    private static readonly Dictionary<string,string> Titles=new(StringComparer.OrdinalIgnoreCase) {
        ["ch_f_ming_weiqing_lv_ss1"]="谪星·北辰黯影",
        ["ch_f_ming_jiyingying_lv_ss1"]="谪星·叠玉绮纱",
        ["ch_f_ming_fengzhao_lv_s1"]="狩猎都市·千丝王蛛",
        ["ch_f_japan_onmyoji_lv_s0"]="标准服装（工程名）",
        ["ch_f_hanhaimomin_lv_ss2"]="丝路长歌·素雪流霞（候选）",
        ["ch_f_lanmeng_lv_s13"]="丝路长歌·郁金浓（候选）",
        ["ch_m_lixunhuan_lv_s4"]="丝路长歌·妙羽（候选）",
        ["ch_f_ming_yinziping_lv_s22"]="丝路长歌·鹿鸣衔光（候选）",
        ["ch_m_ming_wuchen_fox_lv_s21"]="倒反阴阳·狐踪（候选）",
        ["ch_m_patient_lv_s0"]="病号服男（候选）",
        ["ch_f_patient_lv_s0"]="病号服女（候选）"
    };

    public static Dictionary<string,string> Labels()
    {
        var names=new Dictionary<string,string>(Titles,StringComparer.OrdinalIgnoreCase);
        OutfitLibrary.Extend(names);
        return names;
    }

    public static string? Id(string filename)
    {
        var m=Costume.Match(filename);
        if (!m.Success) return null;
        string id=m.Groups[1].Value.ToLowerInvariant();
        return Regex.IsMatch(id,@"_(?:hair\d*|mask|ext\d+)_lv_") ? null : id;
    }

    public static int Rank(string name)
    {
        string stem=Path.GetFileNameWithoutExtension(name).ToLowerInvariant();
        string? id=Id(name);
        if(id==null)return 10;
        return stem[id.Length..] switch { ""=>0, "_billboard"=>1, "_pre"=>2, "_hg"=>3,
            "_ty"=>4, "_new"=>5, "_ui"=>8, "_billboard_ui"=>9, _=>6 };
    }

    public static string Resolve(string query,Dictionary<string,string>? labels=null)
    {
        if(!File.Exists(MovieCatalog.Standard) && MovieIndex.Known.TryGetValue(query.Trim(),out var known))return known;
        if (!query.Any(c=>c>127)) return query;
        if(GameIndex.Terms(query).Count>1)return query;
        labels??=Labels();
        var match=labels.Where(x=>x.Value.Equals(query,StringComparison.OrdinalIgnoreCase)).ToArray();
        if (match.Length==0)match=labels.Where(x=>x.Value.Contains(query,StringComparison.OrdinalIgnoreCase)).ToArray();
        return match.Length==1 ? match[0].Key : query;
    }

    public static Inventory Scan(string path,CancellationToken token)
    {
        string version="";
        var hits=GameIndex.Search(path,"",token,
            p=>p.StartsWith("assets/res/character/",StringComparison.OrdinalIgnoreCase)
              && p.EndsWith(".fbx",StringComparison.OrdinalIgnoreCase)
              && Id(Path.GetFileName(p))!=null,
            h=>version=$"{h[0]}  索引格式 {h[2]}  ·  {h[1]}");
        return new(version,hits.GroupBy(x=>Id(x.Name)!).ToDictionary(g=>g.Key,
            g=>g.OrderBy(x=>Rank(x.Name)).ThenBy(x=>x.Name).First()));
    }

    public static string State(IndexEntry? entry,bool archive)
    {
        if (entry==null) return "无记录";
        if (!File.Exists(entry.LocalPath))
            return archive && OfficialArchive.Probe(entry.LocalPath)=="官方归档可取" ? "未缓存 · 可取" : "文件缺失";
        var state=archive ? OfficialArchive.Probe(entry.LocalPath) : IndexExporter.Probe(entry.LocalPath);
        return state switch {
            "F728"=>"存在 · F728 未解",
            "目录可读"=>"存在 · 目录可读",
            "官方归档可取"=>"需重新获取",
            _=>"存在 · "+state
        };
    }

    public static List<Fashion> Compare(Inventory? current,Inventory? old,bool archive,CancellationToken token)
    {
        var titles=Labels();
        var items=new List<Fashion>();
        IEnumerable<string> codes=current?.Items.Keys.AsEnumerable() ?? [];
        foreach (var id in codes.Union(old?.Items.Keys.AsEnumerable() ?? []))
        {
            token.ThrowIfCancellationRequested();
            var a=current?.Items.GetValueOrDefault(id);
            var b=old?.Items.GetValueOrDefault(id);
            var change=current==null || old==null ? "未比较" : b==null ? "新增" : a==null ? "仅旧版" : "两版";
            items.Add(new(id,GameIndex.Hero(id),titles.GetValueOrDefault(id,"待匹配"),change,
                a,b,State(a,false),State(b,archive)));
        }
        return items.OrderByDescending(x=>x.Change=="新增").ThenBy(x=>x.Title=="待匹配")
            .ThenBy(x=>x.Hero).ThenBy(x=>x.Code).ToList();
    }

    public static string MovieInfo()
    {
        string dir=@"E:\Game\Netease\雷火映画";
        string exe=Path.Combine(dir,"Lhyh.Gui.Desktop.exe");
        var file=new FileInfo(Path.Combine(dir,"Assets","d90_resource_config.bytes"));
        var log=Path.Combine(Path.GetDirectoryName(Home)!,"Lhyh","logs","lhyh.log");
        string line=File.Exists(exe) ? "雷火映画 "+FileVersionInfo.GetVersionInfo(exe).FileVersion : "雷火映画未定位";
        if(file.Exists) line+=$"  ·  资源配置修改于 {file.LastWriteTime:yyyy-MM-dd HH:mm}";
        try {
            if(File.Exists(log)){
                using var stream=new FileStream(log,FileMode.Open,FileAccess.Read,FileShare.ReadWrite|FileShare.Delete);
                stream.Position=Math.Max(0,stream.Length-2000000);
                using var reader=new StreamReader(stream);
                var names=new List<string>();
                while(reader.ReadLine() is {} row)
                {
                    if(!row.Contains("[Scene] Add actor."))continue;
                    var match=Regex.Match(row,@"Actor: ([^,\r\n]{1,50}), InstanceId:");
                    if(match.Success)names.Add(match.Groups[1].Value);
                }
                if(names.Count>0)line+="\n最近加载的演员（仅名称记录）   "+string.Join("  /  ",names.AsEnumerable().Reverse().Distinct().Take(4));
            }
        } catch(Exception e) when(e is IOException or UnauthorizedAccessException){line+="  ·  加载记录暂不可读";}
        return line;
    }

    public static async Task<string> Test(IndexEntry entry,CancellationToken token)
    {
        if(!File.Exists(entry.LocalPath))return "本地没有完整资源包";
        var status=IndexExporter.Probe(entry.LocalPath);
        if(status!="目录可读")return status+"，不能读取对象";
        var folder=Directory.CreateTempSubdirectory("nd-check-").FullName;
        try {
            await Task.Run(()=>BundleReader.Unpack(entry.LocalPath,folder,token),token);
            var scan=await WorkerClient.ScanAsync(folder,token);
            var match=scan.Items.FirstOrDefault(x=>x.Kind=="Model" &&
              (string.Equals(x.LogicalPath,entry.LogicalPath,StringComparison.OrdinalIgnoreCase) ||
               x.LogicalPaths?.Contains(entry.LogicalPath,StringComparer.OrdinalIgnoreCase)==true));
            return match!=null ? $"已解析模型对象 · {match.Name}" : $"可读 {scan.Items.Count} 个对象，未核实目标模型";
        } finally {
            CabSession.Release(folder);
            if(Directory.Exists(folder))Directory.Delete(folder,true);
        }
    }

    public static string Part(string path,string id)
    {
        string p=path.ToLowerInvariant(), name=Path.GetFileName(p);
        string stem=id.Split("_lv_")[0], lv=id.Split("_lv_")[1];
        var gender=id.StartsWith("ch_f_")?"female":"male";
        var key=stem.Replace("_cn","").Split('_').Last();
        if(p.Contains("/effect/")||p.Contains("/animation/")||p.Contains("/gui/"))return "";
        if(name.EndsWith(".fbx") && p.StartsWith("assets/res/character/") && Id(name)==id)return "衣装主体";
        if(name.EndsWith(".prefab") && Id(name)==id)return "装配预制";
        if(name==id+"_rule.asset")return "洗练规则";
        if(p.Contains("/character/"+gender+"/base/") && (name.StartsWith(gender+"_face01_") ||
            name.StartsWith(gender+"_eye01_") || name.StartsWith(gender+"_body_") || name.EndsWith(".fbx")))
            return name.Contains("body")?"共用身体":"共用脸眼";
        if(!name.Contains("_"+key+"_") && !name.Contains("_"+key+".") && !p.Contains("/"+stem+"/"))return "";
        if(p.Contains("/nielian/")||name.Contains("_face")||name.Contains("_eye"))return "面部候选";
        if(name.Contains("_hair")||name.Contains("_scalp"))
            return id switch {
                "ch_f_ming_weiqing_lv_ss1" when name==stem+"_hair_lv_b0.prefab"=>"参考发型",
                "ch_f_ming_jiyingying_lv_ss1" when name==stem+"_hair_lv_s12_ui.prefab"=>"参考发型",
                "ch_f_ming_fengzhao_lv_s1" when name=="ch_f_fengzhao_hair_lv_b0_ui.prefab"=>"参考发型",
                _=>"发型候选"
            };
        if(name.Contains("_ornament_")||p.Contains("extra_part/"))return "饰品候选";
        if(name.StartsWith(stem+"_body_")&&!name.Contains("_lv_"))return "身体候选";
        if(name.Contains("_lv_"+lv+"_")||name.Contains("_lv_"+lv+"."))return "衣装关联";
        return "";
    }
}

public partial class Outfits : Window
{
    private readonly string local;
    private string oldPath=WardrobeIndex.Archive;
    private readonly CancellationTokenSource stop=new();
    private List<Fashion> rows=[];
    private Dictionary<string,List<MovieEntry>> actors=[];
    private bool refreshingChoices;
    private bool busy;
    internal string? SelectedPath,SelectedCode;
    public Outfits(string current)
    {
        InitializeComponent();
        Width=Math.Min(Width,SystemParameters.WorkArea.Width*0.96);
        Height=Math.Min(Height,SystemParameters.WorkArea.Height*0.94);
        local=current;
        Loaded+=async (_,_)=>await Reload();
        Closed+=(_,_)=>stop.Cancel();
    }
    private async Task Reload()
    {
        if(busy)return;
        busy=true;Baseline.IsEnabled=false;GridItems.IsEnabled=false;
        rows=[];Apply();Versions.Text="正在读取索引…";Movie.Text="";
        Result.Text="正在对比主模型编号并检查本地文件…";
        try {
            var ct=stop.Token;
            var result=await Task.Run(()=>{
                var a=File.Exists(local)?WardrobeIndex.Scan(local,ct):null;
                var b=File.Exists(oldPath)?WardrobeIndex.Scan(oldPath,ct):null;
                var detail=WardrobeIndex.MovieInfo();
                Dictionary<string,List<MovieEntry>> choices=[];
                try{
                    var catalog=MovieCatalog.Read(MovieCatalog.Standard,ct,true);
                    choices=catalog.Entries.GroupBy(x=>x.Hero).ToDictionary(g=>g.Key,g=>g.ToList());
                }catch(Exception ex) when(ex is not OperationCanceledException){detail+="\n造型列表不可用，"+ex.Message;}
                return (a,b,list:WardrobeIndex.Compare(a,b,oldPath==WardrobeIndex.Archive,ct),movie:detail,choices);
            },ct);
            Versions.Text=$"当前  {result.a?.Version??"未找到索引"}    ｜    对照  {result.b?.Version??"无索引，请查询一次归档或选择文件"}";
            Versions.ToolTip=local+"\n"+oldPath;
            Movie.Text=result.movie;
            rows=result.list;actors=result.choices;
            Result.Text="双击查看配套。实测只读本地包，不下载。";
        } catch(Exception ex){Versions.Text="版本检查未完成";Result.Text=ex.Message;}
        finally {busy=false;GridItems.IsEnabled=Baseline.IsEnabled=true;Apply();}
    }
    private async void RefreshClick(object sender,RoutedEventArgs e)=>await Reload();
    private async void PickOld(object sender,RoutedEventArgs e)
    {
        var dlg=new OpenFileDialog{Filter="索引|*.info|全部|*.*",FileName="AppRes.info"};
        if(dlg.ShowDialog(this)==true){oldPath=dlg.FileName;await Reload();}
    }
    private void Filter(object sender,RoutedEventArgs e){if(IsLoaded)Apply();}
    private void Apply()
    {
        var term=Search.Text.Trim().Replace("卫青","魏轻");
        term=WardrobeIndex.Id(term)??term;
        var terms=term.Split((char[]?)null,StringSplitOptions.RemoveEmptyEntries);
        var list=rows.Where(r=>(OnlyNew.IsChecked!=true||r.Change=="新增") &&
           terms.All(t=>(r.Code+" "+r.Title+" "+r.Hero+" "+ActorId(r)).Contains(t,StringComparison.OrdinalIgnoreCase))).ToList();
        GridItems.ItemsSource=list;
        Summary.Text=$"当前 {rows.Count(x=>x.NewFile!=null)} 套   ·   对照 {rows.Count(x=>x.OldFile!=null)} 套   ·   新增 {rows.Count(x=>x.Change=="新增")} 套   ·   显示 {list.Count} 套";
        GridItems.SelectedItem=list.FirstOrDefault();ShowRow();
    }
    private void Picked(object sender,RoutedEventArgs e){if(IsLoaded){ShowRow();if(!busy)Result.Text="实测只读取本地包，不下载。";}}
    private string ActorId(Fashion item)
    {
        if(!actors.TryGetValue(item.Hero,out var choices))return "";
        var title=item.Title.Replace("（候选）","");
        var matches=choices.Where(x=>x.Title==title).Take(2).ToArray();
        return matches.Length==1?matches[0].Id:"";
    }
    private void PickActor(object sender,RoutedEventArgs e)
    {
        if(refreshingChoices || busy || ActorPick.SelectedIndex<1 || GridItems.SelectedItem is not Fashion item)return;
        var entry=actors[item.Hero][ActorPick.SelectedIndex-1];
        CustomTitle.Text=entry.Title;
        Result.Text="只填入名称。请核对模型与演员 "+entry.Id+" 的款式后再保存。";
    }
    private void ShowRow()
    {
        var item=GridItems.SelectedItem as Fashion;
        BindTitle.IsEnabled=!busy&&item!=null;
        LocalProject.Visibility=item!=null && OutfitLibrary.Project(item.Code)!=null?Visibility.Visible:Visibility.Collapsed;
        LocalProject.IsEnabled=!busy;
        CustomTitle.Text=item?.Title=="待匹配"?"":item?.Title??"";
        var id=item==null?"":ActorId(item);
        var choices=item==null?[]:actors.GetValueOrDefault(item.Hero)??[];
        refreshingChoices=true;
        ActorPick.ItemsSource=new[]{choices.Count==0?"暂无雷火造型":$"选择雷火造型（{choices.Count}）"}.Concat(choices.Select(x=>x.Id+"   "+x.Title)).ToList();
        ActorPick.SelectedIndex=choices.FindIndex(x=>x.Id==id)+1;
        ActorPick.IsEnabled=!busy && choices.Count>0;
        refreshingChoices=false;
        UseLocal.IsEnabled=!busy && item?.NewFile!=null;
        UseOld.IsEnabled=!busy && item?.OldFile!=null;
        Verify.IsEnabled=!busy && (File.Exists(item?.NewFile?.LocalPath)||File.Exists(item?.OldFile?.LocalPath));
        Evidence.Text=item==null?"暂无符合条件的服装":(item.NewFile??item.OldFile)!.Name+"    ·    "+
            (id.Length>0?"雷火演员 "+id+"    ·    ":"")+
            (item.Title.Contains("候选")?"候选编号，尚未核实外观":"按主模型编号对比，目录可读不保证依赖完整");
    }
    private void SaveTitle(object sender,RoutedEventArgs e)
    {
        if (busy || GridItems.SelectedItem is not Fashion item)return;
        var title=CustomTitle.Text.Trim();
        if(title==item.Title)return;
        try{
            OutfitLibrary.SaveName(item.Code,title);
            var revised=item with {Title=WardrobeIndex.Labels().GetValueOrDefault(item.Code,"待匹配")};
            rows[rows.IndexOf(item)]=revised;
            Apply();
            if(GridItems.Items.Contains(revised)){GridItems.SelectedItem=revised;GridItems.ScrollIntoView(revised);}
            Result.Text=title.Length==0?"已清除本地别名":"名称已保存到本机，后续查询自动匹配";
        }catch(Exception ex){Result.Text="未更改名称表。"+ex.Message;}
    }
    private void LocateProject(object sender,RoutedEventArgs e)
    {
        if(GridItems.SelectedItem is not Fashion item || OutfitLibrary.Project(item.Code) is not {} file)return;
        try{Process.Start(new ProcessStartInfo("explorer.exe",$"/select,\"{file}\""){UseShellExecute=true});}
        catch(Exception ex){Result.Text=ex.Message;}
    }
    private async void Check(object sender,RoutedEventArgs e)
    {
        if(busy||GridItems.SelectedItem is not Fashion item)return;
        busy=true;GridItems.IsEnabled=Baseline.IsEnabled=Search.IsEnabled=OnlyNew.IsEnabled=false;ShowRow();
        Result.Text="正在校验本地模型…";
        var msg=new List<string>();
        try{
            foreach(var (name,entry) in new[]{("当前",item.NewFile),("对照",item.OldFile)})
                if(entry!=null && File.Exists(entry.LocalPath))
                    try {msg.Add(name+" "+await WardrobeIndex.Test(entry,stop.Token));}
                    catch(Exception ex) when(ex is not OperationCanceledException){msg.Add(name+" "+ex.Message);}
            Result.Text=string.Join("\n",msg);
        } catch(OperationCanceledException){}
        finally{busy=false;GridItems.IsEnabled=Baseline.IsEnabled=Search.IsEnabled=OnlyNew.IsEnabled=true;ShowRow();}
    }
    private void DoubleClick(object sender,MouseButtonEventArgs e){if(UseLocal.IsEnabled)Current(sender,e);else if(UseOld.IsEnabled)Old(sender,e);}
    private void Current(object sender,RoutedEventArgs e)=>Choose(local);
    private void Old(object sender,RoutedEventArgs e)=>Choose(oldPath);
    private void Choose(string source)
    {
        if(busy||GridItems.SelectedItem is not Fashion item)return;
        SelectedCode=item.Code;SelectedPath=source;DialogResult=true;
    }
}

