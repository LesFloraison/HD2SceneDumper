#pragma once

#include "Engine/Scene.h"

namespace SceneDump
{
// A soft transition between the foreground and bright sky, in linear UE
// working luminance before tone mapping. Trial and saved volume must agree.
constexpr float HighlightStart = .14f;
constexpr float HighlightEnd = .36f;

inline void SetReferenceGrade(FPostProcessSettings& S, const FVector4& Gain, const FVector4& High)
{
    S.bOverride_ColorGain = S.bOverride_ColorGainHighlights = true;
    S.ColorGain = Gain;
    S.ColorGainHighlights = High;
    S.bOverride_ColorCorrectionHighlightsMin = S.bOverride_ColorCorrectionHighlightsMax = true;
    S.ColorCorrectionHighlightsMin = HighlightStart;
    S.ColorCorrectionHighlightsMax = HighlightEnd;
}
}
