using System.Globalization;
using System.IO;
using System.Text;
using System.Text.Json;

namespace NarakaAssetDesk;

/// <summary>Inspect a user-exported Animation/2 clip. Never follow paths supplied by the manifest.</summary>
internal static class ClipReport
{
    private const string Manifest = "animation.json", Payload = "animation-unity-object.bin";
    private const int MaxChannels = 16000;
    private static readonly CultureInfo Inv = CultureInfo.InvariantCulture;

    public static string Analyze(string file, string outputFolder)
    {
        var selection = new FileInfo(file);
        if (!selection.Exists || !(SameName(selection.Name, Manifest) || SameName(selection.Name, Payload)))
            throw new InvalidDataException($"请选择 {Manifest} 或 {Payload}。");
        var folder = selection.Directory!;
        var json = new FileInfo(Path.Combine(folder.FullName, Manifest));
        var bin = new FileInfo(Path.Combine(folder.FullName, Payload));
        if (!json.Exists)
            throw new InvalidDataException("缺少同目录 animation.json。单独的 BIN 不包含本工具所需的导出清单。");
        if (IsLink(folder) || IsLink(json) || (bin.Exists && IsLink(bin)))
            throw new InvalidDataException("请使用本地的普通文件和目录，不能使用重定向链接。");
        if (json.Length is 0 or > 134217728)
            throw new InvalidDataException("动画 JSON 为空或超过单次诊断的 128 MiB 上限。");
        var output = Directory.CreateDirectory(outputFolder);
        if (IsLink(output) || output.EnumerateFileSystemInfos().Any())
            throw new InvalidDataException("请使用独立的空目录保存动画报告。");
        var written = new List<string>();
        StreamWriter Create(string name)
        {
            string path = Path.Combine(output.FullName, name);
            var stream = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None);
            written.Add(path);
            return new StreamWriter(stream, new UTF8Encoding(true));
        }
        try
        {
            using var input = json.OpenRead();
            using var doc = JsonDocument.Parse(input);
            return Inspect(doc.RootElement, bin, Create);
        }
        catch (Exception ex)
        {
            // Only roll back files created successfully by this call.
            foreach (var path in written)
                try { File.Delete(path); } catch (Exception e) when (e is IOException or UnauthorizedAccessException) { }
            if (ex is JsonException or InvalidOperationException or KeyNotFoundException or FormatException or OverflowException)
                throw new InvalidDataException("动画清单结构或数值异常，请检查原始 animation.json。", ex);
            throw;
        }
    }

    private static bool SameName(string a, string b) => string.Equals(a, b, StringComparison.OrdinalIgnoreCase);
    private static bool IsLink(FileSystemInfo info) => info.Attributes.HasFlag(FileAttributes.ReparsePoint);
    private static void Require(bool ok, string error)
    {
        if (!ok) throw new InvalidDataException(error);
    }

    private static bool Empty(JsonElement value) => value.ValueKind is JsonValueKind.Undefined or JsonValueKind.Null;
    private static JsonElement Field(JsonElement obj, string key) =>
        !Empty(obj) && obj.TryGetProperty(key, out var found) ? found : default;
    private static IEnumerable<JsonElement> Items(JsonElement value) =>
        Empty(value) ? [] : value.EnumerateArray();
    private static int Length(JsonElement value) => Empty(value) ? 0 : value.GetArrayLength();
    private static string Text(JsonElement obj, string key)
    {
        var field = Field(obj, key);
        if (Empty(field)) return "";
        string text = field.ValueKind == JsonValueKind.Number ? field.GetRawText() : field.GetString() ?? "";
        Require(text.Length <= 2048 && !text.Any(char.IsControl), "清单文本字段过长或含控制字符。");
        return text;
    }
    private static double Number(JsonElement field)
    {
        double value = field.GetDouble();
        Require(double.IsFinite(value), "清单含非有限数值。");
        return value;
    }
    private static double? Optional(JsonElement obj, string key)
    {
        var field = Field(obj, key);
        return Empty(field) ? null : Number(field);
    }
    private static string Format(double? value) => value?.ToString("0.######", Inv) ?? "未知";
    private static string Cell(object? item)
    {
        if (item is not string s) return Convert.ToString(item, Inv) ?? "";
        var clean = s.TrimStart();
        if (clean.Length > 0 && "=+-@＝＋－＠".Contains(clean[0])) s = "'" + s;
        return "\"" + s.Replace("\"", "\"\"") + "\"";
    }
    private static void Row(StreamWriter writer, params object?[] cells) =>
        writer.WriteLine(string.Join(",", cells.Select(Cell)));

    private sealed class Samples
    {
        public int Count { get; private set; }
        public double Min { get; private set; } = double.PositiveInfinity;
        public double Max { get; private set; } = double.NegativeInfinity;
        public bool Varies => Count > 1 && Max > Min;
        public void Add(double value)
        {
            Count++;
            Min = Math.Min(Min, value);
            Max = Math.Max(Max, value);
        }
    }

    private static string Inspect(JsonElement root, FileInfo bin, Func<string,StreamWriter> create)
    {
        Require(Text(root,"Schema") == "NarakaAssetDesk.Animation/2",
            "仅支持 NarakaAssetDesk.Animation/2。模型、贴图和洗练 JSON 不属于动画清单。");
        Require(SameName(Text(root,"RawObjectFile"),Payload), "BIN 文件名异常。仅接受同目录的 animation-unity-object.bin。");
        string name = Text(root,"Name");
        long bytes = root.GetProperty("ByteCount").GetInt64();
        Require(bytes > 0 && !string.IsNullOrWhiteSpace(name), "缺少有效动画名称或原始对象字节数。");
        var warnings = new List<string>();
        string pair = !bin.Exists ? "缺失 BIN" : bin.Length != bytes ? "BIN 字节数不符" : "BIN 长度符合";
        if (!bin.Exists || bin.Length != bytes)
            warnings.Add(pair + "，以下统计仅依据 JSON。请核对是否来自同一次导出。");
        double? start = Optional(root, "StartTime"), stop = Optional(root, "StopTime");
        double? duration = stop - start;
        Require(!(duration < 0) && !(duration > 86400), "动画起止时间异常。");
        // Float32 endpoints can differ slightly from frameIndex / sampleRate.
        bool InClip(double t) => !(t < start - 1e-5) && !(t > stop + 1e-5);
        var m = root.GetProperty("MecanimSamples");
        var stream = Field(m,"Streamed");
        var dense = Field(m,"Dense");
        var constants = Field(m,"Constant");
        var constantValues = Field(constants,"Values");
        int ns = Empty(stream) ? 0 : stream.GetProperty("ChannelCount").GetInt32();
        int nd = Empty(dense) ? 0 : dense.GetProperty("ChannelCount").GetInt32();
        int nc = Length(constantValues);
        int channels = checked(ns + nd + nc);
        Require(ns >= 0 && nd >= 0 && channels <= MaxChannels, "标量通道数量异常或超过表格容量。");
        Require((Empty(stream) || stream.GetProperty("FirstScalarChannel").GetInt32() == 0) &&
                (Empty(dense) || dense.GetProperty("FirstScalarChannel").GetInt32() == ns) &&
                (Empty(constants) || constants.GetProperty("FirstScalarChannel").GetInt32() == ns + nd),
                "采样分段偏移不一致，无法可靠地匹配绑定。");
        var bindingRows = Field(m,"GenericBindings");
        var indexMap = Field(m,"GenericBindingIndexByScalarChannel");
        Require(Length(bindingRows) <= MaxChannels && Length(indexMap) == channels, "通道与绑定表长度不匹配。");
        var bindings = Items(bindingRows).ToArray();
        for (int i = 0; i < bindings.Length; ++i)
            Require(bindings[i].GetProperty("Index").GetInt32() == i, "绑定顺序异常。");
        var map = Items(indexMap).Select(x => Empty(x) ? (int?)null : x.GetInt32()).ToArray();
        Require(map.All(i => i is null || i >= 0 && i < bindings.Length), "绑定索引越界。");
        if (map.Any(i => i is null)) warnings.Add("存在未关联的标量通道，已保留空白绑定。");
        var stats = Enumerable.Range(0,channels).Select(_ => new Samples()).ToArray();
        int frameCount = Empty(dense) ? 0 : dense.GetProperty("FrameCount").GetInt32();
        double? fps = Optional(dense,"SampleRate"), begin = Optional(dense,"BeginTimeSeconds");
        var samples = Field(dense,"Samples");
        Require(frameCount is >= 0 and <= 1000000 && (long)nd * frameCount == Length(samples),
                "密集采样长度不符或帧数超过单表容量。");
        Require(nd == 0 || (fps > 0 && begin.HasValue), "密集采样缺少有效频率或开始时间。");
        int outside = 0;
        using (var csv = create("密集采样.csv"))
        {
            csv.Write("帧序号,秒,片段内");
            for (int j = 0; j < nd; j++) csv.Write($",通道{ns+j}");
            csv.WriteLine();
            if (nd > 0)
            {
                var it = samples.EnumerateArray();
                for (int frame = 0; frame < frameCount; frame++)
                {
                    double t = begin!.Value + frame / fps!.Value;
                    Require(double.IsFinite(t), "采样时间异常。");
                    bool inside = InClip(t);
                    if (!inside) outside++;
                    csv.Write(FormattableString.Invariant($"{frame},{t:R},{(inside ? "是" : "否")}"));
                    for (int j = 0; j < nd; j++)
                    {
                        it.MoveNext();
                        double v = Number(it.Current);
                        if (inside) stats[ns+j].Add(v);
                        csv.Write(',');
                        csv.Write(v.ToString("R", Inv));
                    }
                    csv.WriteLine();
                }
            }
        }
        int sentinels = 0, streamKeys = 0;
        if (!Empty(Field(stream,"FrameDecodeError"))) warnings.Add("流式关键帧在原导出时未完整解码。");
        using (var csv = create("流式关键帧.csv"))
        {
            Row(csv,"秒","片段内","通道","绑定","值","系数0","系数1","系数2","系数3");
            foreach (var frame in Items(Field(stream,"Frames")))
            {
                var time = Optional(frame,"TimeSeconds");
                if (time is null || Math.Abs(time.Value) >= 1e30) {sentinels++;continue;}
                bool inside = InClip(time.Value);
                foreach (var key in Items(frame.GetProperty("Keys")))
                {
                    int ch = key.GetProperty("Channel").GetInt32();
                    Require(ch >= 0 && ch < ns, "流式关键帧通道越界。");
                    double v = Number(key.GetProperty("Value"));
                    if (inside) stats[ch].Add(v);
                    var coefficients = key.GetProperty("Coefficients");
                    Require(Length(coefficients)==4 && ++streamKeys <= 1000000, "流式关键帧系数异常或超出单表容量。");
                    Row(csv,time,inside ? "是" : "否",ch,map[ch],v,Number(coefficients[0]),Number(coefficients[1]),
                        Number(coefficients[2]),Number(coefficients[3]));
                }
            }
        }
        int offset = ns+nd;
        foreach (var v in Items(constantValues)) stats[offset++].Add(Number(v));
        var groups = new Dictionary<string,int> {["Animator"]=0, ["MonoBehaviour"]=0, ["Transform"]=0, ["其他或未绑定"]=0};
        using (var csv = create("绑定与通道.csv"))
        {
            Row(csv,"标量通道","存储分段","绑定","分量序号","组件","属性类型","路径哈希","属性编号","脚本 PathId","有效点数","最小值","最大值","点值变化");
            var counts = new int[bindings.Length];
            for (int ch = 0; ch < channels; ++ch)
            {
                int? id = map[ch];
                var info = id is int index ? bindings[index] : default;
                var component = Text(info,"ComponentType");
                var s = stats[ch];
                if (s.Varies) groups[groups.ContainsKey(component) ? component : "其他或未绑定"]++;
                string sid = Text(info,"ScriptPathId");
                Row(csv,ch,ch<ns ? "流式" : ch<ns+nd ? "密集" : "常量",id,
                    id.HasValue ? counts[id.Value]++ : null,component,Text(info,"ChannelType"),
                    Text(info,"PathHash"),Text(info,"Attribute"),sid.Length>15 ? "'"+sid : sid,
                    s.Count,s.Count>0?s.Min:null,s.Count>0?s.Max:null,
                    s.Count==0?"未采到":s.Varies?"有":s.Count>1 || ch>=ns+nd?"无":"仅一点");
            }
        }
        var named = new List<string>();
        int direct = 0, directChanges = 0, floats = 0, floatChanges = 0;
        using (var csv = create("具名曲线.csv"))
        {
            Row(csv,"曲线组","路径","属性","类编号","分量","秒","片段内","值","入斜率","出斜率");
            int rows = 0;
            foreach (var type in new[]{"FloatCurves","RotationCurves","PositionCurves","ScaleCurves","EulerCurves"})
            foreach (var curve in Items(Field(root,type)))
            {
                bool scalar = type=="FloatCurves";
                var path = Text(curve,"path");
                var attr = Text(curve,"attribute");
                var cls = Text(curve,"classID");
                if (named.Count<16) named.Add(scalar ? attr : path);
                var keys = curve.GetProperty("curve").GetProperty("m_Curve");
                bool changed = false;
                foreach (string axis in scalar ? new[]{""} : type == "RotationCurves" ? new[]{"X","Y","Z","W"} : new[]{"X","Y","Z"})
                {
                    var track = new Samples();
                    foreach (var key in Items(keys))
                    {
                        double? Part(string field) => scalar ? Optional(key,field) : Optional(Field(key,field),axis);
                        double t = Number(key.GetProperty("time"));
                        double v = Part("value") ?? throw new InvalidDataException("曲线缺少关键值。");
                        Require(++rows <= 1000000 && (long)rows * (path.Length + attr.Length + cls.Length) < 64000000,
                            "具名曲线超出表格容量。");
                        bool inside = InClip(t);
                        if (inside) track.Add(v);
                        Row(csv,type,path,attr,cls,axis,t,inside?"是":"否",v,Part("inSlope"),Part("outSlope"));
                    }
                    changed |= track.Varies;
                }
                if (scalar) { floats++; if(changed)floatChanges++; }
                else { direct++; if(changed)directChanges++; }
            }
        }
        int varying = groups.Values.Sum();
        if (varying+floatChanges+directChanges==0)
            warnings.Add("片段内没有检测到取值不同的采样点。单点、未解码数据或仅插值过程中的变化无法据此判定。");
        using var txt = create("动画诊断.txt");
        txt.WriteLine(name);
        txt.WriteLine($"时段 {Format(start)} 至 {Format(stop)} 秒，时长 {Format(duration)} 秒。片段采样率 {Format(Optional(root,"SampleRate"))} Hz。");
        txt.WriteLine($"原始对象记录 {bytes} 字节，当前 {(bin.Exists ? bin.Length.ToString(Inv) : "缺失")}。{pair}。长度一致仅用于初步配对。");
        txt.WriteLine("本报告只读取 animation.json。BIN 是独立 Unity 对象备份，CSV 仅用于检查数据。");
        txt.WriteLine();
        txt.WriteLine($"标量通道 {channels} 个，片段内观察到 {varying} 个通道有不同的点值。");
        txt.WriteLine($"密集采样 {nd} 通道，{(nd>0?frameCount:0)} 帧，{outside} 帧超出片段时间。流式 {ns} 通道，{streamKeys} 个关键值，省略 {sentinels} 个边界标记帧。常量 {nc} 个。");
        txt.WriteLine($"具名数值曲线 {floats} 条，其中 {floatChanges} 条点值变化。具名变换曲线 {direct} 条，其中 {directChanges} 条点值变化。");
        if(named.Count>0) txt.WriteLine("具名示例  "+string.Join("、",named.Distinct()));
        txt.WriteLine("点值变化按片段内至少两个不同数值统计，未计算切线插值。起止时间未知时统计全部有限时间点。具名与标量数据可能重叠。");
        txt.WriteLine();
        txt.WriteLine($"变化的标量通道按组件分组　{string.Join("，",groups.Select(p=>$"{p.Key} {p.Value}"))}。");
        if(groups["Animator"]>0) txt.WriteLine("Animator 含人形或根运动参数，需配套 Avatar 和骨架映射。单独使用 MotionT、MotionQ 无法得到四肢动作。");
        if(groups["MonoBehaviour"]>0) txt.WriteLine("脚本属性需明确属性编号和控制器的对应关系。应用到表情时还要匹配目标形态键或面部骨骼。");
        if(groups["Transform"]>0) txt.WriteLine("变换通道需将路径哈希核对到相同层级的对象，确认坐标轴与静置姿势。局部部件的变换不代表全身动作。");
        txt.WriteLine("按标量通道号对照绑定与通道.csv、密集采样.csv 和流式关键帧.csv。具名曲线.csv 另列带路径或属性名的原始点。");
        foreach (string warning in warnings) txt.WriteLine("注意　"+warning);
        string note = warnings.Count > 0 ? "　"+warnings[0] : "";
        return $"{name} · {Format(duration)} 秒 · {varying}/{channels} 个标量通道点值变化 · {pair}。{note}";
    }
}
