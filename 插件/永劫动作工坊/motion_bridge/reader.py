"""Read locally exported NarakaAssetDesk.Animation/2 samples, without Blender.

Times are relative seconds, XYZW quaternions are in their original component
order. No coordinate conversion, avatar retargeting or controller guesses.
"""
import json
import math
from pathlib import Path


SCHEMA = 'NarakaAssetDesk.Animation/2'
RAW = 'animation-unity-object.bin'
_LIMIT = 128 * 1024 * 1024
_MAX_VALUES = 4_000_000
_MAX_CHANNELS = 16_000
_TRANSFORMS = {
    'LocalTranslationXYZ': ('location', 3), 'LocalRotationQuaternionXYZW': ('rotation', 4),
    'LocalScaleXYZ': ('scale', 3), 'LocalEulerAnglesXYZ': ('euler', 3),
}
_DIRECT = (
    ('RotationCurves', 'rotation', 'm_LocalRotation', 'XYZW'),
    ('PositionCurves', 'location', 'm_LocalPosition', 'XYZ'),
    ('ScaleCurves', 'scale', 'm_LocalScale', 'XYZ'),
    ('EulerCurves', 'euler', 'localEulerAnglesRaw', 'XYZ'),
    ('FloatCurves', 'value', '', ''),
)


def _check(ok, msg):
    if not ok:
        raise ValueError(msg)


def _num(x):
    _check(type(x) in (float, int) and abs(x) <= 3.5e38 and math.isfinite(x), '动画包含非有限或异常数值')
    return float(x)


def _count(x, limit=_MAX_CHANNELS):
    _check(type(x) is int and 0 <= x <= limit, '动画的计数、通道号或绑定编号无效')
    return x


def _text(x):
    _check(isinstance(x, str) and len(x) <= 2048 and not any(ord(c) < 32 for c in x), '动画文本字段无效')
    return x


def _identifier(x):
    _check(type(x) is int or (isinstance(x, str) and x.isascii() and x.isdecimal()), '绑定属性或路径哈希无效')
    _check(0 <= int(x) <= 0xffffffff, '绑定属性或路径哈希超出范围')
    return str(int(x))


def _array(x):
    if x is None:
        return []
    _check(isinstance(x, list), '动画数组格式无效')
    return x


def _object(x):
    if x is None:
        return {}
    _check(isinstance(x, dict), '动画字段应为对象')
    return x


def _unique(items):
    out = {}
    for key, value in items:
        _check(key not in out, 'JSON 包含重复键')
        out[key] = value
    return out


def _read(path, warnings):
    chosen = Path(path).absolute()
    is_bin = chosen.name.lower() == RAW
    _check(is_bin or chosen.suffix.lower() == '.json', '请选择 animation.json 或 ' + RAW)
    manifest = chosen.with_name('animation.json') if is_bin else chosen
    binary = chosen.with_name(RAW)
    _check(not chosen.parent.is_symlink() and not manifest.is_symlink() and not binary.is_symlink(),
           '请使用普通文件，不支持重定向链接')
    _check(manifest.is_file(), '缺少 animation.json，无法单独读取 BIN')
    _check(0 < manifest.stat().st_size <= _LIMIT, '动画 JSON 为空或超过 128 MiB')
    with manifest.open('r', encoding='utf-8-sig') as stream:
        data = _object(json.load(stream, object_pairs_hook=_unique))
    _check(data.get('Schema') == SCHEMA, '只接受 NarakaAssetDesk.Animation/2 清单')
    _check(_text(data.get('RawObjectFile')).lower() == RAW, '原始对象文件名异常，只允许同目录的 ' + RAW)
    size = _count(data.get('ByteCount'), 2**31 - 1)
    _check(size > 0, '缺少 BIN 字节数')
    if not binary.is_file() or binary.stat().st_size != size:
        msg = 'BIN 文件缺失' if not binary.is_file() else 'BIN 字节数不符'
        _check(not is_bin, msg + '，无法确认与同目录 JSON 的配对')
        warnings.append(msg + '，仅按 JSON 中已保存的采样读取')
    return data


def _stream_keys(stream, n, warnings):
    curves = [[] for _ in range(n)]
    if stream.get('FrameDecodeError'):
        warnings.append('原清单报告流式解码失败，仅保留可用通道')
    last = -math.inf
    for frame in _array(stream.get('Frames')):
        time = frame.get('TimeSeconds')
        if time is None:
            _check(frame.get('TimeMarker') in ('-Infinity', '+Infinity', 'NaN'), '流式时间缺失')
            continue
        t = _num(time)
        # AssetStudio exposes the initial float.MinValue sentinel as finite.
        if abs(t) >= 1e30:
            continue
        _check(t >= last, '流式帧时间顺序异常')
        last = t
        for key in _array(frame['Keys']):
            ch = _count(key['Channel'], n - 1)
            coeff = _array(key.get('Coefficients'))
            _check(len(coeff) == 4, '流式关键帧需要四个多项式系数')
            values = tuple(_num(v) for v in coeff)
            value = _num(key['Value'])
            _check(math.isclose(value, values[3], rel_tol=1e-5, abs_tol=1e-6),
                   '流式关键值和常数项不一致')
            _check(not curves[ch] or curves[ch][-1][0] < t, '同一通道存在重复的流式时间')
            curves[ch].append((t, value, values))
    missing = sum(not c for c in curves)
    if missing:
        warnings.append(f'{missing} 个流式通道没有有效时间点，跳过涉及的绑定')
    return curves


def _poly(a, b, t):
    x = t - a[0]
    c0, c1, c2, c3 = a[2]
    return ((c0*x + c1)*x + c2)*x + c3


def _sample(keys, times, interpolate):
    i = 0
    last = len(keys)-1
    for t in times:
        while i < last and keys[i+1][0] <= t:
            i += 1
        if t <= keys[i][0] or i == last:
            yield keys[i][1]
        elif abs(keys[i+1][0]-t) < 1e-7:
            yield keys[i+1][1]
        else:
            yield _num(interpolate(keys[i], keys[i+1], t))


def _dense(dense, n, frames, begin, rate, times, warnings):
    values = _array(dense.get('Samples'))
    _check(len(values) == n*frames and (not n or frames), '密集采样数组长度不匹配')
    if not n:
        return []
    _check(rate > 0, '密集采样频率无效')
    if times[0] < begin - 1e-5 or times[-1] > begin + (frames-1)/rate + 1e-5:
        warnings.append('部分时刻超出密集采样范围，边界延用最近一帧')
    values = [_num(v) for v in values]
    out = [[] for _ in range(n)]
    for t in times:
        pos = max(0., min(frames-1., (t-begin)*rate))
        if abs(pos-round(pos)) <= 1e-4:
            pos = round(pos)
        i = int(pos)
        f = pos - i
        for j in range(n):
            idx = i*n + j
            v = values[idx]
            out[j].append(v + f*(values[idx+n]-v) if f else v)
    return out


def _bezier(a, b, c, d, u):
    v = 1.-u
    return v*v*v*a + 3*v*v*u*b + 3*v*u*u*c + u*u*u*d


def _hermite(a, b, t):
    dt = b[0] - a[0]
    x = (t-a[0])/dt
    if a[3] is None or b[2] is None:
        return a[1]
    if a[3] == 'linear' or b[2] == 'linear':
        return a[1] + (b[1]-a[1])*x
    right, left = a[5], b[4]
    u = x
    if right != 1/3 or left != 1/3:
        lo, hi = 0., 1.
        for _ in range(32):
            u = (lo+hi)/2
            if _bezier(0., right, 1-left, 1., u) < x:
                lo = u
            else:
                hi = u
    return _bezier(a[1], a[1]+a[3]*right*dt, b[1]-b[2]*left*dt, b[1], u)


def _named_key(key, axis):
    def part(field, default=None):
        if field not in key:
            return default
        v = key[field]
        return v[axis] if axis else v

    def tangent(field):
        if field not in key:
            return 'linear'
        v = part(field)
        if v in ('Infinity', '+Infinity', '-Infinity'):
            return None
        return _num(v)

    mode = _count(key.get('weightedMode', 0), 3)
    first = _num(part('inWeight', 1/3)) if mode & 1 else 1/3
    second = _num(part('outWeight', 1/3)) if mode & 2 else 1/3
    _check(0 <= first <= 1 and 0 <= second <= 1, '具名曲线控制柄权重异常')
    return (_num(key['time']), _num(part('value')), tangent('inSlope'), tangent('outSlope'), first, second)


def _parse(data, warnings):
    name = _text(data['Name'])
    _check(name.strip(), '缺少动画名称')
    m = _object(data.get('MecanimSamples'))
    _check(m.get('TimeUnit', 'seconds') == 'seconds', '时间单位应为秒')
    stream = _object(m.get('Streamed'))
    dense = _object(m.get('Dense'))
    constants = _object(m.get('Constant'))
    fixed = _array(constants.get('Values'))
    ns = _count(stream['ChannelCount']) if stream else 0
    nd = _count(dense['ChannelCount']) if dense else 0
    n = _count(ns + nd + len(fixed))
    for segment, expected in ((stream, 0), (dense, ns), (constants, ns+nd)):
        if segment:
            _check(_count(segment['FirstScalarChannel']) == expected, '采样分段偏移不一致')
    frames = _count(dense['FrameCount'], 1_000_000) if dense else 0
    rate = _num(dense['SampleRate']) if nd else 0.
    begin = _num(dense['BeginTimeSeconds']) if nd else 0.
    fps = _num(data['SampleRate']) if data.get('SampleRate') is not None else rate
    _check(0 < fps <= 10000 and (not nd or 0 < rate <= 10000), '动画采样率无效')
    _check(frames*nd <= _MAX_VALUES, '密集采样超出内存保护上限')
    stream_keys = _stream_keys(stream, ns, warnings)
    named = []
    width = n
    for typ, prop, attr, axes in _DIRECT:
        for curve in _array(data.get(typ)):
            keys = _array(curve['curve']['m_Curve'])
            if keys:
                named.append((curve, keys, prop, attr, axes))
                width += len(axes) or 1
    _check(0 < width <= _MAX_CHANNELS, '没有可读取的采样，或通道数超出上限')
    start = _num(data['StartTime']) if data.get('StartTime') is not None else 0.
    if data.get('StopTime') is None:
        ending = [start] + [k[-1][0] for k in stream_keys if k]
        ending.extend(_num(keys[-1]['time']) for _,keys,*_ in named)
        if nd and frames:
            ending.append(begin+(frames-1)/rate)
        stop = max(ending)
        warnings.append('缺少片段结束时间，采用最后的有效采样时刻')
    else:
        stop = _num(data['StopTime'])
    duration = stop-start
    _check(0 <= duration <= 86400 and abs(start) < 1e8, '动画时段异常')
    steps = duration*fps
    count = max(int(duration>0), round(steps) if abs(steps-round(steps)) <= 1e-4 else math.ceil(steps))
    _check(count <= 1_000_000 and (count+1)*width <= _MAX_VALUES, '采样点总数超出内存保护上限')
    relative = [i/fps for i in range(count)] + [duration]
    times = [t+start for t in relative]
    bindings = _array(m.get('GenericBindings'))
    mapping = _array(m.get('GenericBindingIndexByScalarChannel'))
    _check(len(bindings) <= _MAX_CHANNELS and len(mapping) == n, '通道绑定表长度不匹配')
    for i, b in enumerate(bindings):
        _check(_count(b['Index']) == i, '绑定编号与其顺序不符')
    scalar = [list(_sample(keys, times, _poly)) if keys else None for keys in stream_keys]
    scalar.extend(_dense(dense, nd, frames, begin, rate, times, warnings))
    scalar.extend([_num(value)] * len(times) for value in fixed)
    tracks = []
    def append(typ, attr, path, prop, index, per_axis):
        tracks.append(dict(type=typ, attr=attr, path=path, prop=prop,
                           index=index, values=list(zip(*per_axis))))

    used = set()
    i = unbound = references = 0
    while i < n:
        if mapping[i] is None:
            if scalar[i] is not None:
                append('Unbound', str(i), '', 'value', i, [scalar[i]])
            unbound += 1
            i += 1
            continue
        bi = _count(mapping[i], len(bindings)-1)
        b = bindings[bi]
        prop, dim = _TRANSFORMS.get(b['ChannelType'], ('value', 1))
        _check(bi not in used and i+dim <= n and all(type(j) is int and j == bi for j in mapping[i:i+dim]),
               '标量通道和绑定分量不一致')
        used.add(bi)
        if b.get('IsPPtrCurve') or b['ChannelType'] == 'ObjectReference':
            references += 1
        elif all(x is not None for x in scalar[i:i+dim]):
            append(_text(b['ComponentType']), _identifier(b['Attribute']), _identifier(b['PathHash']),
                   prop, i, scalar[i:i+dim])
        i += dim
    if unbound:
        warnings.append(f'{unbound} 个标量通道没有绑定，仅保留数值')
    if references:
        warnings.append(f'跳过 {references} 个对象引用通道')
    for index, (curve, keys, prop, attr, axes) in enumerate(named, 1):
        per_axis = []
        for axis in axes or ('',):
            data_keys = [_named_key(key, axis) for key in keys]
            _check(all(y[0] > x[0] for x,y in zip(data_keys, data_keys[1:])), '具名曲线时间重复或倒序')
            per_axis.append(list(_sample(data_keys, times, _hermite)))
        append('Transform' if axes else 'Float', _text(curve.get('attribute') or attr),
               _text(curve.get('path') or ''), prop, -index, per_axis)
    _check(tracks, '没有可读取的数值通道')
    return dict(name=name, duration=duration, fps=fps, times=relative, tracks=tracks, warnings=warnings)


def read_clip(path: str) -> dict:
    """Read the paired manifest. The BIN payload is checked by name/length only."""
    warnings = []
    try:
        return _parse(_read(path, warnings), warnings)
    except (KeyError, TypeError, AttributeError, IndexError, OverflowError, RecursionError) as exc:
        raise ValueError('动画 JSON 缺少必需字段或数据格式错误') from exc
