#pragma once

#include "Engine/Scene.h"
#include "Dom/JsonObject.h"

namespace SceneDump
{
// A soft transition between the foreground and bright sky, in linear UE
// working luminance before tone mapping. Trial and saved volume must agree.
constexpr float HighlightStart = .14f;
constexpr float HighlightEnd = .36f;

struct FReferenceBand
{
    float Start = HighlightStart;
    float End = HighlightEnd;

    bool Valid() const
    {
        return Start>0.f && End>Start && End<=1.f;
    }
    bool Read(const FJsonObject& Profile)
    {
        if (!Profile.HasField(TEXT("highlight_start")) && !Profile.HasField(TEXT("highlight_end"))) return true;
        return Profile.TryGetNumberField(TEXT("highlight_start"),Start)
            && Profile.TryGetNumberField(TEXT("highlight_end"),End) && Valid();
    }
};

inline void SetReferenceGrade(FPostProcessSettings& S, const FVector4& Gain, const FVector4& High, FReferenceBand Band)
{
    S.bOverride_ColorGain = S.bOverride_ColorGainHighlights = true;
    S.ColorGain = Gain;
    S.ColorGainHighlights = High;
    S.bOverride_ColorCorrectionHighlightsMin = S.bOverride_ColorCorrectionHighlightsMax = true;
    S.ColorCorrectionHighlightsMin = Band.Start;
    S.ColorCorrectionHighlightsMax = Band.End;
}
}
