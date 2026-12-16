using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using Microsoft.Win32;

namespace NarakaAssetDesk;

public partial class MainWindow
{
    private static readonly string YotoFace=@"E:\3D\Projekt\角色面部\妖刀姬_恋念私语\妖刀姬_恋念私语_面部.fbx";
    private bool IsYoto => indexMode && officialMode && (Query.Text.Trim() is "妖刀姬" or "yotohime" || Query.Text.Contains("yaodaoji",StringComparison.OrdinalIgnoreCase));
    private void OpenFace(object sender,RoutedEventArgs e) => ShowFile(YotoFace);
    private string LodCode => Lod.SelectedIndex switch { 1=>"0",2=>"1",3=>"2",4=>"3",5=>"all",_=>"highest" };
    private string FormCode => Form.SelectedIndex switch { 1=>"b",2=>"all",_=>"a" };
    private string? lastCab, lastBundle, currentPreview;
    private long lastStamp;
    private void PickFile(object? sender,RoutedEventArgs? e)
    {
        if (running!=null) return;
        var pick=new OpenFileDialog { Title="查看模型、贴图或 JSON", Filter="可预览文件|*.fbx;*.png;*.jpg;*.jpeg;*.bmp;*.tif;*.tiff;*.json|全部文件|*.*" };
        if (pick.ShowDialog(this)==true) ShowFile(pick.FileName);
    }
    private async void ShowFile(string path)
    {
        await DoAsync("加载预览…",async token=>{
            await Preview.OpenAsync(path,token);
            Status.Text="正在查看本地文件　"+path;
        });
    }
    private void DropFile(object sender,DragEventArgs e)
    {
        if (running==null && e.Data.GetData(DataFormats.FileDrop) is string[] {Length:>0} files)
        { e.Handled=true;ShowFile(files[0]); }
    }
    private void Shortcut(object sender,KeyEventArgs e)
    {
        if (e.Key==Key.O && Keyboard.Modifiers==ModifierKeys.Control) { e.Handled=true;PickFile(null,null); }
        else if (e.Key==Key.Enter && Table.IsKeyboardFocusWithin && Look.IsEnabled) { e.Handled=true;PreviewClick(null,null); }
    }
    private void TableDoubleClick(object sender,MouseButtonEventArgs e)
    {
        if (Look.IsEnabled && e.OriginalSource is DependencyObject obj && ItemsControl.ContainerFromElement(Table,obj) is DataGridRow)
            PreviewClick(null,null);
    }
    private void RemoveTemp(string? folder)
    {
        if (folder==null || !scratchFolders.Contains(folder)) return;
        CabSession.Release(folder);
        try { if(Directory.Exists(folder)) Directory.Delete(folder,true); scratchFolders.Remove(folder); }
        catch(IOException) {} catch(UnauthorizedAccessException) {}
    }
    private async Task<string> PreviewSource(AssetRow row,CancellationToken token,bool keep=false)
    {
        if(!indexMode) return scannedLibrary;
        await FetchArchiveSelection([row],ReportProgress(token),token);
        token.ThrowIfCancellationRequested();
        long stamp=File.GetLastWriteTimeUtc(row.Id).Ticks;
        if (row.Id!=lastBundle || stamp!=lastStamp || !Directory.Exists(lastCab))
        {
            RemoveTemp(lastCab);
            string root=Directory.CreateTempSubdirectory("NarakaStudio-cab-").FullName;
            scratchFolders.Add(root);
            try { await Task.Run(()=>BundleReader.Unpack(row.Id,root,token),token); }
            catch { RemoveTemp(root);throw; }
            lastCab=root;lastBundle=row.Id;lastStamp=stamp;
        }
        string folder=lastCab!;
        if (keep) lastCab=null;
        return folder;
    }
    private async void FindArchived(object sender,RoutedEventArgs e)
    {
        if (running!=null || officialMode || Table.SelectedItem is not AssetRow local) return;
        string exact=local.Location;
        IndexOrigin.SelectedIndex=1;
        WithinResults.Clear();
        ReadableOnly.IsChecked=false;
        Query.Text=local.Name;
        await LoadSourceAsync();
        if (!searchedOfficial || !SameSource() || confirmedQuery!=local.Name) return;
        var match=indexItems.FirstOrDefault(r=>string.Equals(r.Location,exact,StringComparison.OrdinalIgnoreCase));
        if (match==null)
        {
            Status.Text="11 月 17 日归档中没有相同路径。名称相似的资源仍会列出。";
            return;
        }
        Table.SelectedItem=match;
        Table.ScrollIntoView(match);
        Status.Text="已找到 11 月 17 日归档的同路径资源。内容可能与本机不同，双击可预览此归档版本。";
    }
    private async void NativeClick(object sender,RoutedEventArgs e)
    {
        await DoAsync("正在准备原生 C++ 视图…",async token=>{
            string? path=null;
            if (indexMode && Table.SelectedItems.Count==1 && Table.SelectedItem is AssetRow row && SameSource())
                path=await PreviewSource(row,token,true);
            else if (!indexMode && SameSource() && Directory.Exists(scannedLibrary))
                path=scannedLibrary;
            NativeStudio.Open(path);
            if (path!=null) Preview.ShowPath(path);
            Status.Text=path!=null?"已启动原生程序，右侧显示 CAB 路径。":"已启动原生程序。选择单个索引项可同时准备 CAB。";
        });
    }
    private async void PreviewClick(object? sender,RoutedEventArgs? e)
    {
        if (!SameSource() || Table.SelectedItem is not AssetRow row || Table.SelectedItems.Count!=1) return;
        await DoAsync("读取所选资源…",async token=>{
            var cab=await PreviewSource(row,token);
            var dest=Directory.CreateTempSubdirectory("NarakaStudio-view-").FullName;
            scratchFolders.Add(dest);
            try
            {
                string? path=null;
                if (row.Kind=="Texture")
                    path=await NativeStudio.TryTextureAsync(cab,row.Name,dest,token);
                bool native=path!=null;
                if(path==null)
                {
                    string[] ids=[row.Id];
                    if (indexMode)
                    {
                        var scan=await WorkerClient.ScanAsync(cab,token);
                        var matched=scan.Items.Where(x=>(x.LogicalPaths ?? [x.LogicalPath ?? ""]).Contains(row.Location,StringComparer.OrdinalIgnoreCase)).ToList();
                        if (matched.Count==0) throw new InvalidDataException("目录可读，但这个路径没有可预览的对象。可点击「读取此包」查看内部对象。");
                        var entries=matched.Where(x=>x.Kind==row.Kind).ToArray();
                        if (entries.Length==0) entries=matched.ToArray();
                        ids=entries.Select(x=>x.Id).Distinct().ToArray();
                        if (ids.Length>1) throw new InvalidDataException("这个路径对应多个对象。请点击「读取此包」选择具体对象。");
                    }
                    var result=await WorkerClient.ExportAsync(cab,ids,dest,token,LodCode,FormCode);
                    var files=Directory.GetFiles(result.Folder,"*",SearchOption.AllDirectories);
                    path=files.FirstOrDefault(x=>x.EndsWith(".fbx",StringComparison.OrdinalIgnoreCase))
                        ?? files.FirstOrDefault(x=>x.EndsWith(".png",StringComparison.OrdinalIgnoreCase))
                        ?? files.FirstOrDefault(x=>Path.GetFileName(x) is "material.json" or "animation.json" or "texture.json");
                    if (path==null) throw new InvalidDataException(result.Report.Messages?.FirstOrDefault() ?? "这个资源没有可用的预览。");
                }
                await Preview.OpenAsync(path,token);
                RemoveTemp(currentPreview);
                currentPreview=dest;
                var engine=native?"AssetStudio C++":path.EndsWith(".fbx",StringComparison.OrdinalIgnoreCase)?"NarakaMesh C++":"资源属性";
                Status.Text=$"{engine}　{row.Name}" + (row.Kind=="Model" && (LodCode=="all" || FormCode=="all")?"　已选全部层级或形态，可能重叠。":"");
            }
            catch { RemoveTemp(dest);throw; }
        });
    }
}
