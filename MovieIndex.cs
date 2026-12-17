using System.IO;
using System.Text;
using System.Text.Json;

namespace NarakaAssetDesk;

internal static class MovieIndex
{
    internal static readonly Dictionary<string,string> Known = new() {
        ["3402031"]="ch_f_ming_jiyingying_lv_ss1",
        ["3402333"]="ch_f_ming_weiqing_lv_ss1",
        ["3403315"]="ch_f_ming_fengzhao_lv_s1",
        ["3400159"]="ch_f_hanhaimomin_lv_ss2",
        ["3402733"]="ch_f_lanmeng_lv_s13",
        ["3403020"]="ch_m_lixunhuan_lv_s4",
        ["3401651"]="ch_f_ming_yinziping_lv_s22",
        ["3401157"]="ch_m_ming_wuchen_fox_lv_s21",
        ["3401322"]="ch_m_patient_lv_s0",
        ["3401323"]="ch_f_patient_lv_s0"
    };
    private sealed record Table(string Version,Dictionary<string,string> Status);
    // A movie ID indexes a costume card. Only use a model key for an unambiguous
    // same-hero, same-title reference, never the ordering of the list or icon suffix.
    internal static (string Code,string Hint) Lookup(string text,Dictionary<string,string> names,CancellationToken token)
    {
        if(!File.Exists(MovieCatalog.Standard) || GameIndex.Terms(text).Count>1 ||
           !(text.Any(c=>c>127) || text.Length==7 && text.All(char.IsAsciiDigit)))return ("","");
        try{
            var words=text.Replace("卫青","魏轻").Split((char[]?)null,StringSplitOptions.RemoveEmptyEntries);
            var all=MovieCatalog.Read(MovieCatalog.Standard,token,true).Entries;
            var hits=all.Where(x=>words.All(w=>x.SearchText.Contains(w,StringComparison.OrdinalIgnoreCase))).ToList();
            var exact=hits.Where(x=>x.Id==text || x.Title==text).ToList();
            if(exact.Count>0)hits=exact;
            if(hits.Count==0)return ("","");
            if(hits.Count>1)return ("",$"雷火目录中有 {hits.Count} 个造型，请打开「雷火目录」核对名称与演员 ID。");
            var x=hits[0];
            var codes=names.Where(k=>GameIndex.Hero(k.Key)==x.Hero &&
                k.Value.Replace("（候选）","")==x.Title).Select(k=>k.Key).ToArray();
            if(codes.Length==1)return (codes[0],"");
            return ("",$"雷火目录   {x.Hero} · {x.Title}   {x.Id}    尚未唯一关联模型，请打开「雷火目录」查同角色。");
        }
        catch(Exception ex) when(ex is not OperationCanceledException){return ("","雷火目录未读，"+ex.Message);}
    }
    private static Table Scan(string path,bool archive,CancellationToken token)
    {
        var states=new Dictionary<string,string>(StringComparer.OrdinalIgnoreCase);
        if(!File.Exists(path))return new("未找到本地索引",states);
        string version="";
        try{
            var entries=GameIndex.Search(path,"",token,p=>p.EndsWith(".anim",StringComparison.OrdinalIgnoreCase) ||
                (p.StartsWith("assets/res/character/",StringComparison.OrdinalIgnoreCase) && p.EndsWith(".fbx",StringComparison.OrdinalIgnoreCase)) ||
                (p.Contains("/actor_visual_part/",StringComparison.OrdinalIgnoreCase) && p.EndsWith(".prefab",StringComparison.OrdinalIgnoreCase)),
                h=>version=h[1]);
            var packages=new Dictionary<string,string>(StringComparer.OrdinalIgnoreCase);
            foreach(var e in entries.OrderBy(e=>e.Kind=="Prefab"?1:0)) {
                token.ThrowIfCancellationRequested();
                string? key=e.Kind=="Animation"?Path.GetFileNameWithoutExtension(e.Name):WardrobeIndex.Id(e.Name);
                if(key==null || (e.Kind=="Prefab" && states.ContainsKey(key)))continue;
                if(!packages.TryGetValue(e.LocalPath,out var state)){
                    state=archive?OfficialArchive.Probe(e.LocalPath):IndexExporter.Probe(e.LocalPath);
                    packages[e.LocalPath]=state;
                }
                if(!states.TryGetValue(key,out var before)||state=="目录可读"||before=="文件缺失")
                    states[key]=e.Kind=="Prefab"?"仅预制体":state;
            }
            return new(version,states);
        }catch(Exception ex) when(ex is InvalidDataException or IOException or UnauthorizedAccessException or OverflowException){
            return new("索引未读 · "+ex.Message,[]);
        }
    }
    internal static (List<MovieEntry> Rows,string Summary) Match(MovieCatalog movie,string current,string archive,CancellationToken token)
    {
        var now=Scan(current,false,token);
        var old=Scan(archive,true,token);
        var labels=WardrobeIndex.Labels();
        var titles=labels.GroupBy(x=>x.Value.Replace("（候选）","")).ToDictionary(x=>x.Key,x=>x.Select(k=>k.Key).ToArray());
        var clips=movie.Entries.Where(x=>x.IsClip).GroupBy(x=>x.Id,StringComparer.OrdinalIgnoreCase)
            .Where(g=>g.Count()==1).ToDictionary(g=>g.Key,g=>g.Single(),StringComparer.OrdinalIgnoreCase);
        var rows=new List<MovieEntry>();
        string Status(Table table,string key)=>key.Length==0?"—":table.Status.Count==0?"未检查":table.Status.GetValueOrDefault(key,"无同名项");
        foreach(var item in movie.Entries) {
            token.ThrowIfCancellationRequested();
            var code="";var match="未关联模型";
            bool costume=item.Kind=="角色时装";
            if(!costume && !item.IsClip){
                rows.Add(item with{Match="雷火目录键",Current="—",Old="—"});
                continue;
            }
            if(costume && titles.TryGetValue(item.Title,out var matches)){
                var same=matches.Where(k=>GameIndex.Hero(k)==item.Hero).ToArray();
                if(same.Length==1){
                    code=same[0];
                    match=labels[code].EndsWith("（候选）")?
                        (item.Id switch {
                            "3401651"=>"候选 · 图标批次有冲突",
                            "3401157" or "3401322" or "3401323"=>"词义候选 · 未核实模型",
                            _=>"同批候选 · 未核实模型"}):
                        Known.GetValueOrDefault(item.Id)==code?"本机同款参考":"本地名称表";
                }
            }
            string key=costume?code:item.Id;
            string a=Status(now,key),b=Status(old,key);
            if(!costume)match=now.Status.ContainsKey(key)||old.Status.ContainsKey(key)?"同名 .anim":"无对应路径";
            string pair="",note="";
            if(item.IsClip && clips.ContainsKey(item.Id)){
                var target=item.Kind=="动作"?item.Id+"_facial":
                    item.Id.EndsWith("_facial",StringComparison.OrdinalIgnoreCase)?item.Id[..^7]:"";
                if(clips.TryGetValue(target,out var other) && other.Kind!=item.Kind){
                    pair=other.Id;
                    note=item.Duration=="" || other.Duration==""?"时长待核对":
                        item.Duration==other.Duration?"目录时长一致":"时长不同，另一段 "+other.Duration+" 秒";
                }
            }
            rows.Add(item with{Code=code,Match=match,Current=a,Old=b,Partner=pair,PartnerNote=note,
                Added=now.Status.ContainsKey(key)&&old.Status.Count>0&&!old.Status.ContainsKey(key)});
        }
        return (rows,$"安装索引 {now.Version}    ·    归档索引 {old.Version}");
    }
    internal static void Export(string path,IEnumerable<MovieEntry> rows)
    {
        static string Cell(string value){
            if(value.TrimStart().FirstOrDefault() is '=' or '+' or '-' or '@')value="'"+value;
            return "\""+value.Replace("\"","\"\"")+"\"";
        }
        using var writer=new StreamWriter(path,false,new UTF8Encoding(true));
        writer.WriteLine("类别,角色或分组,名称,演员ID或目录键,分类,时长秒,本地预览,对应模型编号,关联依据,安装索引,归档索引,安装索引新增,配对动作键,时长比较");
        foreach(var x in rows)
            writer.WriteLine(string.Join(",",new[]{x.Kind,x.Hero,x.Title,x.Id,x.Tags,x.Duration,x.Preview,x.Code,x.Match,x.Current,x.Old,x.Added?"是":"",x.Partner,x.PartnerNote}.Select(Cell)));
    }
    internal static string Snapshot=>Path.Combine(WardrobeIndex.Home,"lhyh-actors-baseline.json");
    internal static HashSet<string> Compare(MovieCatalog movie,string file)
    {
        var ids=movie.Entries.Where(x=>x.Kind=="角色时装").Select(x=>x.Id).ToHashSet();
        if(!File.Exists(file))return [];
        var previous=JsonSerializer.Deserialize<string[]>(File.ReadAllText(file));
        if(previous==null || previous.Length==0)throw new InvalidDataException("旧目录快照为空。");
        ids.ExceptWith(previous);
        return ids;
    }
    internal static void SaveBaseline(MovieCatalog movie,string file)
    {
        var items=movie.Entries.Where(x=>x.Kind=="角色时装").Select(x=>x.Id).Distinct().ToArray();
        if(items.Length==0)throw new InvalidDataException("无可用的角色清单。");
        Directory.CreateDirectory(Path.GetDirectoryName(file)!);
        var temp=file+Guid.NewGuid().ToString("N")+".tmp";
        File.WriteAllText(temp,JsonSerializer.Serialize(items));
        if(File.Exists(file))File.Replace(temp,file,file+".bak");
        else File.Move(temp,file);
    }
}
