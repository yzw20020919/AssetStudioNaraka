using System.Buffers.Binary;
using System.Globalization;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace NarakaAssetDesk;

internal record MovieEntry(string Kind,string Hero,string Title,string Id,string Tags,string Duration,
    string Preview,string? ImagePath=null)
{
    public string Code {get;init;}="";
    public string Match {get;init;}="";
    public string Current {get;init;}="";
    public string Old {get;init;}="";
    public bool Added {get;init;}
    public string Partner {get;init;}="";
    public string PartnerNote {get;init;}="";
    public bool IsClip => Kind is "动作" or "面部表情";
    public string Info => Kind=="角色时装"?Preview:Duration;
    public string SearchText => string.Join(" ",Hero,Title,Id,Tags,Code,Match);
}

internal sealed record MovieCatalog(string Version,DateTime Updated,List<MovieEntry> Entries)
{
    public const string Standard=@"E:\Game\Netease\雷火映画\Assets\d90_resource_config.bytes";
    const string Placeholder="63ACF6C0A099BC43F7FA87008A3CE6445C9A57D1687EAAA490053273427C2DCB";
    static readonly UTF8Encoding Utf=new(false,true);
    static readonly string Thumbs=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"Lhyh","LhyhGame","Cache","b","ActorPreview");

    // LHYH_DATA v1 catalogue. Read only actor and clip descriptors, never payloads.
    readonly record struct Field(int Number,int Wire,ReadOnlyMemory<byte> Data)
    {
        public string Text() => Wire==2 && Data.Length<=4096 ? Utf.GetString(Data.Span).Trim() :
            throw new InvalidDataException("目录文字字段异常");
    }
    static int Varint(ReadOnlyMemory<byte> src,ref int at)
    {
        long x=0;
        for(int n=0;n<=28 && at<src.Length;n+=7) {
            int b=src.Span[at++];
            x|=(long)(b&127)<<n;
            if(b<128 && x<=int.MaxValue)return (int)x;
        }
        throw new InvalidDataException("目录字段长度无效");
    }
    static IEnumerable<Field> Fields(ReadOnlyMemory<byte> src,int number=0)
    {
        int at=0;
        while(at<src.Length) {
            var tag=Varint(src,ref at);
            int id=tag>>3, wire=tag&7;
            if(id==0)throw new InvalidDataException("目录字段编号无效");
            int len=wire switch {0=>0,1=>8,2=>Varint(src,ref at),5=>4,_=>throw new InvalidDataException("未知目录字段格式")};
            if(wire==0){Varint(src,ref at);continue;}
            if(len>src.Length-at)throw new InvalidDataException("目录内容不完整");
            if(number==0 || id==number)yield return new(id,wire,src.Slice(at,len));
            at+=len;
        }
    }
    static string Label(Field f)=>Fields(f.Data,1).First().Text();

    static (string State,string? File) Preview(string id)
    {
        var f=new FileInfo(Path.Combine(Thumbs,id+".png"));
        try {
            if(!f.Exists)return ("无缓存",null);
            if(f.Length is <24 or >16777216 || f.LinkTarget!=null)return ("图片异常",null);
            using var stream=f.OpenRead();
            Span<byte> header=stackalloc byte[24];
            stream.ReadExactly(header);
            if(BinaryPrimitives.ReadUInt64BigEndian(header)!=0x89504E470D0A1A0AUL ||
               BinaryPrimitives.ReadUInt32BigEndian(header[16..]) is 0 or >4096 ||
               BinaryPrimitives.ReadUInt32BigEndian(header[20..]) is 0 or >4096)return ("图片异常",null);
            if(f.Length==3673){
                stream.Position=0;
                if(Convert.ToHexString(SHA256.HashData(stream))==Placeholder)return ("占位图",null);
            }
            return ("有预览",f.FullName);
        }catch(Exception ex) when(ex is IOException or UnauthorizedAccessException){return ("无法读取",null);}
    }

    static Dictionary<string,List<string>> Categories(IEnumerable<Field> top)
    {
        var lookup=new Dictionary<string,List<string>>(StringComparer.OrdinalIgnoreCase);
        foreach(var section in top.Where(t=>t.Number==8))
        foreach(var root in Fields(section.Data,2))
        foreach(var group in Fields(root.Data,2)) {
            var key=Label(group);
            foreach(var items in Fields(group.Data,2))
            foreach(var name in Fields(items.Data,2)) {
                var id=name.Text();
                if(!lookup.TryGetValue(id,out var tags))lookup[id]=tags=[];
                if(!tags.Contains(key))tags.Add(key);
            }
        }
        return lookup;
    }
    public static MovieCatalog Read(string file,CancellationToken token,bool actorsOnly=false)
    {
        var src=new FileInfo(file);
        if(!src.Exists || src.Length is <60 or >67108864)throw new InvalidDataException("未找到可读的雷火映画资源配置，请选择 d90_resource_config.bytes。");
        var raw=File.ReadAllBytes(file);
        int start=Array.IndexOf(raw,(byte)'{');
        if(start<0 || start>100)throw new InvalidDataException("不支持的目录头");
        using var json=JsonDocument.Parse(raw.AsMemory(start));
        var meta=json.RootElement;
        if(meta.GetProperty("Header").GetString()!="LHYH_DATA" || meta.GetProperty("Version").GetString()!="1.0")
            throw new InvalidDataException("未支持的雷火映画目录版本。");
        var bytes=Convert.FromHexString(meta.GetProperty("Data").GetString()!);
        for(int i=0;i<bytes.Length;i++)bytes[i]=unchecked((byte)(bytes[i]+122));
        token.ThrowIfCancellationRequested();
        var top=Fields(bytes).ToList();
        var actors=top.FirstOrDefault(t=>t.Number==1 && Label(t)=="角色");
        if(actors.Data.IsEmpty)throw new InvalidDataException("缺少角色目录");
        List<MovieEntry> entries=[];
        var heroes=new HashSet<string>();
        foreach(var category in Fields(actors.Data,3)) {
            var hero=Label(category);
            heroes.Add(hero);
            foreach(var item in Fields(category.Data,3)) {
                token.ThrowIfCancellationRequested();
                var id=Label(Fields(item.Data,2).First());
                if(id.Length is <1 or >16 || !id.All(char.IsAsciiDigit))throw new InvalidDataException("造型 ID 异常");
                var (preview,image)=actorsOnly?("",null):Preview(id);
                entries.Add(new("角色时装",hero,Label(item),id,"","",preview,image));
            }
        }
        var version=Utf.GetString(raw,0,start).Trim().TrimStart('\uFEFF');
        if(actorsOnly)return new(version,src.LastWriteTime,entries);
        foreach(var group in top.Where(t=>t.Number==1)){
            var kind=Label(group);
            if(kind is not ("挂饰" or "武器" or "展台"))continue;
            foreach(var category in Fields(group.Data,3)){
                var section=Label(category);
                foreach(var item in Fields(category.Data,3)){
                    token.ThrowIfCancellationRequested();
                    var id=Label(Fields(item.Data,2).First());
                    entries.Add(new(kind,section,Label(item),id,"","",""));
                }
            }
        }
        var cats=Categories(top);
        foreach(var section in top.Where(t=>t.Number==5))
        foreach(var row in Fields(section.Data).Where(t=>t.Number==1 || t.Number==2)) {
            token.ThrowIfCancellationRequested();
            var parts=Fields(row.Data).ToList();
            string key=parts.First(x=>x.Number==1).Text(),title=parts.First(x=>x.Number==2).Text();
            var time=parts.FirstOrDefault(x=>x.Number==3);
            string length="";
            if(time.Wire==5){
                var sec=BinaryPrimitives.ReadSingleLittleEndian(time.Data.Span);
                if(float.IsFinite(sec) && sec>=0)length=sec.ToString("0.###",CultureInfo.InvariantCulture);
            }
            var labels=cats.GetValueOrDefault(key)??[];
            if(row.Number==2 && key.EndsWith("_facial",StringComparison.OrdinalIgnoreCase) &&
                cats.TryGetValue(key[..^7],out var paired))labels=labels.Union(paired).ToList();
            string hero=string.Join("、",labels.Where(heroes.Contains));
            if(hero.Length==0 && title.Contains('·')){
                var who=GameIndex.Terms(title.Split('·')[0])[0];
                if(heroes.Contains(who))hero=who;
            }
            entries.Add(new(row.Number==2?"面部表情":"动作",hero,title,key,string.Join(" / ",labels),length,""));
        }
        return new(version,src.LastWriteTime,entries);
    }
}

