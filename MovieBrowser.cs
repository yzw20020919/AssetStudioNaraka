using System.Diagnostics;
using System.IO;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media.Imaging;
using Microsoft.Win32;

namespace NarakaAssetDesk;

public partial class MovieBrowser:Window
{
    readonly CancellationTokenSource stop=new();
    readonly string local;
    string config=MovieCatalog.Standard;
    MovieCatalog? movie;
    List<MovieEntry> data=[],shown=[];
    HashSet<string> live=[],added=[];
    bool busy;
    public string SelectedPath {get;private set;}="";
    public string SelectedCode {get;private set;}="";
    public MovieBrowser(string current,string initial="")
    {
        local=current;
        InitializeComponent();
        Width=Math.Min(Width,SystemParameters.WorkArea.Width*.96);
        Height=Math.Min(Height,SystemParameters.WorkArea.Height*.94);
        Mode.ItemsSource=new[]{"角色时装","动作","展示动作","表情动作","面部表情","挂饰","武器","展台"};
        Mode.SelectedIndex=0;
        Search.Text=initial;
        Loaded+=async (_,_)=>await Load(config);
        Closed+=(_,_)=>stop.Cancel();
    }
    void SetBusy(bool value)
    {
        busy=value;
        Pick.IsEnabled=Reload.IsEnabled=Inspect.IsEnabled=!value;
        Filters.IsEnabled=Rows.IsEnabled=Live.IsEnabled=Baseline.IsEnabled=!value && movie!=null;
        Save.IsEnabled=!value && shown.Count>0;
        UpdateDetails();
    }
    async Task Load(string file)
    {
        if(busy)return;
        SetBusy(true);
        Info.Text="正在读取本机目录并核对两个索引…";
        try {
            var token=stop.Token;
            var catalog=await Task.Run(()=>MovieCatalog.Read(file,token),token);
            var result=await Task.Run(()=>MovieIndex.Match(catalog,local,WardrobeIndex.Archive,token),token);
            if(stop.IsCancellationRequested)return;
            config=file;movie=catalog;data=result.Rows;
            live.Clear();Screen.IsChecked=Screen.IsEnabled=false;
            NewOnly.IsChecked=false;
            var counts=data.Where(x=>x.IsClip||x.Kind=="角色时装").GroupBy(x=>x.Kind).Select(g=>$"{g.Key} {g.Count():N0}");
            Versions.Text=$"雷火配置 {movie.Updated:yyyy-MM-dd HH:mm}    ·    "+result.Summary;
            Versions.ToolTip=config;
            Info.Text=string.Join("    ·    ",counts)+"    ·    本地有效预览 "+data.Count(x=>x.ImagePath!=null).ToString("N0");
            added.Clear();
            try{
                var path=MovieIndex.Snapshot;
                if(!File.Exists(path) && file.Equals(MovieCatalog.Standard,StringComparison.OrdinalIgnoreCase))
                    MovieIndex.SaveBaseline(movie,path);
                if(File.Exists(path)){
                    added=MovieIndex.Compare(movie,path);
                    Info.Text+=$"    ·    较 {File.GetLastWriteTime(path):MM-dd} 基准新增 {added.Count} 个造型";
                }else Info.Text+="    ·    尚未建立对比基准";
            }catch(Exception ex){Info.Text+="    ·    基准未读取，"+ex.Message;}
        }catch(OperationCanceledException){}
        catch(Exception ex){Info.Text=(movie==null?"":"保留上次结果。")+ex.Message;}
        finally {SetBusy(false);Apply();}
    }
    private async void RefreshClick(object sender,RoutedEventArgs e)=>await Load(config);
    private async void PickFile(object sender,RoutedEventArgs e)
    {
        var dlg=new OpenFileDialog{Title="选择雷火映画的角色及动作目录",Filter="目录文件|d90_resource_config.bytes|配置文件|*.bytes"};
        if(dlg.ShowDialog(this)==true)await Load(dlg.FileName);
    }
    private void SetBase(object sender,RoutedEventArgs e)
    {
        if(movie==null || busy)return;
        if(MessageBox.Show(this,"将本次的演员 ID 用作后续比较基准？旧基准将备份，当前新增计数会归零。","更新对比基准",MessageBoxButton.OKCancel)!=MessageBoxResult.OK)return;
        try{
            MovieIndex.SaveBaseline(movie,MovieIndex.Snapshot);
            added.Clear();NewOnly.IsChecked=false;
            Info.Text="已保存本次演员列表。后续刷新时可勾选「雷火新增」查看新增的造型。";
            Apply();
        }catch(Exception ex){Info.Text=ex.Message;}
    }

    // Read card labels through the accessibility tree only. Do not select a card or touch the scene.
    internal sealed record FrontList(HashSet<(string Hero,string Title)> Cards,string Last,string Time);
    internal static FrontList FrontCards()
    {
        using var client=Process.GetProcessesByName("Lhyh.Gui.Desktop.FirstVersion").FirstOrDefault(x=>x.MainWindowHandle!=IntPtr.Zero)
            ?? Process.GetProcessesByName("Lhyh.Gui.Desktop").FirstOrDefault(x=>x.MainWindowHandle!=IntPtr.Zero);
        if(client==null)throw new InvalidOperationException("未找到雷火映画窗口。请打开角色库并展开一名角色。");
        var root=AutomationElement.FromHandle(client.MainWindowHandle);
        var cards=root.FindAll(TreeScope.Descendants,new PropertyCondition(AutomationElement.ControlTypeProperty,ControlType.ListItem));
        var condition=new PropertyCondition(AutomationElement.ControlTypeProperty,ControlType.Text);
        var names=new HashSet<(string Hero,string Title)>();
        foreach(AutomationElement card in cards){
            if(!card.Current.Name.EndsWith("ActorTreeNode",StringComparison.Ordinal))continue;
            foreach(AutomationElement text in card.FindAll(TreeScope.Descendants,condition)){
                string label=text.Current.Name.Trim();
                if(label.Length>0)names.Add(("",label));
            }
        }
        if(names.Count==0){
            var branch=new PropertyCondition(AutomationElement.ControlTypeProperty,ControlType.TreeItem);
            string Label(AutomationElement node)=>node.FindFirst(TreeScope.Children,condition)?.Current.Name.Trim()??"";
            foreach(AutomationElement tree in root.FindAll(TreeScope.Descendants,
                new PropertyCondition(AutomationElement.ControlTypeProperty,ControlType.Tree))){
                foreach(AutomationElement category in tree.FindAll(TreeScope.Children,branch)){
                    if(Label(category)!="角色")continue;
                    foreach(AutomationElement group in category.FindAll(TreeScope.Children,branch)){
                        var hero=Label(group);
                        foreach(AutomationElement entry in group.FindAll(TreeScope.Children,branch)){
                            var label=Label(entry);
                            if(label.Length>0)names.Add((hero,label));
                        }
                    }
                }
            }
        }
        string last="",time="";
        try{
            // A scene event is historical. Never treat it as the selected UI item.
            var log=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"Lhyh","logs","lhyh.log");
            var start=client.StartTime;
            using var stream=new FileStream(log,FileMode.Open,FileAccess.Read,FileShare.ReadWrite|FileShare.Delete);
            stream.Position=Math.Max(0,stream.Length-512000);
            using var reader=new StreamReader(stream);
            while(reader.ReadLine() is {} line){
                if(line.Length<23 || !line.Contains("[Scene] Add actor.") ||
                    !DateTime.TryParseExact(line[..23],"yyyy-MM-dd HH:mm:ss,fff",System.Globalization.CultureInfo.InvariantCulture,
                    System.Globalization.DateTimeStyles.None,out var when) || when<start)continue;
                int pos=line.IndexOf("Actor: ",StringComparison.Ordinal),end=line.IndexOf(", InstanceId:",StringComparison.Ordinal);
                if(pos>=0 && end-pos is >7 and <100){
                    last=line[(pos+7)..end].Trim();time=when.ToString("HH:mm:ss");
                }
            }
        }catch(Exception ex) when(ex is IOException or UnauthorizedAccessException or InvalidOperationException or System.ComponentModel.Win32Exception){}
        if(names.Count==0 && last.Length==0)throw new InvalidOperationException("没有读到时装。请在雷火映画的角色库展开角色，再点「读取前台」。");
        return new(names,last,time);
    }
    private async void ReadLive(object sender,RoutedEventArgs e)
    {
        if(busy)return;
        SetBusy(true);
        Info.Text="正在核对雷火映画当前列出的角色卡片…";
        try{
            var front=await Task.Run(FrontCards).WaitAsync(TimeSpan.FromSeconds(12),stop.Token);
            var labels=front.Cards;
            var actors=data.Where(x=>x.Kind=="角色时装").ToList();
            var latest=actors.Where(x=>x.Title==front.Last).ToList();
            var hits=actors.Where(x=>labels.Contains((x.Hero,x.Title)) || labels.Contains(("",x.Title))).ToList();
            var names=hits.Select(x=>x.Title).ToHashSet();
            var unique=labels.Count(y=>y.Hero==""?names.Contains(y.Title):hits.Any(x=>x.Title==y.Title && x.Hero==y.Hero));
            var people=hits.GroupBy(x=>x.Hero).OrderByDescending(g=>g.Count()).Take(4).Select(g=>g.Key+" "+g.Count());
            Info.Text=labels.Count==0?"本次未读到列表，显示最近加入场景的造型":
                $"前台匹配 {unique} / {labels.Count}    ·    "+string.Join("    ",people)
                +(hits.Count>unique?"    ·    同名造型均列出，需核对角色":"")
                +(unique<labels.Count?"    ·    未匹配 "+string.Join("、",labels.Where(z=>!names.Contains(z.Title)).Select(z=>z.Title).Take(3)):"");
            if(front.Last.Length>0)Info.Text+=$"    ·    {front.Time} 最近加入   {front.Last}"+
                (latest.Count==1?"   "+latest[0].Id:latest.Count==0?"   目录未匹配":"   存在同名项");
            live=(labels.Count==0?latest:hits).Select(x=>x.Id).ToHashSet();
            Mode.SelectedIndex=0;Search.Clear();
            NewOnly.IsChecked=false;Screen.IsEnabled=true;Screen.IsChecked=true;
            SetBusy(false);Apply();
            if(latest.Count==1 && live.Contains(latest[0].Id)){
                Rows.SelectedItem=latest[0];Rows.ScrollIntoView(latest[0]);
            }
        }catch(OperationCanceledException){}
        catch(Exception ex){
            live.Clear();Screen.IsChecked=Screen.IsEnabled=false;
            Info.Text=ex is TimeoutException?"前台响应超时，可稍后重试。":ex.Message;
        }finally{if(busy){SetBusy(false);Apply();}}
    }

    private void Filter(object sender,RoutedEventArgs e){if(!busy && movie!=null)Apply();}
    private void Reset(object sender,RoutedEventArgs e)
    {
        Search.Clear();NewOnly.IsChecked=Screen.IsChecked=false;Apply();
    }
    void Apply()
    {
        string mode=Mode.SelectedItem as string??"角色时装";
        bool actor=mode=="角色时装",extra=mode is "挂饰" or "武器" or "展台";
        NewOnly.IsEnabled=actor && File.Exists(MovieIndex.Snapshot);
        Screen.IsEnabled=actor && (live.Count>0 || Screen.IsChecked==true);
        var words=Search.Text.Replace("卫青","魏轻").Split((char[]?)null,StringSplitOptions.RemoveEmptyEntries);
        var filtered=data.Where(x=>mode switch{
            "展示动作" or "表情动作"=>x.Kind=="动作" && x.Tags.Split(" / ").Contains(mode),
            _=>x.Kind==mode});
        if(actor && NewOnly.IsChecked==true)filtered=filtered.Where(x=>added.Contains(x.Id));
        if(actor && Screen.IsChecked==true)filtered=filtered.Where(x=>live.Contains(x.Id));
        if(words.Length>0)filtered=filtered.Where(x=>{
            var text=x.SearchText;
            return words.All(w=>text.Contains(w,StringComparison.OrdinalIgnoreCase));
        });
        shown=filtered.ToList();
        Rows.Columns[0].Header=extra?"分组":"角色";
        Rows.Columns[2].Header=actor?"演员 ID":extra?"目录键":"动作键";
        Rows.Columns[3].Header=actor?"本地预览":"时长 / 秒";
        foreach(var col in Rows.Columns.Skip(3))col.Visibility=extra?Visibility.Collapsed:Visibility.Visible;
        Rows.ItemsSource=shown;
        if(shown.Count>0){Rows.SelectedIndex=0;Rows.ScrollIntoView(shown[0]);}
        Save.IsEnabled=!busy && shown.Count>0;
        int candidates=shown.Count(x=>x.Match.Contains("候选"));
        Summary.Text=$"{mode}   {shown.Count:N0} 项    ·    "+(extra?"雷火映画本机目录":actor?
            $"已关联模型 {shown.Count(x=>x.Code.Length>0)-candidates}    ·    候选 {candidates}    ·    预览 {shown.Count(x=>x.ImagePath!=null):N0}":
            $"同名 .anim {shown.Count(x=>x.Match=="同名 .anim"):N0}    ·    可配对 {shown.Count(x=>x.Partner.Length>0):N0}    ·    时长不同 {shown.Count(x=>x.PartnerNote.StartsWith("时长不同"))}");
        UpdateDetails();
    }
    private void PickRow(object sender,RoutedEventArgs e)=>UpdateDetails();
    void UpdateDetails()
    {
        Thumb.Visibility=Visibility.Collapsed;Thumb.Source=null;
        ShowPair.Visibility=Visibility.Collapsed;
        CopyKey.IsEnabled=UseLocal.IsEnabled=UseOld.IsEnabled=false;
        if(busy || Rows.SelectedItem is not MovieEntry x){
            Caption.Text=busy?"正在读取…":"没有匹配项";
            Details.Text=State.Text=Explanation.Text="";return;
        }
        bool actor=x.Kind=="角色时装";
        Caption.Text=(x.Hero.Length>0 && !x.Title.StartsWith(x.Hero+"·")?x.Hero+"   ":"")+x.Title;
        State.Text=x.Match+(x.Added?"    ·    安装索引新增":"");
        Details.Text=actor?$"演员 ID   {x.Id}\n{x.Code}":x.Id+"\n\n"+x.Tags;
        if(actor && x.ImagePath!=null){
            try{
                using var stream=File.OpenRead(x.ImagePath);
                var bmp=new BitmapImage();
                bmp.BeginInit();bmp.CacheOption=BitmapCacheOption.OnLoad;bmp.DecodePixelHeight=360;
                bmp.StreamSource=stream;bmp.EndInit();bmp.Freeze();Thumb.Source=bmp;Thumb.Visibility=Visibility.Visible;
            }catch(Exception){State.Text+="    ·    预览读取失败";}
        }
        CopyKey.Content=actor?"复制演员 ID":x.IsClip?"复制动作键":"复制目录键";CopyKey.IsEnabled=true;
        if(!actor && !x.IsClip){
            Explanation.Text="当前显示雷火映画的分组和目录键，暂未关联游戏模型。";
            UseLocal.Content="查当前";UseOld.Content="查归档";return;
        }
        if(x.Partner.Length>0){
            State.Text+="\n同名配对 · "+x.PartnerNote;
            ShowPair.Content=x.Kind=="动作"?"查看对应面部表情":"查看对应身体动作";
            ShowPair.Visibility=Visibility.Visible;
        }
        var fallback=actor && x.Code.Length==0;
        UseLocal.Content=fallback?"当前查角色":"查当前";
        UseOld.Content=fallback?"归档查角色":"查归档";
        var hasTerm=!fallback || GameIndex.Terms(x.Hero).Count>1;
        UseLocal.IsEnabled=hasTerm && File.Exists(local);
        UseOld.IsEnabled=hasTerm && File.Exists(WardrobeIndex.Archive);
        Explanation.Text=actor?(fallback?"数字 ID 对应雷火造型。暂未找到这套服装的主体编号，可按角色查看相关资源。":
            x.Match.Contains("候选")?"模型编号待核实。索引状态仅供核对候选，导出前请确认款式。":"模型编号来自已有本机记录。预览为雷火映画的本地缓存。"):
            "动作键可在游戏索引中查同名片段。面部表情还需核对控制器和表情键，身体动作需匹配骨架。";
        if(x.Current=="F728")Explanation.Text+="\n安装包存在，当前读取器不支持 F728。";
    }
    private void GoToPair(object sender,RoutedEventArgs e)
    {
        if(busy || Rows.SelectedItem is not MovieEntry x || x.Partner.Length==0)return;
        Mode.SelectedIndex=x.Kind=="动作"?4:1;
        Search.Text=x.Partner;
        if(shown.FirstOrDefault(row=>row.Id==x.Partner) is {} other){
            Rows.SelectedItem=other;Rows.ScrollIntoView(other);
        }
    }
    private void Choose(object sender,RoutedEventArgs e)
    {
        if(busy || Rows.SelectedItem is not MovieEntry x)return;
        SelectedCode=x.Kind!="角色时装"?x.Id:x.Code.Length>0?x.Code:x.Hero;
        SelectedPath=sender==UseOld?WardrobeIndex.Archive:local;
        DialogResult=true;
    }
    private void CopyId(object sender,RoutedEventArgs e)
    {
        if(Rows.SelectedItem is not MovieEntry x)return;
        try{Clipboard.SetText(x.Id);Summary.Text="已复制   "+x.Id;}
        catch(Exception ex){Summary.Text=ex.Message;}
    }
    private void SaveRows(object sender,RoutedEventArgs e)
    {
        var dialog=new SaveFileDialog{Title="导出当前筛选结果",FileName=$"雷火_{Mode.SelectedItem}_{DateTime.Now:yyyyMMdd_HHmmss}.csv",Filter="CSV|*.csv"};
        if(dialog.ShowDialog(this)!=true)return;
        try{MovieIndex.Export(dialog.FileName,shown);Summary.Text=$"已导出 {shown.Count:N0} 项到 "+dialog.FileName;}
        catch(Exception ex){Summary.Text=ex.Message;}
    }
    private async void Analyze(object sender,RoutedEventArgs e)
    {
        var dialog=new OpenFileDialog{Title="选择工作台导出的动画清单或原始对象",Filter="工作台动画|animation.json;animation-unity-object.bin"};
        if(busy || dialog.ShowDialog(this)!=true)return;
        var folder=Path.Combine(Path.GetDirectoryName(dialog.FileName)!,"动画诊断_"+DateTime.Now.ToString("yyyyMMdd_HHmmss_fff"));
        SetBusy(true);Summary.Text="检查曲线、采样和绑定中…";
        try{
            var msg=await Task.Run(()=>ClipReport.Analyze(dialog.FileName,folder));
            if(stop.IsCancellationRequested)return;
            Summary.Text="已生成诊断和通道表，"+folder;
            Summary.ToolTip=msg;
            Process.Start(new ProcessStartInfo(Path.Combine(folder,"动画诊断.txt")){UseShellExecute=true});
        }catch(Exception ex){Summary.Text=ex.Message;}
        finally{SetBusy(false);}
    }
}
