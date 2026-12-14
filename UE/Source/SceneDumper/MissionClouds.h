#pragma once

#include "Components/DirectionalLightComponent.h"
#include "Components/SkyLightComponent.h"
#include "Components/VolumetricCloudComponent.h"
#include "Engine/DirectionalLight.h"
#include "Engine/SkyLight.h"
#include "Engine/Texture2D.h"
#include "EngineUtils.h"
#include "ImageUtils.h"
#include "Json.h"
#include "Materials/MaterialInstanceConstant.h"

namespace SceneDump
{
// Reuse the commandlet's package writer. Each mission owns a persistent
// material instance so opening a different capture cannot change its sky.
static bool Save(UObject* Asset);
template<class T> T* NewAsset(const FString& Folder, const FString& Name);

static constexpr const TCHAR* CloudParent =
    TEXT("/Engine/EngineSky/VolumetricClouds/m_SimpleVolumetricCloud_Inst.m_SimpleVolumetricCloud_Inst");

static bool CloudPattern(UMaterialInstanceConstant* Material, const FJsonObject& Job, const FString& Folder, bool bVerify)
{
    FString File;
    if (!Job.TryGetStringField(TEXT("pattern"), File)) return true;
    FImage Image;
    if (!FImageUtils::LoadImage(*File, Image) || Image.SizeX!=512 || Image.SizeY!=512) return false;
    Image.ChangeFormat(ERawImageFormat::BGRA8, Image.GammaSpace);
    const FString Path = Folder / TEXT("Textures");
    const FString Name = TEXT("T_MissionClouds");
    const TCHAR* Key = TEXT("Layout_CloudGlobalPattern");
    if (!bVerify)
    {
        auto* Texture = NewAsset<UTexture2D>(Path, Name);
        Texture->Source.Init(Image.SizeX, Image.SizeY, 1, 1, TSF_BGRA8, Image.RawData.GetData());
        // Linear lookup coordinates, including the zero storm channel.
        Texture->SRGB = false;
        Texture->CompressionSettings = TC_VectorDisplacementmap;
        Texture->PostEditChange();
        if (!Save(Texture)) return false;
        Material->SetTextureParameterValueEditorOnly(Key, Texture);
        return true;
    }
    UTexture* Bound = nullptr;
    if (!Material->GetTextureParameterValue(Key, Bound, true)) return false;
    auto* Texture = Cast<UTexture2D>(Bound);
    TArray64<uint8> Bytes;
    return Texture && Texture->GetPackage()->GetName()==(Path / Name) && !Texture->SRGB &&
        Texture->CompressionSettings==TC_VectorDisplacementmap &&
        Texture->Source.GetSizeX()==Image.SizeX && Texture->Source.GetSizeY()==Image.SizeY &&
        Texture->Source.GetMipData(Bytes, 0) && Bytes==Image.RawData;
}

static bool CloudParameters(UMaterialInstanceConstant* Material, const FJsonObject& Job, bool bVerify)
{
    const auto& Color = Job.GetArrayField(TEXT("albedo"));
    const auto& Placement = Job.GetArrayField(TEXT("layout_offset"));
    if (Color.Num()!=3 || Placement.Num()!=2) return false;
    auto Scalar = [&](const TCHAR* Key, float Value)
    {
        if (!bVerify) Material->SetScalarParameterValueEditorOnly(Key, Value);
        float Actual;
        return Material->GetScalarParameterValue(Key, Actual) && FMath::IsNearlyEqual(Actual, Value, 1.e-7f);
    };
    auto Vector = [&](const TCHAR* Key, const FLinearColor& Value)
    {
        if (!bVerify) Material->SetVectorParameterValueEditorOnly(Key, Value);
        FLinearColor Actual;
        return Material->GetVectorParameterValue(Key, Actual) && Actual.Equals(Value, 1.e-6f);
    };
    // Layout_CloudType controls stratocumulus, altostratus, cirrostratus
    // and nimbostratus. Keep the wind stationary at the captured phase.
    const float Low = Job.GetBoolField(TEXT("low_layer")) ? 1.f : 0.f;
    // UE subtracts 0.5 from the weighted height profile before applying
    // volume noise. Gate profiles here and express fractional coverage in
    // the mask and density, otherwise thin layers vanish below the cutoff.
    const float High = Job.GetNumberField(TEXT("high_coverage")) > 0. ? 1.f : 0.f;
    return Scalar(TEXT("Cloud_GlobalCoverage"), Job.GetNumberField(TEXT("coverage_bias"))) &&
        Scalar(TEXT("Cloud_GlobalDensity"), Job.GetNumberField(TEXT("extinction_scale"))) &&
        (!Job.HasField(TEXT("pattern")) || Scalar(TEXT("Layout_CloudGlobalScale"), Job.GetNumberField(TEXT("layout_scale_km")))) &&
        Vector(TEXT("Cloud_AlbedoColor"), FLinearColor(Color[0]->AsNumber(), Color[1]->AsNumber(), Color[2]->AsNumber(), .5f)) &&
        Vector(TEXT("Layout_CloudType"), FLinearColor(Low, FMath::Max(Low, High), High, 2.f * Low)) &&
        Vector(TEXT("Layout_GlobalTexturePlacement"), FLinearColor(Placement[0]->AsNumber(), Placement[1]->AsNumber(), 0.f, 0.f)) &&
        Vector(TEXT("Layout_WindControls"), FLinearColor::Transparent);
}

static bool BuildClouds(UWorld* World, const TSharedPtr<FJsonObject>& Data)
{
    const TSharedPtr<FJsonObject>* Settings;
    if (!Data->TryGetObjectField(TEXT("clouds"), Settings)) return true;
    const FJsonObject& Job = **Settings;
    auto* Parent = LoadObject<UMaterialInterface>(nullptr, CloudParent);
    TActorIterator<ADirectionalLight> Sun(World);
    TActorIterator<ASkyLight> Sky(World);
    if (!Sun || !Sky || !Parent) return false;
    auto* Material = NewAsset<UMaterialInstanceConstant>(
        Data->GetStringField(TEXT("folder")) / TEXT("Materials"), TEXT("MI_MissionClouds"));
    Material->SetParentEditorOnly(Parent);
    if (!CloudParameters(Material, Job, false) || !CloudPattern(Material, Job, Data->GetStringField(TEXT("folder")), false))
        return false;
    Material->PostEditChange();
    if (!Save(Material)) return false;

    auto* Actor = World->SpawnActor<AVolumetricCloud>();
    Actor->SetActorLabel(TEXT("Mission clouds (preview)"));
    auto* Layer = Actor->FindComponentByClass<UVolumetricCloudComponent>();
    if (!Layer) return false;
    Layer->SetMaterial(Material);
    Layer->SetLayerBottomAltitude(Job.GetNumberField(TEXT("bottom_km")));
    Layer->SetLayerHeight(Job.GetNumberField(TEXT("depth_km")));
    Sky->GetLightComponent()->SetRealTimeCapture(true);
    auto* Light = CastChecked<UDirectionalLightComponent>(Sun->GetLightComponent());
    Light->CloudShadowStrength = Job.GetNumberField(TEXT("shadow_strength"));
    Light->bCastCloudShadows = Light->CloudShadowStrength > 0.f;
    Light->MarkRenderStateDirty();
    return true;
}

static bool VerifyClouds(UWorld* World, const TSharedPtr<FJsonObject>& Data)
{
    const TSharedPtr<FJsonObject>* Settings;
    if (!Data->TryGetObjectField(TEXT("clouds"), Settings)) return true;
    const FJsonObject& Job = **Settings;
    TActorIterator<AVolumetricCloud> Actor(World);
    TActorIterator<ADirectionalLight> Sun(World);
    TActorIterator<ASkyLight> Sky(World);
    if (!Actor || !Sun || !Sky || !Sky->GetLightComponent()->bRealTimeCapture) return false;
    const auto* Light = CastChecked<UDirectionalLightComponent>(Sun->GetLightComponent());
    const auto* Layer = Actor->FindComponentByClass<UVolumetricCloudComponent>();
    if (!Layer || !Layer->bVisibleInRealTimeSkyCaptures || !Layer->bRenderInMainPass ||
        !Light->bAtmosphereSunLight || Light->bCastCloudShadows != (Job.GetNumberField(TEXT("shadow_strength"))>0.))
        return false;
    auto* Material = Cast<UMaterialInstanceConstant>(Layer->Material.LoadSynchronous());
    const FString Expected = Data->GetStringField(TEXT("folder")) / TEXT("Materials/MI_MissionClouds");
    auto Match = [&](const TCHAR* Key, float Actual)
    {
        return FMath::IsNearlyEqual(float(Job.GetNumberField(Key)), Actual, 1.e-6f);
    };
    if (!Material || Material->GetPackage()->GetName()!=Expected ||
        !Material->Parent || Material->Parent->GetPathName()!=CloudParent ||
        !Match(TEXT("bottom_km"), Layer->LayerBottomAltitude) || !Match(TEXT("depth_km"), Layer->LayerHeight) ||
        !Match(TEXT("shadow_strength"), Light->CloudShadowStrength) || !CloudParameters(Material, Job, true) ||
        !CloudPattern(Material, Job, Data->GetStringField(TEXT("folder")), true))
        return false;
    if (Job.HasField(TEXT("pattern")))
        UE_LOG(LogTemp, Display, TEXT("Verified captured cloud layout binding and linear texture source pixels"));
    UE_LOG(LogTemp, Display, TEXT("Verified volumetric cloud material, altitude, coverage, tint, offset and shadows"));
    return true;
}
}
