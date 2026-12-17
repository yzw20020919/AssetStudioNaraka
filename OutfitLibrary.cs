using System.IO;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace NarakaAssetDesk;

// Only index declarative records in project folders. Never open a blend or run its scripts here.
internal static class OutfitLibrary
{
    private const string Projects=@"E:\3D\Projekt";
    internal static string CustomNames => Path.Combine(WardrobeIndex.Home,"outfit-names.json");
    internal static readonly Dictionary<string,string> References=new(StringComparer.OrdinalIgnoreCase)
    {
        ["ch_f_ming_fengzhao_lv_s1"]=@"其他角色提取\南宫锦\狩猎都市·千丝王蛛\南宫锦_千丝王蛛_材质还原.blend",
        ["ch_f_ming_jiyingying_lv_ss1"]=@"其他角色提取\季莹莹\SS1_材质还原\季莹莹_SS1_叠玉绮纱_材质还原.blend",
        ["ch_f_ming_weiqing_lv_ss1"]=@"ch_f_ming_weiqing_lv_ss1_卫青_SS1_v01\ch_f_ming_weiqing_lv_ss1_魏轻_北辰_G2F比例_v01.blend",
        ["ch_f_japan_onmyoji_lv_s0"]=@"其他角色提取\土御门胡桃\土御门胡桃_标准服装与默认脸.blend"
    };
    internal static string? Project(string id)
    {
        if(!References.TryGetValue(id,out var path))return null;
        var file=Path.Combine(Projects,path);
        return File.Exists(file) ? file : null;
    }

    private static Dictionary<string,string> ReadCustom()
    {
        if (!File.Exists(CustomNames))return new(StringComparer.OrdinalIgnoreCase);
        var data=JsonSerializer.Deserialize<Dictionary<string,string>>(File.ReadAllText(CustomNames))
            ?? throw new InvalidDataException("outfit-names.json 不是名称表。");
        return new(data,StringComparer.OrdinalIgnoreCase);
    }

    public static void SaveName(string id,string title)
    {
        var items=ReadCustom();
        if(title.Length==0)items.Remove(id);
        else items[id]=title;
        Directory.CreateDirectory(WardrobeIndex.Home);
        string tmp=CustomNames+"."+Guid.NewGuid().ToString("N")+".tmp";
        try {
            File.WriteAllText(tmp,JsonSerializer.Serialize(items,new JsonSerializerOptions{
                WriteIndented=true,Encoder=System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping}));
            if(File.Exists(CustomNames))File.Replace(tmp,CustomNames,CustomNames+".bak");
            else File.Move(tmp,CustomNames);
        } finally {if(File.Exists(tmp))File.Delete(tmp);}
    }

    private static string? Field(JsonElement obj,string key) => obj.ValueKind==JsonValueKind.Object &&
        obj.TryGetProperty(key,out var v) && v.ValueKind==JsonValueKind.String ? v.GetString() : null;

    private static void ReadProject(string path,Dictionary<string,HashSet<string>> found)
    {
        try
        {
            if(new FileInfo(path) is not {Exists:true,Length:<8388608})return;
            using var doc=JsonDocument.Parse(File.ReadAllText(path));
            var root=doc.RootElement;
            var code=Field(root,"asset")??Field(root,"id");
            var title=Field(root,"title")??Field(root,"outfitName")??Field(root,"时装名称");
            if(Field(root,"Schema")=="NarakaAssetDesk.Appearance/1" && root.TryGetProperty("Source",out var source))
            {
                code=Field(source,"Name");
                var name=Field(root,"BlendFile");
                if(name==Path.GetFileName(Path.ChangeExtension(path,".blend")) && File.Exists(Path.ChangeExtension(path,".blend")))
                {
                    var m=Regex.Match(name,@"^[^_]+_(?:[A-Za-z]+\d+_)?([^_]+)_材质还原\.blend$");
                    if(m.Success && m.Groups[1].Value.Any(c=>c>127))title??=m.Groups[1].Value;
                }
            }
            if(code==null || WardrobeIndex.Id(code) is not string id || string.IsNullOrWhiteSpace(title) ||
                title.Length>64 || title.Any(char.IsControl))return;
            if(!found.TryGetValue(id,out var matches))found[id]=matches=[];
            matches.Add(title.Trim());
        } catch(Exception ex) when(ex is IOException or JsonException or UnauthorizedAccessException){ }
    }

    public static void Extend(Dictionary<string,string> labels)
    {
        try
        {
            var found=new Dictionary<string,HashSet<string>>();
            var options=new EnumerationOptions {IgnoreInaccessible=true,AttributesToSkip=FileAttributes.ReparsePoint};
            if(Directory.Exists(Projects))
                foreach(var dir in Directory.EnumerateDirectories(Projects,"ch_*",options))
                {
                    ReadProject(Path.Combine(dir,"wardrobe.json"),found);
                    ReadProject(Path.Combine(dir,"资源匹配清单.json"),found);
                }
            var root=Path.Combine(Projects,"其他角色提取");
            if(Directory.Exists(root))
                foreach(var hero in Directory.EnumerateDirectories(root,"*",options))
                    foreach(var dir in Directory.EnumerateDirectories(hero,"*",options))
                    {
                        ReadProject(Path.Combine(dir,"wardrobe.json"),found);
                        foreach(var path in Directory.EnumerateFiles(dir,"*材质还原.json",options))ReadProject(path,found);
                    }
            foreach(var (id,set) in found)
                if(set.Count==1 && (!labels.ContainsKey(id)||labels[id].Contains("候选")))labels[id]=set.Single();
        } catch(Exception ex) when(ex is IOException or UnauthorizedAccessException){ }
        try
        {
            foreach (var (key,title) in ReadCustom())
                if(WardrobeIndex.Id(key) is string id && !string.IsNullOrWhiteSpace(title))labels[id]=title.Trim();
        }
        catch(Exception ex) when(ex is IOException or JsonException or UnauthorizedAccessException or ArgumentException or InvalidDataException){ }
    }
}
