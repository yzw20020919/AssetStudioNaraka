"""Export one active rig clip, optionally with its skinned meshes and morphs."""
import math
import os
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import bpy


_TRANSFORM = {'location', 'rotation_euler', 'rotation_quaternion', 'rotation_axis_angle',
              'scale', 'delta_location', 'delta_rotation_euler', 'delta_rotation_quaternion', 'delta_scale'}


def _clip(owner):
    """Only inspect the slot bound to this ID. Other slots can be much longer."""
    anim = owner.animation_data
    if not anim or not anim.action or not anim.action_slot:
        return None
    action = anim.action
    intervals = []
    for layer in action.layers:
        for strip in layer.strips:
            bag = strip.channelbag(anim.action_slot)
            if not bag:
                continue
            for curve in bag.fcurves:
                path = curve.data_path
                if curve.mute or (curve.group and curve.group.mute) or curve.is_empty:
                    continue
                if isinstance(owner, bpy.types.Key):
                    if not (path.startswith('key_blocks[') and path.endswith('].value')):
                        continue
                elif not (path in _TRANSFORM or
                          (path.startswith('pose.bones[') and path.rpartition('.')[2] in _TRANSFORM)):
                    continue
                try:
                    owner.path_resolve(path)
                except (ValueError, TypeError):
                    continue
                intervals.append(curve.range())
    if not intervals:
        return None
    if action.use_frame_range:
        start, end = action.frame_range
    else:
        start = min(x for x, _ in intervals)
        end = max(y for _, y in intervals)
    return action.name, math.floor(start), math.ceil(end)


def _skinned(context, rig):
    for obj in context.view_layer.objects:
        if obj.type != 'MESH':
            continue
        armatures = {m.object for m in obj.modifiers if m.type == 'ARMATURE' and m.object}
        if rig in armatures:
            if len(armatures) > 1:
                raise ValueError(f'网格 {obj.name} 同时绑定多个骨架，无法导出为单骨架动画。')
            yield obj


@contextmanager
def _isolate(context, targets, start, end):
    """The FBX strip switch alone does not suppress NLA blending during baking."""
    scene = context.scene
    frame, sub = scene.frame_current, scene.frame_subframe
    first, last = scene.frame_start, scene.frame_end
    active = context.view_layer.objects.active
    mode = active.mode if active else None
    changes = []
    try:
        rig = targets[0]
        # A disabled NLA stack can leave its last evaluated pose on the rig.
        # Conversely, a rig in rest view would silently drop its current motion.
        desired_pose = 'POSE' if _clip(rig) else 'REST'
        if rig.data.pose_position != desired_pose:
            changes.append((rig.data, 'pose_position', rig.data.pose_position))
            rig.data.pose_position = desired_pose
        for obj in targets:
            owners = [obj]
            if obj.type == 'MESH' and obj.data.shape_keys:
                owners.append(obj.data.shape_keys)
            for owner in owners:
                data = owner.animation_data
                if not data:
                    continue
                if data.use_tweak_mode:
                    raise ValueError('请先退出 NLA 动作微调模式。')
                if data.use_nla and data.nla_tracks:
                    changes.append((data, 'use_nla', True))
                    data.use_nla = False
                if owner == obj and obj.type == 'MESH' and data.action:
                    # Mesh Object transforms are a separate clip from Key morphs.
                    changes.append((data, 'action_slot', data.action_slot))
                    changes.append((data, 'action', data.action))
                    data.action = None
        scene.frame_start, scene.frame_end = start, end
        if (scene.frame_start, scene.frame_end) != (start, end):
            raise ValueError('动作超出 Blender 场景可导出的帧范围。')
        # Override the exporter selection without selecting/unhiding any objects.
        with context.temp_override(selected_objects=targets, selected_editable_objects=targets):
            yield
    finally:
        for owner, prop, value in reversed(changes):
            setattr(owner, prop, value)
        scene.frame_start, scene.frame_end = first, last
        scene.frame_set(frame, subframe=sub)
        if active and active.mode != mode:
            context.view_layer.objects.active = active
            bpy.ops.object.mode_set(mode=mode)


def _values(rig, keys):
    for matrix in (rig.matrix_world, *(b.matrix for b in rig.pose.bones)):
        for row in matrix:
            yield from row
    for key in keys:
        for block in key.key_blocks[1:]:
            if not block.mute:
                yield block.value


def _check_motion(scene, rig, keys, start, end):
    scene.frame_set(start)
    base = tuple(_values(rig, keys))
    for frame in range(start + 1, end + 1):
        scene.frame_set(frame)
        if any(abs(x - y) > 1e-7 for x, y in zip(base, _values(rig, keys))):
            return
    raise ValueError('当前动作在导出帧内没有可见的骨骼或形态键变化。')


def export_fbx(context, rig, filepath, include_mesh=False):
    """Bake one evaluated take. Never save the project or overwrite an FBX."""
    if not rig or rig.type != 'ARMATURE' or context.view_layer.objects.get(rig.name) != rig:
        raise ValueError('请选择当前视图层的一个骨架。')
    if context.mode not in {'OBJECT', 'POSE'}:
        raise ValueError('请先切换到物体模式或姿态模式。')
    path = Path(bpy.path.abspath(os.fspath(filepath)))
    if path.suffix.lower() != '.fbx':
        raise ValueError('输出文件名需以 .fbx 结尾。')
    if os.path.lexists(path):
        raise FileExistsError(f'已有同名文件，请更换文件名。{path}')
    meshes = list(_skinned(context, rig)) if include_mesh else []
    keys = list(dict.fromkeys(m.data.shape_keys for m in meshes if m.data.shape_keys))
    clips = [clip for owner in [rig, *keys] if (clip := _clip(owner))]
    if not clips:
        raise ValueError('当前动作为空或没有可导出的骨架变换、形态键曲线。')
    start, end = min(c[1] for c in clips), max(c[2] for c in clips)
    if start >= end:
        raise ValueError('当前动作只有一帧，没有可导出的变化。')
    if start < 0:
        raise ValueError('当前动作有负帧，请先将起始帧移至第 0 帧或之后。')
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent, prefix='.motion-') as tmp:
        staged = Path(tmp) / 'take.fbx'
        with _isolate(context, [rig, *meshes], start, end):
            _check_motion(context.scene, rig, keys, start, end)
            # The FBX exporter also reads the current pose for its default transforms.
            context.scene.frame_set(start)
            result = bpy.ops.export_scene.fbx(
                filepath=str(staged), check_existing=False, use_selection=True,
                use_visible=False, use_active_collection=False, collection='', batch_mode='OFF',
                object_types={'ARMATURE', 'MESH'} if meshes else {'ARMATURE'},
                use_mesh_modifiers=False, use_armature_deform_only=False, add_leaf_bones=False,
                bake_anim=True, bake_anim_use_all_bones=True, bake_anim_use_nla_strips=False,
                bake_anim_use_all_actions=False, bake_anim_force_startend_keying=True,
                bake_anim_step=1.0, bake_anim_simplify_factor=0.0,
                path_mode='STRIP', embed_textures=False)
            if 'FINISHED' not in result or not staged.is_file():
                raise RuntimeError('Blender 未能生成 FBX 文件。')
            with staged.open('rb') as stream:
                if not stream.read(23).startswith(b'Kaydara FBX Binary'):
                    raise RuntimeError('生成的文件缺少 FBX 二进制文件头。')
        # Both operations fail atomically if a concurrent export took the name.
        if os.name == 'nt':
            os.rename(staged, path)
        else:
            os.link(staged, path)
    return (f'已导出 {path.name}，骨架 {rig.name}，第 {start}–{end} 帧，'
            f'{len(meshes)} 个网格，动作 {"、".join(dict.fromkeys(c[0] for c in clips))}。')
