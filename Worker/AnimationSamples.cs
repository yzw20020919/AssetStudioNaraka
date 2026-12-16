using System;
using System.Collections.Generic;
using System.Linq;
using AssetStudio;

namespace NarakaWorker
{
    internal static class AnimationSamples
    {
        private static string ChannelType(GenericBinding binding)
        {
            if (binding.isPPtrCurve != 0) return "ObjectReference";
            if (binding.typeID == ClassIDType.Transform)
            {
                switch (binding.attribute)
                {
                    case 1: return "LocalTranslationXYZ";
                    case 2: return "LocalRotationQuaternionXYZW";
                    case 3: return "LocalScaleXYZ";
                    case 4: return "LocalEulerAnglesXYZ";
                    default: return "TransformProperty";
                }
            }
            if (binding.typeID == ClassIDType.Animator) return "AnimatorProperty";
            if (binding.typeID == ClassIDType.MonoBehaviour) return "ScriptProperty";
            return "ComponentProperty";
        }

        private static object Streamed(StreamedClip stream)
        {
            if (stream == null) return null;
            object frames = null;
            string error = null;
            try
            {
                frames = stream.ReadData().Select(frame => new {
                    TimeSeconds = float.IsNaN(frame.time) || float.IsInfinity(frame.time) ? (float?)null : frame.time,
                    TimeMarker = float.IsNegativeInfinity(frame.time) ? "-Infinity" : float.IsPositiveInfinity(frame.time) ? "+Infinity" :
                        float.IsNaN(frame.time) ? "NaN" : null,
                    Keys = frame.keyList.Select(k => new { Channel = k.index, Coefficients = k.coeff, Value = k.value }).ToArray()
                }).ToArray();
            }
            catch (Exception ex) { error = ex.GetBaseException().Message; }
            return new {
                FirstScalarChannel = 0, ChannelCount = stream.curveCount,
                SourceUInt32Words = stream.data, Frames = frames, FrameDecodeError = error
            };
        }

        public static object Read(AnimationClip animation)
        {
            var muscle = animation.m_MuscleClip;
            var clip = muscle == null ? null : muscle.m_Clip;
            var stream = clip == null ? null : clip.m_StreamedClip;
            var dense = clip == null ? null : clip.m_DenseClip;
            var constant = clip == null ? null : clip.m_ConstantClip;
            var bindings = animation.m_ClipBindingConstant;
            uint streamedCount = stream == null ? 0 : stream.curveCount;
            uint denseCount = dense == null ? 0 : dense.m_CurveCount;
            long constantBase = (long)streamedCount + denseCount;
            long total = constantBase + (constant == null || constant.data == null ? 0 : constant.data.Length);

            // Use this AssetStudio version's binding lookup for each stored scalar. Keep missing bindings null.
            var generic = bindings == null || bindings.genericBindings == null ? new GenericBinding[0] : bindings.genericBindings;
            var ordinals = new Dictionary<GenericBinding, int>();
            for (int i = 0; i < generic.Length; i++) ordinals[generic[i]] = i;
            var channelBindings = new List<int?>();
            for (int channel = 0; channel < total; channel++)
            {
                var match = generic.Length == 0 ? null : bindings.FindBinding(channel);
                int ordinal;
                channelBindings.Add(match != null && ordinals.TryGetValue(match, out ordinal) ? (int?)ordinal : null);
            }
            return new {
                TimeUnit = "seconds",
                ChannelConvention = "Zero-based scalar channels: streamed, dense, constant. GenericBindingIndexByScalarChannel identifies the source component and attribute. Animator properties need the matching Avatar for bone retargeting.",
                GenericBindings = generic.Select((b,i) => new {
                    Index = i, ComponentType = b.typeID.ToString(), ClassId = (int)b.typeID, ChannelType = ChannelType(b),
                    PathHash = b.path, PathHashHex = b.path.ToString("x8"),
                    Attribute = b.attribute, AttributeHex = b.attribute.ToString("x8"), CustomType = b.customType, IsPPtrCurve = b.isPPtrCurve,
                    ScriptFileId = b.script == null ? (int?)null : b.script.m_FileID,
                    ScriptPathId = b.script == null ? null : b.script.m_PathID.ToString()
                }).ToArray(),
                GenericBindingIndexByScalarChannel = channelBindings,
                PPtrCurveMapping = bindings == null || bindings.pptrCurveMapping == null ? null :
                    bindings.pptrCurveMapping.Select(p => new { FileId = p.m_FileID, PathId = p.m_PathID.ToString() }).ToArray(),
                Streamed = Streamed(stream),
                Dense = dense == null ? null : new {
                    FirstScalarChannel = streamedCount, ChannelCount = denseCount, FrameCount = dense.m_FrameCount,
                    SampleRate = dense.m_SampleRate, BeginTimeSeconds = dense.m_BeginTime,
                    LastSampleTimeSeconds = dense.m_FrameCount > 0 && dense.m_SampleRate > 0
                        ? (double?)(dense.m_BeginTime + ((double)dense.m_FrameCount - 1) / dense.m_SampleRate) : null,
                    Layout = "Samples[frameIndex * ChannelCount + localChannelIndex]", Samples = dense.m_SampleArray
                },
                Constant = constant == null ? null : new { FirstScalarChannel = constantBase, Values = constant.data },
                MuscleIndexArray = muscle == null ? null : muscle.m_IndexArray,
                MuscleValueDeltas = muscle == null ? null : muscle.m_ValueArrayDelta,
                MuscleReferencePose = muscle == null ? null : muscle.m_ValueArrayReferencePose
            };
        }
    }
}
