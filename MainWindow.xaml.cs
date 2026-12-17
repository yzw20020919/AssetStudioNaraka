using System.Diagnostics;
using System.ComponentModel;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using Microsoft.Win32;

namespace NarakaAssetDesk;

public sealed class AssetRow(string name, string kind, string location, string id, string source) : INotifyPropertyChanged
{
    public string Name { get; } = name;
    public string Part { get; init; } = "";
    public string Kind { get; } = kind;
    public string Location { get; } = location;
    public string Id { get; } = id;
    public string Source { get; } = source;
    private string directoryStatus = "";
    public string DirectoryStatus
    {
        get => directoryStatus;
        set
        {
            if (value == directoryStatus) return;
            directoryStatus = value;
            PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(nameof(DirectoryStatus)));
        }
    }
    public event PropertyChangedEventHandler? PropertyChanged;
    public string EntryType => Kind=="Model" && Location.EndsWith(".prefab",StringComparison.OrdinalIgnoreCase)
        ? "预制体" : Kind=="Model" && Location.EndsWith(".fbx",StringComparison.OrdinalIgnoreCase) ? "FBX" : DisplayKind;
    public string DisplayKind => Kind switch
    {
        "Model" => "模型", "Texture" => "贴图", "Material" => "材质", "Animation" => "动画",
        "Skeleton" => "骨架", "Prefab" => "预制体", "Other" => "其他", _ => Kind
    };
}

public partial class MainWindow : Window
{
    private readonly string settingsPath = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "NarakaAssetDesk", "settings.json");
    private sealed record Preferences(string? Library = null, string? Index = null, string? LastExport = null);
    private Preferences settings = new();
    private readonly List<string> presetFolders = new();
    private readonly List<string> scratchFolders = new();
    private List<AssetRow> catalog = new(), indexItems = new(), visible = new();
    private string libraryPath = "", indexPath = "", scannedLibrary = "", searchedIndex = "";
    private string officialIndexPath = "";
    private Dictionary<string,long> downloadSizes = new(StringComparer.OrdinalIgnoreCase);
    private bool officialMode, searchedOfficial;
    private string libraryQuery = "", indexQuery = "", confirmedQuery = "";
    private bool indexMode, initialized, updating, closingAfterCancel;
    private CancellationTokenSource? running;
    private static readonly string[] Types = ["全部类型", "模型", "贴图", "材质", "动画", "骨架", "预制体", "其他"];

    public MainWindow()
    {
        InitializeComponent();
        Preview.FileRequested += ShowFile;
        Width = Math.Min(Width,SystemParameters.WorkArea.Width*0.96);
        Height = Math.Min(Height,SystemParameters.WorkArea.Height*0.94);
        SourcePath.AddHandler(TextBox.TextChangedEvent, new TextChangedEventHandler(SourceChanged));
    }

    private static string Normalized(string? input)
    {
        try { return string.IsNullOrWhiteSpace(input) ? "" : Path.TrimEndingDirectorySeparator(Path.GetFullPath(input.Trim().Trim('"'))); }
        catch (Exception ex) when (ex is ArgumentException or IOException or NotSupportedException) { return ""; }
    }

    private bool SameSource() => indexMode
        ? officialMode == searchedOfficial && string.Equals(officialMode ? officialIndexPath : Normalized(SourcePath.Text), searchedIndex, StringComparison.OrdinalIgnoreCase)
        : string.Equals(Normalized(SourcePath.Text), scannedLibrary, StringComparison.OrdinalIgnoreCase);

    private void SourceChanged(object sender, TextChangedEventArgs e)
    {
        if (initialized && !updating) Refresh();
    }

    private void OnLoaded(object sender, RoutedEventArgs e)
    {
        if (initialized) return;
        try
        {
            if (File.Exists(settingsPath)) settings = JsonSerializer.Deserialize<Preferences>(File.ReadAllText(settingsPath)) ?? new();
        }
        catch (Exception ex) when (ex is IOException or JsonException or UnauthorizedAccessException) { }
        var previousWork = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "Documents", "Codex", "2026-11-20", "e-game-3d", "work");
        foreach (var name in new[] { "yoto_hg", "yoto", "npc_cab", "sample_large", "sample" })
        {
            string path = Path.Combine(previousWork, name);
            if (Directory.Exists(path)) presetFolders.Add(path);
        }
        string savedSource = settings.Library ?? "";
        bool available = Directory.Exists(savedSource) || File.Exists(savedSource);
        if (available && !presetFolders.Contains(savedSource, StringComparer.OrdinalIgnoreCase))
            presetFolders.Insert(0, savedSource);
        libraryPath = available ? savedSource : presetFolders.FirstOrDefault() ?? "";
        var sourceIndex = @"E:\Game\Steam\Steam\steamapps\common\NARAKA BLADEPOINT\NarakaBladepoint_Data\StreamingAssets\AppRes.info";
        indexPath = File.Exists(settings.Index) ? settings.Index : File.Exists(sourceIndex) ? sourceIndex : "";
        initialized = true;
        UpdateFinishControls();
        Kind.ItemsSource = Types;
        SetMode(true);
        IndexOrigin.SelectedIndex = 1;
    }

    private void OnClosing(object? sender, System.ComponentModel.CancelEventArgs e)
    {
        if (running == null) return;
        e.Cancel = true;
        closingAfterCancel = true;
        Hide();
        running.Cancel();
    }

    private void OnClosed(object? sender, EventArgs e)
    {
        CabSession.Release();
        Remember();
        CleanUp();
    }

    private void CleanUp()
    {
        foreach (var path in scratchFolders)
        {
            try { if (Directory.Exists(path)) Directory.Delete(path, true); } catch (IOException) { } catch (UnauthorizedAccessException) { }
        }
    }

    private void Remember()
    {
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(settingsPath)!);
            string temp = settingsPath + "." + Guid.NewGuid().ToString("N") + ".tmp";
            File.WriteAllText(temp, JsonSerializer.Serialize(settings));
            File.Move(temp, settingsPath, true);
        }
        catch (IOException) { } catch (UnauthorizedAccessException) { }
    }

    private async void CompareOutfits(object sender,RoutedEventArgs e)
    {
        if(running!=null)return;
        var current=indexMode && !officialMode ? Normalized(SourcePath.Text) : indexPath;
        var dlg=new Outfits(current){Owner=this};
        if(dlg.ShowDialog()!=true)return;
        await RouteToIndex(dlg.SelectedPath!,dlg.SelectedCode!);
    }

    private async void BrowseMovies(object sender,RoutedEventArgs e)
    {
        if(running!=null)return;
        var current=indexMode && !officialMode ? Normalized(SourcePath.Text) : indexPath;
        var initial=indexMode && indexItems.Count==0 && confirmedQuery==Query.Text.Trim() && Hint.Text.StartsWith("雷火目录")
            ?confirmedQuery:"";
        var dlg=new MovieBrowser(current,initial){Owner=this};
        if(dlg.ShowDialog()==true)await RouteToIndex(dlg.SelectedPath,dlg.SelectedCode);
    }

    private async Task RouteToIndex(string path,string code)
    {
        if(!indexMode)SetMode(true);
        IndexOrigin.SelectedIndex=path==WardrobeIndex.Archive?1:0;
        if(!officialMode)SourcePath.Text=path;
        WithinResults.Clear();ReadableOnly.IsChecked=false;Kind.SelectedIndex=0;
        Query.Text=code;
        await LoadSourceAsync();
        if(visible.FirstOrDefault(r=>r.Part=="衣装主体") is {} chosen)
        {
            Table.SelectedItem=chosen;Table.ScrollIntoView(chosen);
        }
    }

    private void ShowLibrary(object sender, RoutedEventArgs e) { if (indexMode) SetMode(false); }
    private void ShowIndex(object sender, RoutedEventArgs e) { if (!indexMode) SetMode(true); }

    private void IndexOriginChanged(object sender, SelectionChangedEventArgs e)
    {
        if (!initialized || updating || !indexMode || running != null) return;
        if (!officialMode) indexPath = SourcePath.Text.Trim();
        officialMode = IndexOrigin.SelectedIndex == 1;
        indexItems.Clear();
        downloadSizes.Clear();
        confirmedQuery = searchedIndex = "";
        SetMode(true);
    }

    private void SetMode(bool toIndex)
    {
        updating = true;
        if (indexMode) indexQuery = Query.Text; else libraryQuery = Query.Text;
        indexMode = toIndex;
        Heading.Text = toIndex ? "游戏安装索引" : "本地资源库";
        Hint.Text = !toIndex ? "读取 CAB 中的模型、贴图、材质及动画对象。每个 FBX 对应一份同名 JSON。"
            : officialMode ? "当前为 11 月 17 日归档。新时装和演员 ID 请查「雷火目录」。双击预览、读取和导出时按需下载整包。"
            : "输入角色、已登记时装名或完整编号。F728 包只显示索引，顶部可对比版本。";
        SourceLabel.Text = toIndex ? "索引文件" : "CAB 目录";
        SourcePath.ItemsSource = toIndex ? null : presetFolders.ToArray();
        SourcePath.Text = toIndex ? indexPath : libraryPath;
        IndexOrigin.Visibility = toIndex ? Visibility.Visible : Visibility.Collapsed;
        bool archive = toIndex && officialMode;
        SourceLabel.Visibility = SourcePath.Visibility = Browse.Visibility = archive ? Visibility.Collapsed : Visibility.Visible;
        ArchiveInfo.Visibility = DownloadEstimate.Visibility = archive ? Visibility.Visible : Visibility.Collapsed;
        ReadableOnly.Content = archive ? "只看可获取的包" : "只看目录可读";
        Query.Text = toIndex ? indexQuery : libraryQuery;
        Query.ToolTip = toIndex ? "例如 崔三娘、迦南、yaodaoji；按 Enter 查询" : "例如 崔三娘、迦南、yaodaoji、body02";
        Read.Content = toIndex ? "查询索引" : "读取目录";
        Kind.SelectedIndex = 0;
        IndexFilters.Visibility = BundleStateColumn.Visibility = Locate.Visibility = ReadBundle.Visibility = CsvExport.Visibility =
            toIndex ? Visibility.Visible : Visibility.Collapsed;
        LibraryNav.Background = Brush(toIndex ? "#171E2A" : "#344A62"); LibraryNav.Foreground = Brush(toIndex ? "#FFFFFF" : "#94DDFF");
        IndexNav.Background = Brush(toIndex ? "#344A62" : "#171E2A"); IndexNav.Foreground = Brush(toIndex ? "#94DDFF" : "#FFFFFF");
        updating = false;
        Refresh();
        Status.Text = toIndex ? archive ? "选择角色或输入关键词后按 Enter 查询官方旧版。" : "选择 AppRes.info，输入关键词后按 Enter。" : catalog.Count > 0 ? $"已读取 {catalog.Count:N0} 个资源对象。" : "选择含 CAB 文件的目录，然后点击「读取目录」。";
        UpdateButtons();
    }

    private static SolidColorBrush Brush(string hex) => new((Color)ColorConverter.ConvertFromString(hex));
    private void QueryChanged(object sender, TextChangedEventArgs e) { if (initialized && !updating) Refresh(); }
    private void IndexFilterChanged(object sender, RoutedEventArgs e) { if (initialized && !updating) Refresh(); }
    private void KindChanged(object sender, SelectionChangedEventArgs e) { if (initialized && !updating) Refresh(); }
    private void SelectionChanged(object sender, SelectionChangedEventArgs e) { if (initialized && !updating) UpdateButtons(); }
    private async void SearchKey(object sender, KeyEventArgs e)
    {
        if (e.Key != Key.Enter || running != null) return;
        e.Handled = true;
        if (indexMode || !string.Equals(SourcePath.Text.Trim(),scannedLibrary,StringComparison.OrdinalIgnoreCase)) await LoadSourceAsync();
        else Refresh();
    }

    private void Refresh()
    {
        string query = Query.Text.Trim();
        var rows = indexMode ? indexItems : catalog;
        bool stale = !SameSource() || (indexMode && !string.Equals(query, confirmedQuery, StringComparison.OrdinalIgnoreCase));
        var terms = string.IsNullOrEmpty(query) || indexMode ? Array.Empty<string>() : GameIndex.Terms(query).ToArray();
        string? type = Kind.SelectedIndex > 0 ? Kind.SelectedItem as string : null;
        string detail = indexMode ? WithinResults.Text.Trim() : "";
        var part=indexMode && PartFilter.SelectedIndex>0 ? PartFilter.SelectedItem as string : null;
        visible = stale ? [] : rows.Where(r => (type == null || r.DisplayKind == type) && (part==null||r.Part==part) &&
            (!indexMode || ReadableOnly.IsChecked != true || r.DirectoryStatus == "目录可读" || (officialMode && r.DirectoryStatus == "官方归档可取")) &&
            (detail.Length == 0 || r.Location.Contains(detail, StringComparison.OrdinalIgnoreCase) || r.Name.Contains(detail, StringComparison.OrdinalIgnoreCase) || r.Part.Contains(detail,StringComparison.OrdinalIgnoreCase)) &&
            (terms.Length == 0 || terms.Any(t => r.Name.Contains(t,StringComparison.OrdinalIgnoreCase) || r.Location.Contains(t,StringComparison.OrdinalIgnoreCase)))).ToList();
        bool outfit=indexMode && !stale && rows.Any(x=>x.Part.Length>0);
        PartColumn.Visibility=PartFilter.Visibility=outfit?Visibility.Visible:Visibility.Collapsed;
        WithinLabel.Visibility=outfit?Visibility.Collapsed:Visibility.Visible;
        Table.ItemsSource = visible;
        Empty.Visibility = visible.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
        Empty.Text = indexMode
            ? (string.IsNullOrEmpty(query) ? "请输入角色名或资源名" : stale ? "按 Enter 查询该关键词" :
                indexItems.Count > 0 ? "当前筛选条件下没有匹配条目" : "没有匹配的索引条目")
            : (scannedLibrary == "" || stale ? "选择目录并点击「读取目录」" : "没有与当前条件匹配的资源");
        SearchInIndex.Visibility = !indexMode && !stale && query.Length > 0 && visible.Count == 0
            ? Visibility.Visible : Visibility.Collapsed;
        UpdateButtons();
    }

    private void UpdateButtons()
    {
        bool busy = running != null;
        int selected = Table.SelectedItems.Count;
        Count.Text = $"{visible.Count:N0} 项  ·  已选 {selected:N0}";
        SelectAll.IsEnabled = !busy && visible.Count > 0;
        CsvExport.IsEnabled = !busy && selected>0;
        bool CanRead(AssetRow r)=>!indexMode || r.DirectoryStatus=="目录可读" || (officialMode && r.DirectoryStatus=="官方归档可取");
        Export.IsEnabled = CsvExport.IsEnabled && (!indexMode || Table.SelectedItems.Cast<AssetRow>().Any(CanRead));
        bool archive = indexMode && officialMode;
        ShowFace.Visibility=IsYoto && File.Exists(YotoFace) ? Visibility.Visible : Visibility.Collapsed;
        ExportFace.Visibility = archive && FaceProfiles.Resolve(Query.Text) != null ? Visibility.Visible : Visibility.Collapsed;
        var row = selected == 1 ? Table.SelectedItem as AssetRow : null;
        Look.IsEnabled = !busy && row != null && CanRead(row);
        LoadFile.IsEnabled = NativeView.IsEnabled = Lod.IsEnabled = Form.IsEnabled = !busy;
        FinishPanel.IsEnabled = !busy;
        Channels.IsEnabled=Split.IsEnabled=!busy && FinishMode.SelectedIndex>0;
        bool hasForms=Table.SelectedItems.Cast<AssetRow>().Any(x=>x.Name.StartsWith("ch_f_japan_yaodaoji_lv_ss1", StringComparison.OrdinalIgnoreCase)
            && Path.GetFileNameWithoutExtension(x.Name).ToLowerInvariant() is "ch_f_japan_yaodaoji_lv_ss1" or "ch_f_japan_yaodaoji_lv_ss1_ui");
        Form.Visibility=FormLabel.Visibility=hasForms ? Visibility.Visible : Visibility.Collapsed;
        ArchiveLookup.Visibility = indexMode && !officialMode ? Visibility.Visible : Visibility.Collapsed;
        ArchiveLookup.IsEnabled = !busy && row != null;
        Locate.IsEnabled = !busy && row != null && File.Exists(row.Id);
        ReadBundle.IsEnabled = !busy && row != null && CanRead(row);
        ReadBundle.Content = archive && row?.DirectoryStatus == "官方归档可取" ? "下载并读取" : "读取此包";
        if (archive)
        {
            var packages = Table.SelectedItems.Cast<AssetRow>().Select(r => r.Id).ToHashSet(StringComparer.OrdinalIgnoreCase);
            long bytes = packages.Sum(p => downloadSizes.GetValueOrDefault(p));
            DownloadEstimate.Text = selected == 0 ? "选中资源后可查看待下载的整包大小。"
                : $"已选 {packages.Count:N0} 个资源包，本次需下载 {FormatSize(bytes)}。";
            DownloadEstimate.ToolTip = $"{bytes:N0} 字节";
        }
        OpenLast.IsEnabled = Directory.Exists(settings.LastExport);
        MovieNav.IsEnabled = OutfitNav.IsEnabled = LibraryNav.IsEnabled = IndexNav.IsEnabled = Browse.IsEnabled = Read.IsEnabled = !busy;
        PickHero.IsEnabled = Kind.IsEnabled = Query.IsEnabled = SourcePath.IsEnabled = Table.IsEnabled = !busy;
        IndexOrigin.IsEnabled = IndexFilters.IsEnabled = SearchInIndex.IsEnabled = !busy;
        Cancel.Visibility = Progress.Visibility = busy ? Visibility.Visible : Visibility.Collapsed;
    }

    private static string FormatSize(long bytes) => bytes switch
    {
        >= 1073741824 => $"{bytes / 1073741824.0:N2} GiB",
        >= 1048576 => $"{bytes / 1048576.0:N1} MiB",
        >= 1024 => $"{bytes / 1024.0:N1} KiB",
        _ => $"{bytes:N0} B"
    };

    private IProgress<string> ReportProgress(CancellationToken token) => new Progress<string>(message => {
        if (running?.Token == token && !token.IsCancellationRequested) Status.Text = message;
    });

    private async Task DoAsync(string message, Func<CancellationToken,Task> operation)
    {
        if (running != null) return;
        using var cts = new CancellationTokenSource();
        running = cts;
        UpdateButtons();
        Status.Text = message;
        try { await operation(cts.Token); }
        catch (OperationCanceledException) { Status.Text = "操作已取消。"; }
        catch (Exception ex) { Status.Text = ex.Message; }
        finally
        {
            running = null;
            if (closingAfterCancel) Close();
            else UpdateButtons();
        }
    }

    private void CancelAction(object sender, RoutedEventArgs e) => running?.Cancel();

    private async void BrowseSource(object sender, RoutedEventArgs e)
    {
        if (indexMode)
        {
            var dialog = new OpenFileDialog { Title = "选择游戏资源索引", Filter = "AppRes.info|AppRes.info|所有文件|*.*", FileName="AppRes.info" };
            if (dialog.ShowDialog(this) != true) return;
            indexPath = SourcePath.Text = dialog.FileName;
            indexItems = []; confirmedQuery = ""; searchedIndex = ""; Refresh();
            if (Query.Text.Trim().Length > 0) await LoadSourceAsync();
        }
        else
        {
            var dialog = new OpenFolderDialog { Title = "选择包含 CAB 或 UnityFS 资源的目录" };
            if (Directory.Exists(SourcePath.Text)) dialog.InitialDirectory = SourcePath.Text;
            if (dialog.ShowDialog(this) != true) return;
            SourcePath.Text = dialog.FolderName;
            await LoadSourceAsync();
        }
    }

    private async void ReadSource(object sender, RoutedEventArgs e) => await LoadSourceAsync();

    private async void SearchLibraryQueryInIndex(object sender, RoutedEventArgs e)
    {
        string search = Query.Text.Trim();
        SetMode(true);
        Query.Text = search;
        if (officialMode || File.Exists(SourcePath.Text)) await LoadSourceAsync();
    }

    private async Task LoadSourceAsync()
    {
        var input = SourcePath.Text.Trim().Trim('"');
        if (indexMode)
        {
            var query = Query.Text.Trim();
            if (!officialMode && !File.Exists(input)) { Status.Text = "请选择有效的 AppRes.info 文件。"; return; }
            if (query.Length == 0) { Status.Text = "请输入角色名或资源名。"; Query.Focus(); return; }
            bool archive = officialMode;
            await DoAsync(archive ? "正在读取官方旧版索引…" : "正在查询索引并检查本机包目录…", async token => {
                var progress = ReportProgress(token);
                string path = archive ? await Task.Run(() => OfficialArchive.GetIndexAsync(progress, token), token) : Path.GetFullPath(input);
                var result = await Task.Run(() => ReadIndex(path, query, archive, token), token);
                indexItems = result.Rows;
                downloadSizes = result.DownloadSizes;
                confirmedQuery = query; searchedIndex = path; searchedOfficial = archive;
                if (archive) officialIndexPath = path;
                else
                {
                    indexPath = SourcePath.Text = path;
                    settings = settings with { Index = indexPath };
                    Remember();
                }
                updating=true;
                PartFilter.ItemsSource=new[]{"全部配套"}.Concat(indexItems.Select(r=>r.Part).Where(s=>s.Length>0).Distinct()).ToArray();
                PartFilter.SelectedIndex=0;
                updating=false;
                Hint.Text=result.Hint;
                Refresh();
                Status.Text = indexItems.Count==0 && result.Hint.StartsWith("雷火目录")?result.Hint:
                    $"找到 {indexItems.Count:N0} 条路径，涉及 {result.BundleCount:N0} 个包。{result.Summary}";
            });
        }
        else
        {
            if (!Directory.Exists(input) && !File.Exists(input)) { Status.Text = "请选择有效的 CAB 目录或资源文件。"; return; }
            string path = Path.GetFullPath(input);
            await DoAsync("正在读取资源对象，较大的 CAB 需要一些时间…", token => LoadCatalog(path,token));
        }
    }

    private static (List<AssetRow> Rows, int BundleCount, string Summary, Dictionary<string,long> DownloadSizes,string Hint) ReadIndex(string path, string query, bool archive, CancellationToken token)
    {
        var names=WardrobeIndex.Labels();
        var resolved=WardrobeIndex.Resolve(query,names);
        var code=WardrobeIndex.Id(resolved);
        if(code==null){
            var match=MovieIndex.Lookup(query,names,token);
            if(match.Code.Length>0)code=match.Code;
            else if(match.Hint.Length>0 && match.Hint.StartsWith("雷火目录"))return ([],0,"",new(),match.Hint);
        }
        string version="";
        var hits=GameIndex.Search(path,code==null ? resolved : "",token,
            code==null ? null : p=>WardrobeIndex.Part(p,code).Length>0,
            h=>version=$"{h[0]} 格式 {h[2]} · {h[1]}");
        if(code!=null)hits=hits.OrderBy(h=>WardrobeIndex.Part(h.LogicalPath,code) switch {
            "衣装主体"=>0,"装配预制"=>1,"参考发型"=>2,"洗练规则"=>3,"身体候选"=>4,"面部候选"=>5,
            "共用脸眼"=>6,"共用身体"=>7,"衣装关联"=>8,"发型候选"=>9,_=>10})
            .ThenBy(h=>WardrobeIndex.Rank(h.Name)).ThenBy(h=>h.Name).ToList();
        var states = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        var sizes = new Dictionary<string,long>(StringComparer.OrdinalIgnoreCase);
        var rows = new List<AssetRow>(hits.Count);
        foreach (var hit in hits)
        {
            token.ThrowIfCancellationRequested();
            if (!states.TryGetValue(hit.LocalPath, out string? state))
            {
                state = archive ? OfficialArchive.Probe(hit.LocalPath) : IndexExporter.Probe(hit.LocalPath);
                states.Add(hit.LocalPath, state);
                if (archive && state == "官方归档可取")
                    sizes.Add(hit.LocalPath, OfficialArchive.DownloadBytes([hit.LocalPath]));
            }
            rows.Add(new AssetRow(hit.Name, hit.Kind, hit.LogicalPath, hit.LocalPath, hit.Bundle) { DirectoryStatus = state,Part=code==null ? "" : WardrobeIndex.Part(hit.LogicalPath,code) });
        }
        string summary = version+"  "+string.Join("，", states.Values.GroupBy(s => s).OrderBy(g => g.Key).Select(g => $"{g.Key} {g.Count():N0} 包"));
        var hint=code==null ? version+"   ·   输入服装编号自动查配套"
            : GameIndex.Hero(code)+" · "+names.GetValueOrDefault(code,code)+"    "+version+
            (rows.Any(r=>r.Part=="衣装主体")?"   ·   候选部件需核对":"   ·   本版无主体，仅列相关资源");
        return (rows, states.Count, summary, sizes,hint);
    }

    private async Task LoadCatalog(string path, CancellationToken token)
    {
        var scan = await WorkerClient.ScanAsync(path, token);
        libraryPath = scannedLibrary = path;
        catalog = scan.Items.Select(x=>new AssetRow(x.Name,x.Kind,string.IsNullOrEmpty(x.LogicalPath)?x.Source:x.LogicalPath,x.Id,x.Source)).ToList();
        if (!scratchFolders.Contains(path))
        {
            settings = settings with { Library = path }; Remember();
            if (!presetFolders.Contains(path, StringComparer.OrdinalIgnoreCase)) presetFolders.Insert(0,path);
        }
        if (indexMode) SetMode(false);
        SourcePath.ItemsSource = presetFolders.ToArray(); SourcePath.Text = path;
        Refresh(); Status.Text = $"读取完成，共 {catalog.Count:N0} 个对象。" + scan.Warnings;
    }

    private void SelectAllRows(object sender, RoutedEventArgs e) => Table.SelectAll();
    private void PickCharacter(object sender, RoutedEventArgs e)
    {
        var menu = new ContextMenu { PlacementTarget = PickHero, Placement = System.Windows.Controls.Primitives.PlacementMode.Bottom, MaxHeight = 380 };
        foreach (string name in GameIndex.CharacterNames)
        {
            var item = new MenuItem { Header = name };
            item.Click += async (_, _) =>
            {
                Query.Text = name;
                if (indexMode || !SameSource() || scannedLibrary == "") await LoadSourceAsync();
            };
            menu.Items.Add(item);
        }
        menu.IsOpen = true;
    }
    private void OpenLastExport(object sender, RoutedEventArgs e)
    {
        if (Directory.Exists(settings.LastExport)) OpenInExplorer(settings.LastExport!,false);
    }
    private void LocateBundle(object sender, RoutedEventArgs e)
    {
        if (SameSource() && Table.SelectedItem is AssetRow r) OpenInExplorer(r.Id,true);
    }
    private void OpenInExplorer(string path,bool selectFile)
    {
        try
        {
            if (selectFile && !File.Exists(path)) { Status.Text = "该索引条目在本机缺少对应的资源包。"; return; }
            var info = new ProcessStartInfo("explorer.exe") { UseShellExecute=false };
            if (selectFile) info.Arguments = "/select,\"" + path + "\"";
            else info.ArgumentList.Add(path);
            Process.Start(info);
        }
        catch (Exception ex) { Status.Text = ex.Message; }
    }

    private async Task FetchArchiveSelection(IEnumerable<AssetRow> rows, IProgress<string> progress, CancellationToken token)
    {
        if (!indexMode || !officialMode) return;
        var paths = rows.Where(r => r.DirectoryStatus != "归档缺包")
            .Select(r => r.Id).Distinct(StringComparer.OrdinalIgnoreCase).ToArray();
        if (paths.Length == 0) return;
        try
        {
            await Task.Run(() => OfficialArchive.FetchAsync(paths, progress, token), token);
        }
        finally
        {
            var changes = await Task.Run(() => paths.ToDictionary(p => p, p =>
            {
                string state = OfficialArchive.Probe(p);
                return (State: state, Bytes: state == "官方归档可取" ? OfficialArchive.DownloadBytes([p]) : 0);
            }, StringComparer.OrdinalIgnoreCase));
            bool filterChanged = false;
            foreach (var r in indexItems)
            {
                if (!changes.TryGetValue(r.Id, out var change)) continue;
                filterChanged |= change.State != r.DirectoryStatus && change.State is not ("官方归档可取" or "目录可读");
                r.DirectoryStatus = change.State;
            }
            foreach (var (path, change) in changes) downloadSizes[path] = change.Bytes;
            if (filterChanged && ReadableOnly.IsChecked == true) Refresh();
            else UpdateButtons();
        }
    }

    private async void OpenBundle(object sender, RoutedEventArgs e)
    {
        if (!SameSource() || Table.SelectedItem is not AssetRow row) return;
        string heroSearch = Query.Text;
        await DoAsync("正在读取所选资源包…", async token => {
            await FetchArchiveSelection([row], ReportProgress(token), token);
            token.ThrowIfCancellationRequested();
            string folder = Directory.CreateTempSubdirectory("NarakaDesk-bundle-").FullName;
            scratchFolders.Add(folder);
            try
            {
                await Task.Run(()=>BundleReader.Unpack(row.Id,folder,token),token);
                await LoadCatalog(folder,token);
                var match = catalog.FirstOrDefault(x => string.Equals(x.Location, row.Location, StringComparison.OrdinalIgnoreCase));
                Query.Text = match == null ? heroSearch : match.Name;
                if (match != null) { Table.SelectedItem = match; Table.ScrollIntoView(match); }
                Status.Text = $"已打开 {row.Source}，共 {catalog.Count:N0} 个对象，当前筛选 {visible.Count:N0} 项。";
            }
            catch
            {
                if (Directory.Exists(folder)) Directory.Delete(folder,true);
                scratchFolders.Remove(folder);
                throw;
            }
        });
    }

    private async void ExportIndexCsv(object sender, RoutedEventArgs e)
    {
        if (!indexMode || !SameSource() || running != null) return;
        var rows = Table.SelectedItems.Cast<AssetRow>().ToArray();
        if (rows.Length == 0) return;
        var dialog = new SaveFileDialog { Title="保存已选索引条目", Filter="CSV 文件|*.csv", FileName="角色资源索引.csv" };
        if (dialog.ShowDialog(this) != true) return;
        string path = dialog.FileName;
        await DoAsync("正在保存索引…", async token => {
            await Task.Run(() => {
                string tmp = Path.Combine(Path.GetDirectoryName(path)!, "." + Guid.NewGuid().ToString("N") + ".tmp");
                try
                {
                    using (var writer = new StreamWriter(tmp, false, new UTF8Encoding(true)))
                    {
                        writer.WriteLine("名称,类型,Unity逻辑路径,索引包,本地路径,目录状态,配套");
                        foreach (var r in rows)
                        {
                            token.ThrowIfCancellationRequested();
                            writer.WriteLine(string.Join(",",new[] { r.Name,r.DisplayKind,r.Location,r.Source,r.Id,r.DirectoryStatus,r.Part }.Select(Csv)));
                        }
                    }
                    token.ThrowIfCancellationRequested(); File.Move(tmp,path,true);
                }
                finally { if (File.Exists(tmp)) File.Delete(tmp); }
            }, token);
            settings=settings with { LastExport=Path.GetDirectoryName(path) }; Remember();
            Status.Text = $"已保存 {rows.Length:N0} 条索引至 {path}";
        });
    }

    private async void ExportSelection(object sender, RoutedEventArgs e)
    {
        var rows = Table.SelectedItems.Cast<AssetRow>().ToArray();
        if (rows.Length == 0 || running != null) return;
        if (!SameSource())
        { Status.Text = "数据源路径已更改，请重新读取。"; return; }
        var folder = new OpenFolderDialog { Title="选择导出位置，程序将在其中创建独立子目录" };
        if (Directory.Exists(settings.LastExport)) folder.InitialDirectory=Path.GetDirectoryName(settings.LastExport!)!;
        if (folder.ShowDialog(this) != true) return;
        string lod = LodCode, form = FormCode;
        await DoAsync($"正在导出 {rows.Length:N0} 个资源…",async token => {
            if (indexMode)
            {
                var progress = ReportProgress(token);
                await FetchArchiveSelection(rows, progress, token);
                token.ThrowIfCancellationRequested();
                string destination = folder.FolderName;
                var context=companions==null || (Channels.IsChecked==true && FinishMode.SelectedIndex>0)
                    ? indexItems.ToArray() : null;
                var batch = await Task.Run(() => IndexExporter.ExportAsync(rows, destination, progress, token, lod, form,context), token);
                if (Directory.Exists(batch.OutputPath))
                {
                    settings = settings with { LastExport = batch.OutputPath }; Remember();
                }
                await FinishExport(batch.OutputPath, $"已导出 {batch.FilesSucceeded:N0} 个实际资源对象，匹配 {batch.PathsMatched:N0} 条路径，失败 {batch.PathsFailed:N0} 条。{batch.Detail}",token);
                return;
            }
            var result=await WorkerClient.ExportAsync(scannedLibrary, rows.Select(r=>r.Id).ToArray(),folder.FolderName,token,lod,form);
            settings=settings with { LastExport=result.Folder }; Remember();
            await FinishExport(result.Folder,$"导出成功 {result.Report.Exported:N0} 项，失败 {result.Report.Failed:N0} 项。{result.Folder}",token);
        });
    }

    private static string Csv(string input) => "\"" + input.Replace("\"","\u0022\u0022") + "\"";

    private async void ExportFacePreset(object sender, RoutedEventArgs e)
    {
        if (running != null || !officialMode || FaceProfiles.Resolve(Query.Text) is not { } profile) return;
        string? blender = FaceProfiles.FindBlender();
        if (blender == null)
        {
            var pick = new OpenFileDialog { Title = "选择用于生成脸部的 Blender 程序", Filter = "Blender|blender.exe" };
            if (pick.ShowDialog(this) != true) return;
            blender = pick.FileName;
        }
        var folder = new OpenFolderDialog { Title = "选择角色面部的导出位置" };
        if (folder.ShowDialog(this) != true) return;
        await DoAsync($"正在从共用脸和{profile.Hero}的捏脸参数生成模型…", async token => {
            string output = await FaceProfiles.ExportAsync(profile, blender, folder.FolderName, token);
            settings = settings with { LastExport = output }; Remember();
            Status.Text = $"已生成{profile.Hero}的面部 FBX、Blender 工程、贴图和配对 JSON。{output}";
        });
    }
}
