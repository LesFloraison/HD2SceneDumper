#include "ImportSceneCommandlet.h"
#include "AssetRegistry/AssetRegistryModule.h"
#include "AssetCompilingManager.h"
#include "Camera/CameraActor.h"
#include "Camera/CameraComponent.h"
#include "Engine/StaticMeshActor.h"
#include "Components/StaticMeshComponent.h"
#include "Components/InstancedStaticMeshComponent.h"
#include "Components/SkyAtmosphereComponent.h"
#include "Components/DirectionalLightComponent.h"
#include "Components/DecalComponent.h"
#include "Engine/DecalActor.h"
#include "Components/SkyLightComponent.h"
#include "Engine/DirectionalLight.h"
#include "Engine/ExponentialHeightFog.h"
#include "Components/ExponentialHeightFogComponent.h"
#include "Engine/SkyLight.h"
#include "Engine/PostProcessVolume.h"
#include "Engine/TargetPoint.h"
#include "Engine/StaticMesh.h"
#include "Engine/Texture2D.h"
#include "Engine/Texture2DArray.h"
#include "Engine/World.h"
#include "EngineUtils.h"
#include "Editor/UnrealEdTypes.h"
#include "FileHelpers.h"
#include "ImageUtils.h"
#include "Json.h"
#include "Landscape.h"
#include "LandscapeInfo.h"
#include "LandscapeLayerInfoObject.h"
#include "LandscapeEdit.h"
#include "MaterialEditingLibrary.h"
#include "Materials/Material.h"
#include "Materials/MaterialExpressionAdd.h"
#include "Materials/MaterialExpressionAppendVector.h"
#include "Materials/MaterialExpressionConstant.h"
#include "Materials/MaterialExpressionScalarParameter.h"
#include "Materials/MaterialExpressionVectorParameter.h"
#include "Materials/MaterialExpressionTransformPosition.h"
#include "Materials/MaterialExpressionComponentMask.h"
#include "Materials/MaterialExpressionConstant4Vector.h"
#include "Materials/MaterialExpressionCustom.h"
#include "Materials/MaterialExpressionTextureObject.h"
#include "Materials/MaterialExpressionWorldPosition.h"
#include "Materials/MaterialExpressionCameraPositionWS.h"
#include "Materials/MaterialExpressionSceneTexture.h"
#include "Materials/MaterialExpressionDeriveNormalZ.h"
#include "Materials/MaterialExpressionLandscapeVisibilityMask.h"
#include "Materials/MaterialExpressionConstant3Vector.h"
#include "Materials/MaterialExpressionConstant2Vector.h"
#include "Materials/MaterialExpressionMultiply.h"
#include "Materials/MaterialExpressionSubtract.h"
#include "Materials/MaterialExpressionPerInstanceFadeAmount.h"
#include "Materials/MaterialExpressionSingleLayerWaterMaterialOutput.h"
#include "Materials/MaterialExpressionTextureCoordinate.h"
#include "Materials/MaterialExpressionTextureSample.h"
#include "MeshDescription.h"
#include "StaticMeshAttributes.h"
#include "UObject/SavePackage.h"
#include "MissionClouds.h"
#include "MissionLights.h"
#include "ReferenceGrade.h"

DEFINE_LOG_CATEGORY_STATIC(LogSceneDumper, Log, All);

namespace SceneDump
{
using FJson = TSharedPtr<FJsonObject>;

static bool Save(UObject* Asset)
{
    UPackage* Package = Asset->GetPackage();
    FAssetRegistryModule::AssetCreated(Asset);
    Package->MarkPackageDirty();
    const FString Path = FPackageName::LongPackageNameToFilename(
        Package->GetName(), FPackageName::GetAssetPackageExtension());
    FSavePackageArgs Args;
    Args.TopLevelFlags = RF_Standalone | RF_Public;
    Args.SaveFlags = SAVE_NoError;
    return UPackage::SavePackage(Package, Asset, *Path, Args);
}

template<class T>
T* NewAsset(const FString& Folder, const FString& Name)
{
    return NewObject<T>(CreatePackage(*(Folder / Name)), *Name, RF_Public | RF_Standalone);
}

template<class T>
T* Node(UMaterial* M, int X, int Y)
{
    return CastChecked<T>(UMaterialEditingLibrary::CreateMaterialExpression(M, T::StaticClass(), X, Y));
}

static FLinearColor LinearRGB(const FJson& Data, const TCHAR* Field)
{
    const auto& RGB = Data->GetArrayField(Field);
    return FLinearColor(RGB[0]->AsNumber(),RGB[1]->AsNumber(),RGB[2]->AsNumber(),1.f);
}

#include "GroundMist.inl"

static bool SunDirection(const FJson& Data, FVector& Ray)
{
    const TArray<TSharedPtr<FJsonValue>>* Values;
    if (!Data->TryGetArrayField(TEXT("sun_direction"), Values) || Values->Num()!=3) return false;
    Ray = FVector((*Values)[0]->AsNumber(),(*Values)[1]->AsNumber(),(*Values)[2]->AsNumber());
    return Ray.IsNormalized();
}

// HD2 has already attenuated the captured surface RGB. UE expects incident
// light outside its atmosphere. Use UE's own planet, elevation and scattering
// model to undo its additional attenuation, limiting gain near the horizon.
static FLinearColor IncidentLight(const FJson& Data, USkyAtmosphereComponent* Atmosphere,
                                  UDirectionalLightComponent* Light, float& Intensity)
{
    auto Color = LinearRGB(Data,TEXT("sun_rgb"));
    const FJson* Profile;
    if (Data->TryGetObjectField(TEXT("sky_colors"),Profile) && (*Profile)->HasField(TEXT("model")))
    {
        const auto T = Atmosphere->GetAtmosphereTransmitanceOnGroundAtPlanetTop(Light);
        Color.R /= FMath::Max(.15f,T.R);
        Color.G /= FMath::Max(.15f,T.G);
        Color.B /= FMath::Max(.15f,T.B);
        const float Scale = FMath::Max3(Color.R,Color.G,Color.B);
        Intensity = Scale * (*Profile)->GetNumberField(TEXT("sun_intensity"));
        Color = Color / Scale;
        Color.A = 1.f;
    }
    return Color;
}

// Game density profiles and UE atmosphere use kilometres for the following
// API inputs. Place the component's ground below the mission origin.
static void BuildEnvironment(UWorld* World, const FJson& Data)
{
    const FJson* Sky;
    const bool bCapture = Data->TryGetObjectField(TEXT("atmosphere"),Sky);
    const double GroundZ = bCapture ? -100.*(*Sky)->GetNumberField(TEXT("origin_altitude_m")) : 0.;
    auto* A = World->SpawnActor<ASkyAtmosphere>(FVector(0.,0.,GroundZ), FRotator::ZeroRotator);
    A->SetActorLabel(bCapture ? TEXT("Mission atmosphere") : TEXT("Preview Atmosphere"));
    if (bCapture)
    {
        auto* C = A->GetComponent();
        C->TransformMode = ESkyAtmosphereTransformMode::PlanetTopAtComponentTransform;
        C->BottomRadius = (*Sky)->GetNumberField(TEXT("bottom_radius_km"));
        C->AtmosphereHeight = (*Sky)->GetNumberField(TEXT("atmosphere_height_km"));
        C->RayleighScatteringScale = 1.f;
        C->RayleighScattering = LinearRGB(*Sky,TEXT("rayleigh_per_km"));
        C->RayleighExponentialDistribution = (*Sky)->GetNumberField(TEXT("rayleigh_height_km"));
        const float Mie = (*Sky)->GetNumberField(TEXT("mie_per_km"));
        C->MieScatteringScale = 1.f;
        C->MieScattering = FLinearColor(Mie,Mie,Mie);
        C->MieExponentialDistribution = (*Sky)->GetNumberField(TEXT("mie_height_km"));
        C->MieAnisotropy = (*Sky)->GetNumberField(TEXT("mie_g"));
        C->MieAbsorptionScale = 0.f;
        C->OtherAbsorptionScale = 0.f;
        const FJson* Colors;
        if (Data->TryGetObjectField(TEXT("sky_colors"),Colors))
        {
            C->SkyLuminanceFactor = LinearRGB(*Colors,TEXT("sky"));
            C->AerialPespectiveViewDistanceScale = (*Colors)->GetNumberField(TEXT("aerial_scale"));
            auto* Vol = World->SpawnActor<APostProcessVolume>();
            Vol->SetActorLabel(TEXT("Mission exposure and color (preview)"));
            Vol->bUnbound = true;
            auto& S = Vol->Settings;
            S.bOverride_BloomIntensity = true;
            S.BloomIntensity = (*Colors)->GetNumberField(TEXT("bloom"));
            S.bOverride_ColorGain = true;
            const auto Gain = LinearRGB(*Colors,TEXT("gain"));
            S.ColorGain = FVector4(Gain.R,Gain.G,Gain.B,1.);
            S.bOverride_ColorSaturation = S.bOverride_ColorGamma = S.bOverride_ColorContrast = true;
            const auto Gamma = LinearRGB(*Colors,TEXT("gamma"));
            S.ColorGamma = FVector4(Gamma.R,Gamma.G,Gamma.B,1.);
            S.ColorSaturation = FVector4(1.,1.,1.,(*Colors)->GetNumberField(TEXT("saturation")));
            S.ColorContrast = FVector4(1.,1.,1.,(*Colors)->GetNumberField(TEXT("contrast")));
            if ((*Colors)->HasField(TEXT("model")))
            {
                S.bOverride_AutoExposureMethod = S.bOverride_AutoExposureBias = true;
                S.AutoExposureMethod = AEM_Manual;
                S.bOverride_AutoExposureApplyPhysicalCameraExposure = true;
                S.AutoExposureApplyPhysicalCameraExposure = false;
                S.AutoExposureBias = (*Colors)->GetNumberField(TEXT("exposure_bias"));
                S.bOverride_WhiteTemp = S.bOverride_WhiteTint = true;
                S.WhiteTemp = (*Colors)->GetNumberField(TEXT("temperature"));
                S.WhiteTint = (*Colors)->GetNumberField(TEXT("tint"));
                if ((*Colors)->HasField(TEXT("highlight_gain")))
                {
                    const auto High = LinearRGB(*Colors,TEXT("highlight_gain"));
                    FReferenceBand Band;
                    if (Band.Read(**Colors)) SetReferenceGrade(S,S.ColorGain,FVector4(High.R,High.G,High.B,1.),Band);
                }
                TActorIterator<ADirectionalLight> Sun(World);
                auto* Light = CastChecked<UDirectionalLightComponent>(Sun->GetLightComponent());
                float Incident = 0.f;
                Light->SetLightColor(IncidentLight(Data,C,Light,Incident),true);
                Light->SetIntensity(Incident);
            }
        }
        C->MarkRenderStateDirty();
    }
    const FJson* Fog;
    if (Data->TryGetObjectField(TEXT("fog"), Fog))
    {
        const double Z = (*Fog)->GetNumberField(TEXT("actor_z_cm"));
        auto* H = World->SpawnActor<AExponentialHeightFog>(FVector(0.,0.,Z),FRotator::ZeroRotator);
        H->SetActorLabel(Data->HasField(TEXT("sky_colors")) ? TEXT("Mission fog (preview)")
            : TEXT("Mission fog (unblended)"));
        auto* C = H->GetComponent();
        C->SetFogDensity((*Fog)->GetNumberField(TEXT("density")));
        C->SetFogHeightFalloff((*Fog)->GetNumberField(TEXT("height_falloff")));
        C->SetFogInscatteringColor(LinearRGB(*Fog,TEXT("color")));
        const FJson* Mist;
        if ((*Fog)->TryGetObjectField(TEXT("mist"),Mist))
        {
            C->SetSecondFogDensity((*Mist)->GetNumberField(TEXT("second_density")));
            C->SetSecondFogHeightFalloff((*Mist)->GetNumberField(TEXT("second_falloff")));
            C->SetSecondFogHeightOffset((*Mist)->GetNumberField(TEXT("second_offset_cm")));
            C->SetDirectionalInscatteringColor(LinearRGB(*Mist,TEXT("directional")));
            C->SetDirectionalInscatteringExponent((*Mist)->GetNumberField(TEXT("exponent")));
            C->SetVolumetricFog(true);
            C->SetVolumetricFogScatteringDistribution((*Mist)->GetNumberField(TEXT("scattering")));
            C->SetVolumetricFogExtinctionScale((*Mist)->GetNumberField(TEXT("extinction")));
            C->SetVolumetricFogAlbedo(LinearRGB(*Mist,TEXT("albedo")).ToFColor(true));
            C->SetVolumetricFogEmissive(LinearRGB(*Mist,TEXT("emissive")));
        }
    }
}

static bool VerifyEnvironment(UWorld* World, const FJson& Data)
{
    if (!VerifyClouds(World,Data) || !MissionLights(World,Data,true) || !GroundMist(World,Data,true)) return false;
    const FJson* Colors;
    if (Data->TryGetObjectField(TEXT("sky_colors"),Colors))
    {
        TActorIterator<ASkyAtmosphere> Atmos(World);
        TActorIterator<ASkyLight> Light(World);
        TActorIterator<ADirectionalLight> Sun(World);
        TActorIterator<APostProcessVolume> Volume(World);
        auto Match = [&](const TCHAR* Field,double Value)
        {
            return FMath::IsNearlyEqual((*Colors)->GetNumberField(Field),Value,1.e-5);
        };
        const auto Gain = LinearRGB(*Colors,TEXT("gain"));
        const auto Gamma = LinearRGB(*Colors,TEXT("gamma"));
        if (!Atmos || !Light || !Sun || !Volume || !Light->GetLightComponent()->bRealTimeCapture ||
            !Volume->bUnbound || !Volume->Settings.bOverride_BloomIntensity || !Volume->Settings.bOverride_ColorGain ||
            !Volume->Settings.ColorGain.Equals(FVector4(Gain.R,Gain.G,Gain.B,1.),1.e-5) ||
            !Volume->Settings.bOverride_ColorSaturation || !Volume->Settings.bOverride_ColorGamma ||
            !Volume->Settings.bOverride_ColorContrast ||
            !Volume->Settings.ColorGamma.Equals(FVector4(Gamma.R,Gamma.G,Gamma.B,1.),1.e-5) ||
            !Match(TEXT("saturation"),Volume->Settings.ColorSaturation.W) ||
            !Match(TEXT("contrast"),Volume->Settings.ColorContrast.W) ||
            !Match(TEXT("bloom"),Volume->Settings.BloomIntensity) ||
            !Match(TEXT("aerial_scale"),Atmos->GetComponent()->AerialPespectiveViewDistanceScale) ||
            !Match(TEXT("sky_intensity"),Light->GetLightComponent()->Intensity) ||
            (!(*Colors)->HasField(TEXT("model")) && !Match(TEXT("sun_intensity"),Sun->GetLightComponent()->Intensity)) ||
            !Atmos->GetComponent()->SkyLuminanceFactor.Equals(LinearRGB(*Colors,TEXT("sky")),1.e-5f) ||
            Light->GetLightComponent()->LightColor != LinearRGB(*Colors,TEXT("diffuse")).ToFColor(true))
            return false;
        if ((*Colors)->HasField(TEXT("model")))
        {
            const auto& S = Volume->Settings;
            if (!S.bOverride_AutoExposureMethod || S.AutoExposureMethod!=AEM_Manual ||
                !S.bOverride_AutoExposureApplyPhysicalCameraExposure || S.AutoExposureApplyPhysicalCameraExposure ||
                !S.bOverride_AutoExposureBias || !Match(TEXT("exposure_bias"),S.AutoExposureBias) ||
                !S.bOverride_WhiteTemp || !S.bOverride_WhiteTint ||
                !FMath::IsNearlyEqual(S.WhiteTemp,float((*Colors)->GetNumberField(TEXT("temperature"))),.001f) ||
                !Match(TEXT("tint"),S.WhiteTint)) return false;
            if ((*Colors)->HasField(TEXT("highlight_gain")))
            {
                const auto High = LinearRGB(*Colors,TEXT("highlight_gain"));
                FReferenceBand Band;
                if (!Band.Read(**Colors) || !S.bOverride_ColorGainHighlights ||
                    !S.ColorGainHighlights.Equals(FVector4(High.R,High.G,High.B,1.),1.e-5) ||
                    !S.bOverride_ColorCorrectionHighlightsMin || !S.bOverride_ColorCorrectionHighlightsMax ||
                    S.ColorCorrectionHighlightsMin!=Band.Start || S.ColorCorrectionHighlightsMax!=Band.End)
                    return false;
            }
        }
        UE_LOG(LogSceneDumper,Display,TEXT("Verified sky and ambient diffuse tints (preview mapping)"));
    }
    const FJson* Sky;
    if (Data->TryGetObjectField(TEXT("atmosphere"),Sky))
    {
        TActorIterator<ASkyAtmosphere> A(World);
        if (!A) return false;
        auto* C = A->GetComponent();
        auto Match = [&](const TCHAR* Field,double Value)
        {
            return FMath::IsNearlyEqual((*Sky)->GetNumberField(Field),Value,1.e-6);
        };
        const float Mie = (*Sky)->GetNumberField(TEXT("mie_per_km"));
        if (C->TransformMode!=ESkyAtmosphereTransformMode::PlanetTopAtComponentTransform ||
            !Match(TEXT("bottom_radius_km"),C->BottomRadius) ||
            !Match(TEXT("atmosphere_height_km"),C->AtmosphereHeight) ||
            !Match(TEXT("origin_altitude_m"),-A->GetActorLocation().Z/100.) ||
            C->RayleighScatteringScale!=1.f || C->MieScatteringScale!=1.f ||
            !C->RayleighScattering.Equals(LinearRGB(*Sky,TEXT("rayleigh_per_km")),1.e-7f) ||
            !Match(TEXT("rayleigh_height_km"),C->RayleighExponentialDistribution) ||
            !C->MieScattering.Equals(FLinearColor(Mie,Mie,Mie),1.e-7f) ||
            !Match(TEXT("mie_height_km"),C->MieExponentialDistribution) ||
            !Match(TEXT("mie_g"),C->MieAnisotropy) ||
            C->MieAbsorptionScale!=0.f || C->OtherAbsorptionScale!=0.f) return false;
        UE_LOG(LogSceneDumper,Display,TEXT("Verified atmosphere geometry and Rayleigh/Mie inputs"));
    }
    const FJson* Fog;
    if (Data->TryGetObjectField(TEXT("fog"),Fog))
    {
        TActorIterator<AExponentialHeightFog> H(World);
        if (!H) return false;
        auto* C = H->GetComponent();
        if (FMath::Abs(H->GetActorLocation().Z-(*Fog)->GetNumberField(TEXT("actor_z_cm")))>1.e-5 ||
            FMath::Abs(C->FogDensity-(*Fog)->GetNumberField(TEXT("density")))>1.e-6 ||
            FMath::Abs(C->FogHeightFalloff-(*Fog)->GetNumberField(TEXT("height_falloff")))>1.e-6 ||
            !C->FogInscatteringLuminance.Equals(LinearRGB(*Fog,TEXT("color")),1.e-6f)) return false;
        UE_LOG(LogSceneDumper,Display,TEXT("Verified reference fog density, falloff, origin and color"));
        const FJson* Mist;
        if ((*Fog)->TryGetObjectField(TEXT("mist"),Mist))
        {
            auto Match = [&](const TCHAR* Key, float Value)
            {
                return FMath::IsNearlyEqual(float((*Mist)->GetNumberField(Key)),Value,1.e-6f);
            };
            if (!C->bEnableVolumetricFog ||
                !Match(TEXT("second_density"),C->SecondFogData.FogDensity) ||
                !Match(TEXT("second_falloff"),C->SecondFogData.FogHeightFalloff) ||
                !Match(TEXT("second_offset_cm"),C->SecondFogData.FogHeightOffset) ||
                !Match(TEXT("exponent"),C->DirectionalInscatteringExponent) ||
                !Match(TEXT("scattering"),C->VolumetricFogScatteringDistribution) ||
                !Match(TEXT("extinction"),C->VolumetricFogExtinctionScale) ||
                !C->DirectionalInscatteringLuminance.Equals(LinearRGB(*Mist,TEXT("directional")),1.e-6f) ||
                C->VolumetricFogAlbedo!=LinearRGB(*Mist,TEXT("albedo")).ToFColor(true) ||
                !C->VolumetricFogEmissive.Equals(LinearRGB(*Mist,TEXT("emissive")),1.e-6f)) return false;
            UE_LOG(LogSceneDumper,Display,TEXT("Verified near-ground layer and volumetric fog scattering"));
        }
    }
    return true;
}

struct FExtraChannels
{
    TArray<uint8> Bytes;
    int32 SourceUVCount = 1;
    int32 ReservedUVs = 0;
    int32 Stride() const { return 8 + 2*(SourceUVCount-1); }
    int32 Channel(int32 Source) const { return Source + ReservedUVs; }
    bool Load(const FJson& Asset, int64 Count)
    {
        for (const auto& Slot : Asset->GetArrayField(TEXT("materials")))
            if (Slot->AsObject()->HasField(TEXT("rock"))) ReservedUVs = 3;
        FString Path;
        if (!Asset->TryGetStringField(TEXT("attributes"),Path)) return true;
        SourceUVCount = Asset->GetIntegerField(TEXT("uv_channels"));
        return SourceUVCount>=1 && SourceUVCount<=4 && FFileHelper::LoadFileToArray(Bytes,*Path)
            && Bytes.Num()==Count*Stride()*sizeof(float);
    }
    const float* Row(int32 I) const
    {
        return reinterpret_cast<const float*>(Bytes.GetData())+I*Stride();
    }
};

static FMatrix DecalPose(const FJson& Row)
{
    const auto& Values = Row->GetArrayField(TEXT("pose"));
    FMatrix Matrix = FMatrix::Identity;
    for (int32 I=0;I<16;++I) Matrix.M[I/4][I%4] = Values[I]->AsNumber();
    return Matrix;
}

// Each bit refers to the original source index. Store hidden instances
// separately, without changing their transforms, materials or mesh asset.
static bool MaskedRows(const FJson& Data, int32 Num, TBitArray<>& Mask, int32& Count)
{
    const TArray<TSharedPtr<FJsonValue>>* Indices;
    Mask.Init(false,Num);
    Count=0;
    if (!Data->TryGetArrayField(TEXT("masked_rows"),Indices)) return true;
    for (const auto& Value : *Indices)
    {
        int32 I;
        if (!Value->TryGetNumber(I) || I<0 || I>=Num || Mask[I]) return false;
        Mask[I]=true;
        ++Count;
    }
    return true;
}

#include "GroundArrays.inl"

struct FBuilder
{
    FString Folder;
    UWorld* World;
    TMap<FString,UTexture2D*> Textures;
    TMap<FString,UMaterial*> Materials;
    int32 Instances = 0;

    UTexture2D* Texture(const FString& File, EMaterialSamplerType Type, bool bWeight = false, float Cutoff = 0,
                       bool bPalette = false)
    {
        FString Key = FString::Printf(TEXT("T_%d_%s"), int(Type), *FPaths::GetBaseFilename(File));
        if (Cutoff>0) Key += FString::Printf(TEXT("_Mask_%08x"), GetTypeHash(Cutoff));
        if (bPalette) Key += TEXT("_Palette");
        UTexture2D*& Tex = Textures.FindOrAdd(Key);
        if (!Tex)
        {
            FImage Image;
            if (!FImageUtils::LoadImage(*File, Image)) return nullptr;
            Image.ChangeFormat(ERawImageFormat::BGRA8, Image.GammaSpace);
            Tex = NewAsset<UTexture2D>(Folder / TEXT("Textures"), Key);
            Tex->Source.Init(Image.SizeX, Image.SizeY, 1, 1, TSF_BGRA8, Image.RawData.GetData());
            Tex->SRGB = Type == SAMPLERTYPE_Color;
            if (Type == SAMPLERTYPE_Normal) Tex->CompressionSettings = TC_Normalmap;
            if (Type == SAMPLERTYPE_Masks) Tex->CompressionSettings = TC_Masks;
            if (bPalette)
            {
                Tex->CompressionSettings = TC_EditorIcon;
                Tex->MipGenSettings = TMGS_NoMipmaps;
                Tex->Filter = TF_Nearest;
            }
            if (Cutoff>0)
            {
                Tex->bDoScaleMipsForAlphaCoverage = true;
                Tex->AlphaCoverageThresholds = FVector4(0,0,0,Cutoff);
            }
            if (bWeight)
            {
                Tex->CompressionSettings = TC_VectorDisplacementmap;
                Tex->AddressX = TA_Clamp;
                Tex->AddressY = TA_Clamp;
                Tex->LODGroup = TEXTUREGROUP_Terrain_Weightmap;
            }
            Tex->PostEditChange();
            if (!Save(Tex)) return nullptr;
        }
        return Tex;
    }

    UMaterialExpressionTextureSample* Sample(UMaterial* M, const FString& File,
        EMaterialSamplerType Type, int X, int Y, bool bWeight = false, float Cutoff = 0)
    {
        auto* Tex = Texture(File,Type,bWeight,Cutoff);
        if (!Tex) return nullptr;
        auto* S = Node<UMaterialExpressionTextureSample>(M, X, Y);
        S->Texture = Tex;
        S->SamplerType = Type;
        S->SamplerSource = bWeight ? SSM_Clamp_WorldGroupSettings : SSM_Wrap_WorldGroupSettings;
        return S;
    }

#include "Weathering.inl"
#include "SpecialWeathering.inl"

    bool Projected(UMaterial* M, const FJson& Data, bool bColony, bool bPlatform)
    {
        auto* Expr = Node<UMaterialExpressionCustom>(M,-360,-440);
        Expr->Description = bColony ? TEXT("Colony trim and world detail") : TEXT("Rock layers and triplanar projection");
        Expr->OutputType = CMOT_Float3;
        Expr->Inputs.Reset();
        auto Add = [&](const TCHAR* Name, UMaterialExpression* Value, int Index=0)
        {
            auto& Input = Expr->Inputs.AddDefaulted_GetRef();
            Input.InputName = Name;
            Input.Input.Connect(Index,Value);
        };
        auto Output = [&](const TCHAR* Name, ECustomMaterialOutputType Type)
        {
            auto& Out = Expr->AdditionalOutputs.AddDefaulted_GetRef();
            Out.OutputName = Name;
            Out.OutputType = Type;
        };
        auto MapInput = [&](const TCHAR* Name,const FString& File, EMaterialSamplerType Type, int X, int Y,
                            bool bPalette=false)
        {
            auto* Map = Node<UMaterialExpressionTextureObject>(M,X,Y);
            Map->SamplerType = Type;
            Map->Texture = Texture(File,Type,false,0,bPalette);
            if (!Map->Texture) return false;
            Add(Name,Map);
            return true;
        };
        auto* Ed = M->GetEditorOnlyData();
#include "Illuminate.inl"
        const FJson* Cover = nullptr;
        const bool bCover = Data->TryGetObjectField(TEXT("cover"),Cover);
        auto CoverVector = [&](const TCHAR* Name, int Row, const FLinearColor& Color)
        {
            auto* V = Node<UMaterialExpressionConstant3Vector>(M,-1650,150+Row*180);
            V->Constant = Color;
            Add(Name,V);
        };
        if (bPlatform)
        {
            Expr->Description = TEXT("Platform triplanar surface and pattern");
            Output(TEXT("PlatformNormal"),CMOT_Float3);
            Output(TEXT("PlatformAO"),CMOT_Float1);
            Output(TEXT("PlatformRough"),CMOT_Float1);
            Expr->RebuildOutputs();
            Add(TEXT("PlatformPosition"),Node<UMaterialExpressionWorldPosition>(M,-920,-590));
            if (!MapInput(TEXT("PlatformPattern"),Data->GetStringField(TEXT("pattern")),SAMPLERTYPE_Masks,-920,-390)
                || !MapInput(TEXT("PlatformSurface"),Data->GetStringField(TEXT("surface")),SAMPLERTYPE_Masks,-920,-120))
                return false;
            if (bCover)
            {
                const FJson& W = *Cover;
                if (!MapInput(TEXT("CoverAlbedo"),W->GetStringField(TEXT("covering_albedo")),SAMPLERTYPE_Color,-1650,-470)
                    || !MapInput(TEXT("CoverNAR"),W->GetStringField(TEXT("covering_normal")),SAMPLERTYPE_Masks,-1650,-180))
                    return false;
                CoverVector(TEXT("CoverLocal"),0,FLinearColor(W->GetNumberField(TEXT("coverage")),
                    W->GetNumberField(TEXT("masking")),W->GetNumberField(TEXT("weathering_tile")) *
                    W->GetNumberField(TEXT("dynamic_tiling"))));
                CoverVector(TEXT("CoverGlobal"),1,FLinearColor(W->GetNumberField(TEXT("coverage_amount")),
                    W->GetNumberField(TEXT("coverage_power")),W->GetNumberField(TEXT("coverage_thickness"))));
            }
            Expr->Code =
#include "PlatformProjection.inl"
            ;
            Expr->Code.ReplaceInline(TEXT("HD2_PLATFORM_SIDE"),Data->GetBoolField(TEXT("side")) ? TEXT("1") : TEXT("0"));
            Expr->Code.ReplaceInline(TEXT("HD2_PLATFORM_COVER"),bCover ? TEXT("1") : TEXT("0"));
            Ed->BaseColor.Connect(0,Expr);
            Ed->Normal.Connect(1,Expr);
            Ed->AmbientOcclusion.Connect(2,Expr);
            Ed->Roughness.Connect(3,Expr);
            return true;
        }
        if (bColony)
        {
            Output(TEXT("ColonyNormal"),CMOT_Float3);
            Output(TEXT("ColonyAO"),CMOT_Float1);
            Output(TEXT("ColonyRough"),CMOT_Float1);
            Output(TEXT("ColonyMetal"),CMOT_Float1);
            Expr->RebuildOutputs();
            Add(TEXT("ColonyUV"),Node<UMaterialExpressionTextureCoordinate>(M,-920,-760));
            Add(TEXT("ColonyPosition"),Node<UMaterialExpressionWorldPosition>(M,-920,-590));
            if (!MapInput(TEXT("ColonyLUT"),Data->GetStringField(TEXT("lut")),SAMPLERTYPE_Color,-920,-400,true)
                || !MapInput(TEXT("ColonyNAC"),Data->GetStringField(TEXT("nac")),SAMPLERTYPE_Masks,-920,-130)
                || !MapInput(TEXT("ColonyDetail"),Data->GetStringField(TEXT("detail")),SAMPLERTYPE_Masks,-920,140)
                || !MapInput(TEXT("ColonySurface"),Data->GetStringField(TEXT("surface")),SAMPLERTYPE_Masks,-920,410))
                return false;
            Expr->Code =
#include "ColonyProjection.inl"
            ;
            const TArray<TSharedPtr<FJsonValue>>* Rows;
            const bool bVariant = Data->TryGetArrayField(TEXT("rows"),Rows);
            FString Tables;
            if (bVariant)
            {
                if (Rows->Num()!=8 ||
                    !MapInput(TEXT("ColonyFirst"),Data->GetStringField(TEXT("surface0")),SAMPLERTYPE_Masks,-920,680))
                    return false;
                auto Table = [&](const TCHAR* Name,int32 First,int32 Size)
                {
                    Tables += FString::Printf(TEXT("static const float%d %s[8]={"),Size,Name);
                    int32 Index = 0;
                    for (const auto& Entry : *Rows)
                    {
                        const auto& Values = Entry->AsArray();
                        if (Values.Num()!=14) return false;
                        Tables += FString::Printf(TEXT("%sfloat%d("),Index++ ? TEXT(",") : TEXT(""),Size);
                        for (int32 i=0;i<Size;++i)
                        {
                            double Value = 0;
                            if (!Values[First+i]->TryGetNumber(Value) || !FMath::IsFinite(Value)) return false;
                            Tables += FString::Printf(TEXT("%s%.9f"),i ? TEXT(",") : TEXT(""),Value);
                        }
                        Tables += TEXT(")");
                    }
                    Tables += TEXT("};\n");
                    return true;
                };
                if (!Table(TEXT("props"),0,4) || !Table(TEXT("response"),4,3)
                    || !Table(TEXT("wear"),7,3) || !Table(TEXT("buildUp"),10,4)) return false;
            }
            Expr->Code.ReplaceInline(TEXT("HD2_COLONY_VARIANT"),bVariant ? TEXT("1") : TEXT("0"));
            Expr->Code.ReplaceInline(TEXT("HD2_COLONY_TABLES"),*Tables);
            bool bCityTiles = false;
            Data->TryGetBoolField(TEXT("city_tiles"),bCityTiles);
            Expr->Code.ReplaceInline(TEXT("HD2_CITY_TILES"),bCityTiles ? TEXT("1") : TEXT("0"));
            FString Selection;
            const bool bMean = Data->TryGetStringField(TEXT("palette_selection"),Selection)
                && Selection==TEXT("column_mean");
            Expr->Code.ReplaceInline(TEXT("HD2_COLUMN_MEAN"),bMean ? TEXT("1") : TEXT("0"));
            Ed->BaseColor.Connect(0,Expr);
            Ed->Normal.Connect(1,Expr);
            Ed->AmbientOcclusion.Connect(2,Expr);
            Ed->Roughness.Connect(3,Expr);
            Ed->Metallic.Connect(4,Expr);
            return true;
        }
        const FJson* Vista = nullptr;
        const bool bVista = Data->TryGetObjectField(TEXT("vista"),Vista);
        Output(TEXT("RockNormal"),CMOT_Float3);
        Output(TEXT("RockAO"),CMOT_Float1);
        Output(TEXT("RockRough"),CMOT_Float1);
        const FJson* Dirt = nullptr;
        const bool bDirt = (bCover ? *Cover : Data)->TryGetObjectField(TEXT("dirt"),Dirt);
        const bool bSnow = bCover && (*Cover)->HasField(TEXT("pnrb"));
        FString ZoneFile;
        const bool bZone = bCover && (*Cover)->TryGetStringField(TEXT("zone"),ZoneFile);
        if (bSnow) Output(TEXT("RockSpec"),CMOT_Float1);
        Expr->RebuildOutputs();
        for (int i=0; i<4; ++i)
        {
            auto* Coord = Node<UMaterialExpressionTextureCoordinate>(M,-960,-1070+130*i);
            Coord->CoordinateIndex = i;
            Add(*FString::Printf(TEXT("RockUV%d"),i),Coord);
        }
        auto* Base = Sample(M,Data->GetStringField(TEXT("base")),SAMPLERTYPE_Masks,-960,-520);
        auto* Mask = Sample(M,Data->GetStringField(TEXT("mask")),SAMPLERTYPE_Masks,-960,-180);
        if (!Base || !Mask) return false;
        Add(TEXT("RockBase"),Base,5);
        Add(TEXT("RockMask"),Mask,0);
        for (int t=0; t<2; ++t)
        {
            const auto& Files = Data->GetArrayField(t ? TEXT("normal") : TEXT("albedo"));
            if (Files.Num()!=3) return false;
            for (int i=0;i<(bVista?1:3);++i)
            {
                if (!MapInput(*FString::Printf(TEXT("Rock%c%d"),t?'D':'A',i),Files[i]->AsString(),
                    t ? SAMPLERTYPE_Masks : SAMPLERTYPE_Color,-1220+t*290,180+i*280)) return false;
            }
        }
        auto Constant = [&](const TCHAR* Name,int Row,float X,float Y,float Z)
        {
            auto* V = Node<UMaterialExpressionConstant3Vector>(M,-820,1130+Row*180);
            V->Constant = FLinearColor(X,Y,Z);
            Add(Name,V);
        };
        const auto& Tile = Data->GetArrayField(TEXT("tiler"));
        if (Tile.Num()!=3) return false;
        Constant(TEXT("RockScale"),0,Tile[0]->AsNumber(),Tile[1]->AsNumber(),Tile[2]->AsNumber());
        Constant(TEXT("RockBlend"),1,Data->GetNumberField(TEXT("triplanar_mask_sharpen")),
            Data->GetNumberField(TEXT("triplanar_vertex_normal_lerp")),Data->GetNumberField(TEXT("albedo_intensity")));
        Constant(TEXT("RockStrength"),2,Data->GetNumberField(TEXT("base_normal_intensity")),
            Data->GetNumberField(TEXT("triplanar_normal_intensity")),Data->GetNumberField(TEXT("base_ao_intensity")));
        Constant(TEXT("RockDetailAO"),3,Data->GetNumberField(TEXT("tiler_ao_intensity")),0,0);
#include "RockWeathering.inl"
        if (bVista)
        {
            const auto& V = *Vista;
            Expr->Description = TEXT("Vista rock, ground and overlay");
            if (!MapInput(TEXT("VistaGround"),V->GetStringField(TEXT("ground_albedo")),SAMPLERTYPE_Color,-1220,460)
                || !MapInput(TEXT("VistaGroundNAR"),V->GetStringField(TEXT("ground_nar")),SAMPLERTYPE_Masks,-930,460)
                || !MapInput(TEXT("VistaDetail"),V->GetStringField(TEXT("vista_detail_albedo")),SAMPLERTYPE_Color,-1220,740)
                || !MapInput(TEXT("VistaDetailNAR"),V->GetStringField(TEXT("vista_detail_nar")),SAMPLERTYPE_Masks,-930,740))
                return false;
            Constant(TEXT("VistaGroundParams"),4,V->GetNumberField(TEXT("tiling_ground")),
                V->GetNumberField(TEXT("albedo_intensity_ground")),V->GetNumberField(TEXT("normal_intensity_ground")));
            Constant(TEXT("VistaDetailParams"),5,V->GetNumberField(TEXT("tiling_vista_detail")),
                V->GetNumberField(TEXT("albedo_intensity_vista_detail")),V->GetNumberField(TEXT("normal_intensity_vista_detail")));
            Constant(TEXT("VistaOverlay"),6,V->GetNumberField(TEXT("overlay_mask_amount")),0,0);
        }
        Expr->Code =
#include "RockProjection.inl"
        ;
        Expr->Code.ReplaceInline(TEXT("HD2_VISTA_PASS"),bVista ? TEXT("1") : TEXT("0"));
        Expr->Code.ReplaceInline(TEXT("HD2_ROCK_COVER"),bCover ? TEXT("1") : TEXT("0"));
        Expr->Code.ReplaceInline(TEXT("HD2_ROCK_SNOW"),bSnow ? TEXT("1") : TEXT("0"));
        Expr->Code.ReplaceInline(TEXT("HD2_COVER_GRADE"),*CoverGrade);
        Expr->Code.ReplaceInline(TEXT("HD2_ROCK_DIRT"),bDirt ? TEXT("1") : TEXT("0"));
        Expr->Code.ReplaceInline(TEXT("HD2_ROCK_ZONE"),bZone ? TEXT("1") : TEXT("0"));
        const TArray<TSharedPtr<FJsonValue>>* Grades;
        FString Grade;
        if (Data->TryGetArrayField(TEXT("color_grade"),Grades))
        {
            FString Terms[2];
            if (bVista || Grades->Num()!=2 || !GradeTerms(*Grades,TEXT("albedo"),Terms)) return false;
            Grade = FString::Printf(TEXT("albedo=lerp(%s,%s,RockBase.a);"),*Terms[0],*Terms[1]);
        }
        Expr->Code.ReplaceInline(TEXT("HD2_ROCK_GRADE"),*Grade);
        Ed->BaseColor.Connect(0,Expr);
        Ed->Normal.Connect(1,Expr);
        Ed->AmbientOcclusion.Connect(2,Expr);
        Ed->Roughness.Connect(3,Expr);
        return true;
    }

#include "SnowScatter.inl"

    UMaterial* Surface(const FJson& Data)
    {
        const FString Key = Data->GetStringField(TEXT("key"));
        if (auto** Found = Materials.Find(Key)) return *Found;
        auto* M = NewAsset<UMaterial>(Folder / TEXT("Materials"), Key);
        M->TwoSided = Data->GetBoolField(TEXT("two_sided"));
        M->bUsedWithInstancedStaticMeshes = true;
        const FJson* ProjectedData = nullptr;
        if (Data->TryGetObjectField(TEXT("snow_scatter"),ProjectedData))
        {
            if (!SnowScatter(M,*ProjectedData)) return nullptr;
            M->PostEditChange();
            if (!Save(M)) return nullptr;
            Materials.Add(Key,M);
            return M;
        }
        const bool bColony = Data->TryGetObjectField(TEXT("colony"),ProjectedData);
        const bool bPlatform = !bColony && Data->TryGetObjectField(TEXT("platform"),ProjectedData);
        if (bColony || bPlatform || Data->TryGetObjectField(TEXT("illuminate"),ProjectedData)
            || Data->TryGetObjectField(TEXT("rock"),ProjectedData))
        {
            if (!Projected(M,*ProjectedData,bColony,bPlatform)) return nullptr;
            if (!WeatherSurface(M,Data)) return nullptr;
            M->PostEditChange();
            if (!Save(M)) return nullptr;
            Materials.Add(Key,M);
            return M;
        }
        auto* Ed = M->GetEditorOnlyData();
        const auto& Tint = Data->GetArrayField(TEXT("color"));
        double SkyScale;
        if (Data->TryGetNumberField(TEXT("sky_scale"),SkyScale))
        {
            auto* P = Node<UMaterialExpressionWorldPosition>(M,-980,650);
            P->WorldPositionShaderOffset = WPT_ExcludeAllShaderOffsets;
            auto* Scale = Node<UMaterialExpressionMultiply>(M,-720,650);
            Scale->A.Connect(0,P);
            Scale->ConstB = SkyScale-1;
            auto* Offset = Node<UMaterialExpressionAdd>(M,-360,650);
            Offset->A.Connect(0,Scale);
            Offset->B.Connect(0,Node<UMaterialExpressionCameraPositionWS>(M,-720,810));
            Ed->WorldPositionOffset.Connect(0,Offset);
            if (Data->HasField(TEXT("emissive"))) M->SetShadingModel(MSM_Unlit);
        }
#include "PlanetRing.inl"
        auto* C = Node<UMaterialExpressionConstant3Vector>(M, -680, -390);
        C->Constant = FLinearColor(Tint[0]->AsNumber(), Tint[1]->AsNumber(), Tint[2]->AsNumber());
        Ed->BaseColor.Connect(0, C);
        Ed->Roughness.UseConstant = true;
        Ed->Roughness.Constant = Data->GetNumberField(TEXT("roughness"));
        Ed->Metallic.UseConstant = true;
        Ed->Metallic.Constant = Data->GetNumberField(TEXT("metallic"));
        const TArray<TSharedPtr<FJsonValue>>* Emissive;
        if (Data->TryGetArrayField(TEXT("emissive"),Emissive) && Emissive->Num()==3)
        {
            auto* Glow = Node<UMaterialExpressionConstant3Vector>(M,-330,480);
            Glow->Constant = FLinearColor((*Emissive)[0]->AsNumber(),(*Emissive)[1]->AsNumber(),
                                          (*Emissive)[2]->AsNumber());
            FString Emission;
            if (Data->TryGetStringField(TEXT("emissive_map"),Emission))
            {
                auto* S = Sample(M,Emission,SAMPLERTYPE_Masks,-690,630);
                if (!S) return nullptr;
                auto* Lit = Node<UMaterialExpressionMultiply>(M,-180,650);
                Lit->A.Connect(0,S);
                Lit->B.Connect(0,Glow);
                Ed->EmissiveColor.Connect(0,Lit);
            }
            else Ed->EmissiveColor.Connect(0,Glow);
        }
        FString File;
        if (Data->TryGetStringField(TEXT("albedo"), File))
        {
            const float Cutoff = Data->GetBoolField(TEXT("masked")) ? Data->GetNumberField(TEXT("cutoff")) : 0;
            auto* S = Sample(M, File, SAMPLERTYPE_Color, -680, -200, false, Cutoff);
            if (!S) return nullptr;
            auto* Mul = Node<UMaterialExpressionMultiply>(M, -300,-250);
            Mul->A.Connect(0,S);
            Mul->B.Connect(0,C);
            Ed->BaseColor.Connect(0,Mul);
            if (Data->GetBoolField(TEXT("masked")))
            {
                M->BlendMode = BLEND_Masked;
                M->OpacityMaskClipValue = Data->GetNumberField(TEXT("cutoff"));
                // UE supplies 1 for instances without a cull range. Only
                // masked foliage can fade without changing the blend mode.
                if (Data->GetStringField(TEXT("source"))==TEXT("speedtree_srasm"))
                {
                    auto* Fade = Node<UMaterialExpressionMultiply>(M,-300,-60);
                    Fade->A.Connect(4,S);
                    Fade->B.Connect(0,Node<UMaterialExpressionPerInstanceFadeAmount>(M,-680,40));
                    Ed->OpacityMask.Connect(0,Fade);
                }
                else Ed->OpacityMask.Connect(4,S);
            }
        }
        if (Data->TryGetStringField(TEXT("normal"), File))
        {
            auto* S = Sample(M, File, SAMPLERTYPE_Normal, -380, 170);
            if (!S) return nullptr;
            Ed->Normal.Connect(0,S);
        }
        if (Data->TryGetStringField(TEXT("orm"), File))
        {
            auto* S = Sample(M, File, SAMPLERTYPE_Masks, -680, 210);
            if (!S) return nullptr;
            Ed->Roughness.UseConstant = Ed->Metallic.UseConstant = false;
            Ed->Roughness.Connect(2,S);
            Ed->Metallic.Connect(3,S);
            if (Data->GetBoolField(TEXT("ao"))) Ed->AmbientOcclusion.Connect(1,S);
            const TArray<TSharedPtr<FJsonValue>>* Grades;
            if (Data->TryGetArrayField(TEXT("color_grade"),Grades))
            {
                FString Terms[2];
                if (Grades->Num()<1 || Grades->Num()>2 || !GradeTerms(*Grades,TEXT("Tinted"),Terms))
                    return nullptr;
                auto* Grade = Node<UMaterialExpressionCustom>(M,-150,-130);
                Grade->Description = TEXT("Mission asset color grading");
                Grade->OutputType = CMOT_Float3;
                Grade->Inputs.SetNum(Grades->Num());
                Grade->Inputs[0].InputName = TEXT("Tinted");
                Grade->Inputs[0].Input.Connect(0,Ed->BaseColor.Expression);
                if (Grades->Num()==2)
                {
                    // Bush shaders use the decoded SRASM subsurface amount as a trunk mask.
                    Grade->Inputs[1].InputName = TEXT("SubsurfaceMask");
                    Grade->Inputs[1].Input.Connect(4,S);
                    Grade->Code = FString::Printf(TEXT("return lerp(%s,%s,1-saturate(SubsurfaceMask*100));"),*Terms[0],*Terms[1]);
                }
                else Grade->Code = FString::Printf(TEXT("return %s;"),*Terms[0]);
                Ed->BaseColor.Connect(0,Grade);
            }
            const FJson* HeightTint;
            if (Data->TryGetObjectField(TEXT("foliage_height_tint"),HeightTint))
            {
                // The native varying is the world-space height above the
                // instance pivot, including instance scale and rotation.
                auto* Zero = Node<UMaterialExpressionConstant3Vector>(M,-1380,-780);
                Zero->Constant = FLinearColor::Black;
                auto* Pivot = Node<UMaterialExpressionTransformPosition>(M,-1150,-780);
                Pivot->TransformSourceType = TRANSFORMPOSSOURCE_Instance;
                Pivot->TransformType = TRANSFORMPOSSOURCE_World;
                Pivot->Input.Connect(0,Zero);
                auto* Pos = Node<UMaterialExpressionWorldPosition>(M,-1150,-920);
                Pos->WorldPositionShaderOffset = WPT_ExcludeAllShaderOffsets;
                auto* Delta = Node<UMaterialExpressionSubtract>(M,-820,-850);
                Delta->A.Connect(0,Pos);
                Delta->B.Connect(0,Pivot);
                const auto Bottom = LinearRGB(*HeightTint,TEXT("bottom"));
                const auto Top = LinearRGB(*HeightTint,TEXT("top"));
                const double Distance = (*HeightTint)->GetNumberField(TEXT("distance_m"));
                const double Curve = (*HeightTint)->GetNumberField(TEXT("curve"));
                auto* Gradient = Node<UMaterialExpressionCustom>(M,80,-350);
                Gradient->Description = TEXT("Foliage height tint after asset grading");
                Gradient->OutputType = CMOT_Float3;
                Gradient->Inputs.SetNum(2);
                Gradient->Inputs[0].InputName = TEXT("Graded");
                Gradient->Inputs[0].Input.Connect(0,Ed->BaseColor.Expression);
                Gradient->Inputs[1].InputName = TEXT("FromPivot");
                Gradient->Inputs[1].Input.Connect(0,Delta);
                Gradient->Code = FString::Printf(
                    TEXT("float t = pow(saturate(FromPivot.z * 0.01 / max(0.001, %.9f)), %.9f); ")
                    TEXT("return Graded * lerp(float3(%.9f,%.9f,%.9f),float3(%.9f,%.9f,%.9f),t);"),
                    Distance,Curve,Bottom.R,Bottom.G,Bottom.B,Top.R,Top.G,Top.B);
                Ed->BaseColor.Connect(0,Gradient);
            }
            bool bFoliage = false;
            if (Data->TryGetBoolField(TEXT("foliage_ss"),bFoliage) && bFoliage)
            {
                M->TwoSided = true;
                M->SetShadingModel(MSM_TwoSidedFoliage);
                auto* Transmitted = Node<UMaterialExpressionMultiply>(M,-245,340);
                Transmitted->A.Connect(0,Ed->BaseColor.Expression);
                Transmitted->B.Connect(4,S);
                Ed->SubsurfaceColor.Connect(0,Transmitted);
            }
        }
        if (!WeatherSurface(M,Data) || !SpecialWeathering(M,Data)) return nullptr;
        M->PostEditChange();
        if (!Save(M)) return nullptr;
        Materials.Add(Key,M);
        return M;
    }

#include "GroundBlend.inl"

    UMaterial* Ground(const FJson& Data)
    {
        auto* M = NewAsset<UMaterial>(Folder / TEXT("Materials"), TEXT("M_Ground"));
        const int32 W = Data->GetIntegerField(TEXT("width"));
        const int32 H = Data->GetIntegerField(TEXT("height"));
        const double MW = Data->GetIntegerField(TEXT("material_width"));
        const double MH = Data->GetIntegerField(TEXT("material_height"));
        // Landscape UV0 is in quads. Match texel centres at the first and last grid vertices.
        auto* UV = Node<UMaterialExpressionTextureCoordinate>(M, -1600, -200);
        UV->UTiling = (1.0 - 1.0/MW)/(W-1);
        UV->VTiling = (1.0 - 1.0/MH)/(H-1);
        auto* Offset = Node<UMaterialExpressionConstant2Vector>(M,-1600,0);
        Offset->R = 0.5/MW;
        Offset->G = 0.5/MH;
        auto* Add = Node<UMaterialExpressionAdd>(M,-1350,-200);
        Add->A.Connect(0,UV);
        Add->B.Connect(0,Offset);
        auto* Cutout = Node<UMaterialExpressionLandscapeVisibilityMask>(M,-280,-300);
        M->BlendMode = BLEND_Masked;
        M->OpacityMaskClipValue = 0.5f;
        M->GetEditorOnlyData()->OpacityMask.Connect(0,Cutout);
        const auto& Layers = Data->GetArrayField(TEXT("layers"));
        FGroundArrays Arrays;
        if (!Arrays.Load(Data,Folder)) return nullptr;
        if (!Layers.IsEmpty() && Layers[0]->AsObject()->HasField(TEXT("blend_mode")))
        {
            if (!GroundBlend(M,Data,Add,Arrays)) return nullptr;
            M->PostEditChange();
            return Save(M) ? M : nullptr;
        }
        UMaterialExpression* Sum = nullptr;
        UMaterialExpression* Packed = nullptr;
        bool bHasNAR = false;
        bool bRemapAll = true;
        int32 Y = 0;
        TMap<FString, UMaterialExpressionTextureSample*> Weights;
        for (const auto& Entry : Data->GetArrayField(TEXT("layers")))
        {
            const auto& Layer = Entry->AsObject();
            const FString Weight = Layer->GetStringField(TEXT("weight"));
            auto*& Mask = Weights.FindOrAdd(Weight);
            if (!Mask)
            {
                Mask = Sample(M, Weight, SAMPLERTYPE_LinearColor, -1050,Y,true);
                if (!Mask) return nullptr;
                Mask->Coordinates.Connect(0,Add);
            }
            auto* Mul = Node<UMaterialExpressionMultiply>(M,-440,Y);
            Mul->B.Connect(1 + Layer->GetIntegerField(TEXT("channel")),Mask);
            auto* Detail = Node<UMaterialExpressionMultiply>(M,-440,Y+380);
            Detail->B.Connect(1 + Layer->GetIntegerField(TEXT("channel")),Mask);
            FString File;
            if (Layer->TryGetStringField(TEXT("albedo"), File))
            {
                auto* Coord = Node<UMaterialExpressionTextureCoordinate>(M,-1050,Y+280);
                const float Repeats = 2048.0 * Layer->GetNumberField(TEXT("tiling"));
                Coord->UTiling = Repeats/(W-1);
                bool bFlipV = false;
                Layer->TryGetBoolField(TEXT("flip_v"),bFlipV);
                Coord->VTiling = (bFlipV ? -Repeats : Repeats)/(H-1);
                auto* Map = Arrays.Textures.IsEmpty() ? Sample(M,File,SAMPLERTYPE_Color,-745,Y+45)
                    : Arrays.Sample(M,TEXT("albedo"),File,Coord,Y+45);
                if (!Map) return nullptr;
                if (Arrays.Textures.IsEmpty()) Map->Coordinates.Connect(0,Coord);
                Mul->A.Connect(0,Map);
                if (Layer->TryGetStringField(TEXT("nar"),File))
                {
                    auto* NAR = Arrays.Textures.IsEmpty() ? Sample(M,File,SAMPLERTYPE_Masks,-745,Y+370)
                        : Arrays.Sample(M,TEXT("nar"),File,Coord,Y+370);
                    if (!NAR) return nullptr;
                    if (Arrays.Textures.IsEmpty()) NAR->Coordinates.Connect(0,Coord);
                    Detail->A.Connect(5,NAR); // RGBA output
                    bool bRemap = false;
                    Layer->TryGetBoolField(TEXT("nar_roughness"),bRemap);
                    bRemapAll &= bRemap;
                    bHasNAR = true;
                }
            }
            else
            {
                auto* Neutral = Node<UMaterialExpressionConstant3Vector>(M,-745,Y+45);
                Neutral->Constant = FLinearColor(0.18,0.18,0.18);
                Mul->A.Connect(0,Neutral);
            }
            if (!Detail->A.Expression)
            {
                bRemapAll = false;
                auto* Default = Node<UMaterialExpressionConstant4Vector>(M,-745,Y+370);
                Default->Constant = FLinearColor(.5,.5,1,.75);
                Detail->A.Connect(0,Default);
            }
            if (Sum)
            {
                auto* Combine = Node<UMaterialExpressionAdd>(M,-200,Y);
                Combine->A.Connect(0,Sum);
                Combine->B.Connect(0,Mul);
                Sum = Combine;
                auto* Acc = Node<UMaterialExpressionAdd>(M,-200,Y+380);
                Acc->A.Connect(0,Packed);
                Acc->B.Connect(0,Detail);
                Packed = Acc;
            }
            else { Sum = Mul; Packed = Detail; }
            Y += 740;
        }
        if (!Sum) return nullptr;
        M->GetEditorOnlyData()->BaseColor.Connect(0,Sum);
        if (bHasNAR)
        {
            auto Mask = [&](bool XY,bool B,bool A,int Row)
            {
                auto* Channels = Node<UMaterialExpressionComponentMask>(M,-880,Row);
                Channels->Input.Connect(0,Packed);
                Channels->R=XY; Channels->G=XY; Channels->B=B; Channels->A=A;
                return Channels;
            };
            auto* Double = Node<UMaterialExpressionMultiply>(M,-670,Y);
            Double->A.Connect(0,Mask(true,false,false,Y));
            Double->ConstB = 2;
            auto* Bias = Node<UMaterialExpressionAdd>(M,-480,Y);
            Bias->A.Connect(0,Double);
            Bias->ConstB = -1;
            auto* Normal = Node<UMaterialExpressionDeriveNormalZ>(M,-260,Y);
            Normal->InXY.Connect(0,Bias);
            M->GetEditorOnlyData()->Normal.Connect(0,Normal);
            M->GetEditorOnlyData()->AmbientOcclusion.Connect(0,Mask(false,true,false,Y+130));
            UMaterialExpression* R = Mask(false,false,true,Y+260);
            if (bRemapAll)
            {
                auto* Scale = Node<UMaterialExpressionMultiply>(M,-670,Y+260);
                Scale->A.Connect(0,R);
                Scale->ConstB = .955f;
                auto* Base = Node<UMaterialExpressionAdd>(M,-480,Y+260);
                Base->A.Connect(0,Scale);
                Base->ConstB = .045f;
                R = Base;
            }
            M->GetEditorOnlyData()->Roughness.Connect(0,R);
        }
        M->PostEditChange();
        return Save(M) ? M : nullptr;
    }

    bool WaterMaterial(const FJson& Data)
    {
        auto* M = NewAsset<UMaterial>(Folder / TEXT("Materials"),TEXT("M_WaterPreview"));
        M->SetShadingModel(MSM_SingleLayerWater);
        M->bUsedWithInstancedStaticMeshes = true;
        M->bTangentSpaceNormal = false;
        auto* Ed = M->GetEditorOnlyData();
        Ed->BaseColor.UseConstant = Ed->Roughness.UseConstant = Ed->Specular.UseConstant = true;
        Ed->BaseColor.Constant = FColor::Black;
        Ed->Roughness.Constant = 0.14f;
        Ed->Specular.Constant = 0.255f;
        Ed->Opacity.UseConstant = true;
        Ed->Opacity.Constant = 0.02f;
        // The archived region supplies elevation. Volume optics and wave
        // sampling are preview parameters, separated from the landscape.
        auto* Volume = Node<UMaterialExpressionSingleLayerWaterMaterialOutput>(M,-230,420);
        auto* Scatter = Node<UMaterialExpressionConstant3Vector>(M,-540,380);
        auto* Absorb = Node<UMaterialExpressionConstant3Vector>(M,-540,550);
        Scatter->Constant = FLinearColor(0.00065f,0.0011f,0.00125f);
        Absorb->Constant = FLinearColor(0.0055f,0.0027f,0.0022f);
        const FJson* Coeff;
        if (Data->TryGetObjectField(TEXT("coefficients"),Coeff))
        {
            Scatter->Constant = LinearRGB(*Coeff,TEXT("scatter"));
            Absorb->Constant = LinearRGB(*Coeff,TEXT("absorb"));
        }
        Volume->ScatteringCoefficients.Connect(0,Scatter);
        Volume->AbsorptionCoefficients.Connect(0,Absorb);
        FString File;
        if (Data->TryGetStringField(TEXT("waves"),File))
        {
            auto* Map = Node<UMaterialExpressionTextureObject>(M,-890,30);
            Map->SamplerType = SAMPLERTYPE_Masks;
            Map->Texture = Texture(File,SAMPLERTYPE_Masks);
            if (!Map->Texture) return false;
            auto* N = Node<UMaterialExpressionCustom>(M,-430,-140);
            N->Description = TEXT("Static wave normal preview");
            N->OutputType = CMOT_Float3;
            N->Inputs.Reset();
            auto& Pos = N->Inputs.AddDefaulted_GetRef();
            Pos.InputName = TEXT("SurfacePos");
            Pos.Input.Connect(0,Node<UMaterialExpressionWorldPosition>(M,-890,-185));
            auto& Tex = N->Inputs.AddDefaulted_GetRef();
            Tex.InputName = TEXT("WaveMap");
            Tex.Input.Connect(0,Map);
            N->Code = TEXT("float2 p=SurfacePos.xy*0.01;\n")
                TEXT("float2 a=Texture2DSample(WaveMap,WaveMapSampler,p/46.0).rg;\n")
                TEXT("float2 b=Texture2DSample(WaveMap,WaveMapSampler,float2(p.y,-p.x)/13.0).rg;\n")
                TEXT("a=sqrt(saturate(a))-0.47; b=sqrt(saturate(b))-0.47;\n")
                TEXT("return normalize(float3(a*0.36+float2(-b.y,b.x)*0.19,1));");
            Ed->Normal.Connect(0,N);
        }
        M->PostEditChange();
        if (!Save(M)) return false;
        Materials.Add(TEXT("M_WaterPreview"),M);
        return true;
    }

    bool Water(const FJson& Data)
    {
        const double Size = Data->GetNumberField(TEXT("extent_m"));
        const FJson* Grid;
        const bool bGrid = Data->TryGetObjectField(TEXT("mesh"),Grid);
        const double Z = bGrid ? 0. : Data->GetNumberField(TEXT("level_m")) * 100.;
        if (!(Size>0 && Size<=100000) || !FMath::IsFinite(Z) || !WaterMaterial(Data)) return false;
        auto* M = Materials.FindChecked(TEXT("M_WaterPreview"));
        auto* Plane = bGrid ? Mesh(*Grid) : LoadObject<UStaticMesh>(nullptr,TEXT("/Engine/BasicShapes/Plane.Plane"));
        if (!Plane) return false;
        auto* A = World->SpawnActor<AStaticMeshActor>(FVector(0.,0.,Z),FRotator::ZeroRotator);
        bool bBoundary = false;
        if (bGrid) (*Grid)->TryGetBoolField(TEXT("inferred_boundary"),bBoundary);
        A->SetActorLabel(bBoundary ? TEXT("Water surface (boundary preview)") :
            (bGrid ? TEXT("Water surface (captured grid)") : TEXT("Water surface (preview)")));
        A->SetFolderPath(TEXT("Water"));
        A->Tags.Add(FName(TEXT("HD2Water")));
        auto* C = A->GetStaticMeshComponent();
        C->SetStaticMesh(Plane);
        C->SetCollisionEnabled(ECollisionEnabled::NoCollision);
        C->SetCastShadow(false);
        C->SetMaterial(0,M);
        if (!bGrid) A->SetActorScale3D(FVector(Size,Size,1.));
        return true;
    }

    bool Terrain(const FJson& Data)
    {
        const int W = Data->GetIntegerField(TEXT("width"));
        const int H = Data->GetIntegerField(TEXT("height"));
        TArray<uint8> Raw;
        if (W<2 || W>8192 || H<2 || H>8192 ||
            !FFileHelper::LoadFileToArray(Raw,*Data->GetStringField(TEXT("height_file"))) ||
            Raw.Num()!=W*H*2) return false;
        auto* GroundMat = Ground(Data);
        if (!GroundMat) return false;
        // Keep every R16 sample at its original position. Pad only the positive edges.
        const int Sections = W>2049 || H>2049 ? 2 : 1;
        const int Q = W>4097 || H>4097 ? 127 : 63;
        const int Span = Q*Sections;
        const int NX = FMath::DivideAndRoundUp(W-1,Span)*Span;
        const int NY = FMath::DivideAndRoundUp(H-1,Span)*Span;
        TMap<FGuid,TArray<uint16>> Heights;
        TMap<FGuid,TArray<FLandscapeImportLayerInfo>> Layers;
        auto& Grid = Heights.Add(FGuid());
        Layers.Add(FGuid());
        Grid.SetNumUninitialized((NX+1)*(NY+1));
        for (int Y=0;Y<=NY;++Y)
        {
            auto* Row = Grid.GetData()+Y*(NX+1);
            FMemory::Memcpy(Row, Raw.GetData()+FMath::Min(Y,H-1)*W*2, W*2);
            for (int X=W;X<=NX;++X) Row[X]=Row[W-1];
        }
        auto* Land = World->SpawnActor<ALandscape>(FVector(-102400,-102400,50000./65535.), FRotator::ZeroRotator);
        if (!Land) return false;
        Land->bCanHaveLayersContent = false;
        Land->LandscapeMaterial = GroundMat;
        Land->SetActorRelativeScale3D(FVector(204800./(W-1),204800./(H-1),12800000./65535.));
        Land->StaticLightingLOD = 2;
        if ((NX+1>W || NY+1>H) && ALandscapeProxy::VisibilityLayer)
        {
            // Hide the padding required by the component grid.
            FLandscapeImportLayerInfo Holes(ALandscapeProxy::VisibilityLayer->LayerName);
            Holes.LayerInfo = ALandscapeProxy::VisibilityLayer;
            Holes.LayerData.Init(255,(NX+1)*(NY+1));
            for (int Y=0;Y<H;++Y) FMemory::Memzero(Holes.LayerData.GetData()+Y*(NX+1),W);
            Layers.FindChecked(FGuid()).Add(MoveTemp(Holes));
        }
        Land->Import(FGuid::NewGuid(),0,0,NX,NY,Sections,Q,Heights,TEXT(""),Layers,
            ELandscapeImportAlphamapType::Additive,TArrayView<const FLandscapeLayer>());
        Land->SetActorLabel(TEXT("Terrain"));
        if (!Land->GetLandscapeInfo()) return false;
        Land->GetLandscapeInfo()->UpdateLayerInfoMap(Land);
        Land->RegisterAllComponents();
        return true;
    }

    UStaticMesh* Mesh(const FJson& Data)
    {
        const FString Key = Data->GetStringField(TEXT("key"));
        auto* SM = NewAsset<UStaticMesh>(Folder / TEXT("Meshes"), Key);
        FMeshDescription Desc;
        FStaticMeshAttributes A(Desc);
        A.Register();
        auto Positions = A.GetVertexPositions();
        auto Normals = A.GetVertexInstanceNormals();
        auto UVs = A.GetVertexInstanceUVs();
        auto Tangents = A.GetVertexInstanceTangents();
        auto Signs = A.GetVertexInstanceBinormalSigns();
        auto Colors = A.GetVertexInstanceColors();
        TArray<FPolygonGroupID> Groups;
        for (const auto& Item : Data->GetArrayField(TEXT("materials")))
        {
            auto* Mat = Surface(Item->AsObject());
            if (!Mat) return nullptr;
            const FName Slot(*FString::Printf(TEXT("Slot_%d"),Groups.Num()));
            Groups.Add(Desc.CreatePolygonGroup());
            A.GetPolygonGroupMaterialSlotNames()[Groups.Last()] = Slot;
            SM->GetStaticMaterials().Add(FStaticMaterial(Mat,Slot,Slot));
        }
        struct FVertex { FVector3f Pos, Normal; FVector2f UV; };
        static_assert(sizeof(FVertex)==32);
        TArray<uint8> Bytes;
        if (!FFileHelper::LoadFileToArray(Bytes,*Data->GetStringField(TEXT("geometry"))) || Bytes.Num()<8)
            return nullptr;
        const auto* Head = reinterpret_cast<const uint32*>(Bytes.GetData());
        const int64 NV = Head[0], NT = Head[1];
        if (!NV || !NT || 8+32*NV+16*NT != Bytes.Num()) return nullptr;
        FExtraChannels Extra;
        if (!Extra.Load(Data,NV)) return nullptr;
        UVs.SetNumChannels(Extra.SourceUVCount+Extra.ReservedUVs);
        const auto* Vertices = reinterpret_cast<const FVertex*>(Head+2);
        const auto* Tris = reinterpret_cast<const uint32*>(Vertices+NV);
        Desc.ReserveNewVertices(NV);
        Desc.ReserveNewVertexInstances(NV);
        Desc.ReserveNewTriangles(NT);
        TArray<FVertexInstanceID> IDs;
        IDs.Reserve(NV);
        for (int i=0; i<NV; ++i)
        {
            const auto V = Desc.CreateVertex();
            const auto VI = Desc.CreateVertexInstance(V);
            IDs.Add(VI);
            Positions[V] = Vertices[i].Pos;
            Normals[VI] = Vertices[i].Normal;
            UVs.Set(VI,0,Vertices[i].UV);
            if (!Extra.Bytes.IsEmpty())
            {
                const float* P = Extra.Row(i);
                Tangents[VI] = FVector3f(P[0],P[1],P[2]);
                Signs[VI] = P[3];
                Colors[VI] = FVector4f(P[4],P[5],P[6],P[7]);
                for (int32 U=1;U<Extra.SourceUVCount;++U)
                    UVs.Set(VI,Extra.Channel(U),FVector2f(P[6+2*U],P[7+2*U]));
            }
            if (Extra.ReservedUVs)
            {
                // Keep UV0 for the model masks. Carry local metres and normal
                // in the source convention, independent of per-instance scale.
                const auto P = Vertices[i].Pos * .01f;
                const auto N = Vertices[i].Normal;
                UVs.Set(VI,1,FVector2f(P.X,-P.Y));
                UVs.Set(VI,2,FVector2f(P.Z,N.X));
                UVs.Set(VI,3,FVector2f(-N.Y,N.Z));
            }
        }
        for (int i=0;i<NT;++i,Tris+=4)
        {
            if (Tris[3]>=uint32(Groups.Num()) || Tris[0]>=NV || Tris[1]>=NV || Tris[2]>=NV)
                return nullptr;
            const FVertexInstanceID Corners[] = {IDs[Tris[0]],IDs[Tris[1]],IDs[Tris[2]]};
            Desc.CreateTriangle(Groups[Tris[3]],Corners);
        }
        auto& Settings = SM->AddSourceModel().BuildSettings;
        Settings.bRecomputeNormals = false;
        Settings.bRecomputeTangents = Extra.Bytes.IsEmpty();
        Settings.bUseHighPrecisionTangentBasis = true;
        Settings.bGenerateLightmapUVs = false;
        Settings.bUseFullPrecisionUVs = true;
        *SM->CreateMeshDescription(0) = MoveTemp(Desc);
        SM->CommitMeshDescription(0);
        SM->Build(true);
        FAssetCompilingManager::Get().FinishAllCompilation();
        return Save(SM) ? SM : nullptr;
    }

    bool PlaceDecal(const FJson& Row)
    {
        const auto& Data = Row->GetObjectField(TEXT("material"));
        const FString Key = Data->GetStringField(TEXT("key"));
        UMaterial*& Mat = Materials.FindOrAdd(Key);
        if (!Mat)
        {
            Mat = NewAsset<UMaterial>(Folder / TEXT("Materials"),Key);
            Mat->MaterialDomain = MD_DeferredDecal;
            Mat->BlendMode = BLEND_Translucent;
            auto* S = Sample(Mat,Data->GetStringField(TEXT("albedo")),SAMPLERTYPE_Color,-800,-300);
            if (!S) return false;
            S->SamplerSource = SSM_Clamp_WorldGroupSettings;
            const auto& Tint = Data->GetArrayField(TEXT("color"));
            auto* C = Node<UMaterialExpressionConstant3Vector>(Mat,-800,-20);
            C->Constant = FLinearColor(Tint[0]->AsNumber(),Tint[1]->AsNumber(),Tint[2]->AsNumber());
            auto* Base = Node<UMaterialExpressionMultiply>(Mat,-400,-200);
            Base->A.Connect(0,S);
            Base->B.Connect(0,C);
            auto* Mask = Node<UMaterialExpressionMultiply>(Mat,-400,60);
            Mask->A.Connect(4,S);
            Mask->ConstB = Data->GetNumberField(TEXT("opacity"));
            Mat->GetEditorOnlyData()->BaseColor.Connect(0,Base);
            Mat->GetEditorOnlyData()->Opacity.Connect(0,Mask);
            Mat->PostEditChange();
            if (!Save(Mat)) return false;
        }
        auto* A = World->SpawnActor<ADecalActor>();
        if (!A || Row->GetArrayField(TEXT("pose")).Num()!=16) return false;
        A->SetActorLabel(Row->GetStringField(TEXT("label")));
        A->SetFolderPath(TEXT("Decals"));
        A->Tags.Add(FName(*Row->GetStringField(TEXT("hash"))));
        const FMatrix Pose = DecalPose(Row);
        A->SetActorTransform(FTransform(Pose));
        // FQuat::Rotator snaps near-vertical projection axes to +/-90 deg.
        // The root's serialized rotator must retain the actual small tilt.
        A->GetDecal()->SetRelativeRotationExact(Pose.GetMatrixWithoutScale().Rotator());
        // The captured mesh is a one metre cube, already scaled by the unit.
        A->GetDecal()->DecalSize = FVector(50.);
        A->GetDecal()->SetDecalMaterial(Mat);
        return true;
    }

    bool Place(const FJson& Data)
    {
        auto* SM = Mesh(Data);
        if (!SM) return false;
        TArray<uint8> Bytes;
        if (!FFileHelper::LoadFileToArray(Bytes,*Data->GetStringField(TEXT("instances"))) ||
            !Bytes.Num() || Bytes.Num()%64) return false;
        TBitArray<> Mask;
        int32 MaskCount;
        if (!MaskedRows(Data,Bytes.Num()/64,Mask,MaskCount)) return false;
        return PlaceRows(Data,SM,Bytes,Mask,false,Bytes.Num()/64-MaskCount)
            && PlaceRows(Data,SM,Bytes,Mask,true,MaskCount);
    }

    bool PlaceRows(const FJson& Data, UStaticMesh* SM, const TArray<uint8>& Bytes,
                   const TBitArray<>& Mask, bool bMasked, int32 Num)
    {
        if (!Num) return true;
        auto* A = World->SpawnActor<AActor>();
        A->SetActorLabel(Data->GetStringField(TEXT("label")) + (bMasked ? TEXT("_hidden") : TEXT("")));
        if (bMasked)
        {
            A->Tags.Add(FName(TEXT("HD2MaskZero")));
            A->SetFolderPath(TEXT("Hidden by mission"));
        }
        else A->SetFolderPath(*Data->GetStringField(TEXT("group")));
        auto* Component = NewObject<UInstancedStaticMeshComponent>(A,TEXT("Placements"),RF_Transactional);
        A->SetRootComponent(Component);
        A->AddInstanceComponent(Component);
        Component->SetMobility(EComponentMobility::Static);
        Component->SetStaticMesh(SM);
        Component->SetCollisionEnabled(ECollisionEnabled::NoCollision);
        const FJson* Cull;
        if (Data->TryGetObjectField(TEXT("scatter_cull"),Cull))
        {
            const int32 Start = (*Cull)->GetIntegerField(TEXT("start_cm"));
            const int32 End = (*Cull)->GetIntegerField(TEXT("end_cm"));
            if (Start<0 || End<=Start) return false;
            Component->SetCullDistances(Start,End);
        }
        bool bSky = false;
        if (Data->TryGetBoolField(TEXT("sky"), bSky) && bSky)
        {
            Component->SetCastShadow(false);
            Component->SetBoundsScale(50000.f);
            Component->SetCanEverAffectNavigation(false);
        }
        bool bHelper = false;
        if (bMasked || (Data->TryGetBoolField(TEXT("helper"), bHelper) && bHelper))
        {
            // Projection volumes and editor widgets are not opaque scene geometry.
            Component->SetVisibility(false);
            Component->SetHiddenInGame(true);
            Component->SetCastShadow(false);
        }
        // FTransform decomposition loses shear in non-uniformly scaled hierarchies.
        // ISM serializes full matrices. Fill them before registering the component.
        Component->PerInstanceSMData.Reserve(Num);
        for (int32 i=0;i<Bytes.Num();i+=64)
        {
            if (bool(Mask[i/64])!=bMasked) continue;
            FMatrix44f Matrix;
            FMemory::Memcpy(&Matrix,Bytes.GetData()+i,64);
            Component->PerInstanceSMData.Emplace(FMatrix(Matrix));
        }
        Component->RegisterComponent();
        Instances+=Num;
        return Component->GetInstanceCount()==Num;
    }
};

// Check the saved editor source geometry, independently of the render LODs.
// Keep the validation tied to the prepared mesh so edits to an older map or
// mismatched material indices cannot pass the placement checks unnoticed.
static bool VerifyMesh(UStaticMesh* Mesh, const FJson& Asset, int64& Vertices, int64& Triangles)
{
    TArray<uint8> Bytes;
    if (!FFileHelper::LoadFileToArray(Bytes,*Asset->GetStringField(TEXT("geometry"))) || Bytes.Num()<8)
        return false;
    const auto* Header = reinterpret_cast<const uint32*>(Bytes.GetData());
    const int64 NV = Header[0], NT = Header[1];
    if (!NV || !NT || Bytes.Num()!=8+NV*32+NT*16) return false;
    const auto* Desc = Mesh->GetMeshDescription(0);
    if (!Desc || Desc->Vertices().Num()!=NV || Desc->VertexInstances().Num()!=NV
        || Desc->Triangles().Num()!=NT) return false;
    FStaticMeshConstAttributes Attributes(*Desc);
    FExtraChannels Extra;
    if (!Extra.Load(Asset,NV)) return false;
    const auto P = Attributes.GetVertexPositions();
    const auto N = Attributes.GetVertexInstanceNormals();
    const auto UV = Attributes.GetVertexInstanceUVs();
    const auto T = Attributes.GetVertexInstanceTangents();
    const auto Sign = Attributes.GetVertexInstanceBinormalSigns();
    const auto C = Attributes.GetVertexInstanceColors();
    if (UV.GetNumChannels()!=Extra.SourceUVCount+Extra.ReservedUVs) return false;
    for (int32 i=0; i<NV; ++i)
    {
        const FVertexID V(i);
        const FVertexInstanceID VI(i);
        const uint8* In = Bytes.GetData()+8+32*i;
        if (!Desc->IsVertexValid(V) || !Desc->IsVertexInstanceValid(VI)
            || Desc->GetVertexInstanceVertex(VI)!=V) return false;
        const FVector3f SavedP = P[V], SavedN = N[VI];
        const FVector2f SavedUV = UV.Get(VI,0);
        if (FMemory::Memcmp(&SavedP,In,12) || FMemory::Memcmp(&SavedN,In+12,12)
            || FMemory::Memcmp(&SavedUV,In+24,8)) return false;
        if (!Extra.Bytes.IsEmpty())
        {
            const float* Src = Extra.Row(i);
            const FVector3f Tangent = T[VI];
            const FVector4f Color = C[VI];
            if (FMemory::Memcmp(&Tangent,Src,12) || Sign[VI]!=Src[3] ||
                FMemory::Memcmp(&Color,Src+4,16)) return false;
            for (int32 U=1;U<Extra.SourceUVCount;++U)
            {
                const FVector2f Next = UV.Get(VI,Extra.Channel(U));
                if (FMemory::Memcmp(&Next,Src+6+2*U,8)) return false;
            }
        }
    }
    const uint32* Indices = Header+2+NV*8;
    for (int32 i=0; i<NT; ++i,Indices+=4)
    {
        const FTriangleID Triangle(i);
        if (!Desc->IsTriangleValid(Triangle) ||
            Desc->GetTrianglePolygonGroup(Triangle).GetValue()!=int32(Indices[3])) return false;
        const auto Corners = Desc->GetTriangleVertexInstances(Triangle);
        for (int j=0;j<3;++j)
            if (Corners[j].GetValue()!=int32(Indices[j])) return false;
    }
    Vertices+=NV;
    Triangles+=NT;
    return true;
}

static bool Verify(UWorld* World, const FJson& Data, int32& Count)
{
    if (!World || !VerifyEnvironment(World,Data)) return false;
    const FJson* Water;
    if (Data->TryGetObjectField(TEXT("water"),Water))
    {
        int32 Found = 0;
        const FJson* Grid;
        const bool bGrid = (*Water)->TryGetObjectField(TEXT("mesh"),Grid);
        const double Level = bGrid ? 0. : (*Water)->GetNumberField(TEXT("level_m"));
        const double Extent = (*Water)->GetNumberField(TEXT("extent_m"));
        for (TActorIterator<AStaticMeshActor> It(World);It;++It)
        {
            if (!It->ActorHasTag(FName(TEXT("HD2Water")))) continue;
            ++Found;
            auto* C = It->GetStaticMeshComponent();
            auto* Mat = C->GetMaterial(0);
            if (!C->GetStaticMesh()
                || !C->GetVisibleFlag() || !Mat || Mat->GetName()!=TEXT("M_WaterPreview")
                || !Mat->GetMaterial()->GetShadingModels().HasShadingModel(MSM_SingleLayerWater)
                || !It->GetActorLocation().Equals(FVector(0.,0.,Level*100.),1e-4)
                || !It->GetActorRotation().IsNearlyZero() ||
                !It->GetActorScale3D().Equals(bGrid ? FVector::OneVector : FVector(Extent,Extent,1.),1e-5)) return false;
            if (bGrid)
            {
                int64 NV=0, NT=0;
                if (C->GetStaticMesh()->GetName()!=(*Grid)->GetStringField(TEXT("key"))
                    || !VerifyMesh(C->GetStaticMesh(),*Grid,NV,NT)) return false;
                UE_LOG(LogSceneDumper,Display,TEXT("Verified water grid %lld vertices, %lld triangles and material"),NV,NT);
            }
            else if (C->GetStaticMesh()->GetPathName()!=TEXT("/Engine/BasicShapes/Plane.Plane")) return false;
            const FJson* Coeff;
            if ((*Water)->TryGetObjectField(TEXT("coefficients"),Coeff))
            {
                bool bChecked=false;
                for (UMaterialExpression* E : Mat->GetMaterial()->GetExpressions())
                    if (auto* V = Cast<UMaterialExpressionSingleLayerWaterMaterialOutput>(E))
                    {
                        auto* S = Cast<UMaterialExpressionConstant3Vector>(V->ScatteringCoefficients.Expression);
                        auto* A = Cast<UMaterialExpressionConstant3Vector>(V->AbsorptionCoefficients.Expression);
                        if (!S || !A || !S->Constant.Equals(LinearRGB(*Coeff,TEXT("scatter")),1e-7f)
                            || !A->Constant.Equals(LinearRGB(*Coeff,TEXT("absorb")),1e-7f)) return false;
                        bChecked=true;
                    }
                if (!bChecked) return false;
                UE_LOG(LogSceneDumper,Display,TEXT("Verified water scattering and absorption inputs"));
            }
            FString File;
            if ((*Water)->TryGetStringField(TEXT("waves"),File))
            {
                const FString Key = FString::Printf(TEXT("T_%d_%s"),int(SAMPLERTYPE_Masks),*FPaths::GetBaseFilename(File));
                bool bBound = false;
                for (UMaterialExpression* E : Mat->GetMaterial()->GetExpressions())
                    if (auto* T = Cast<UMaterialExpressionTextureObject>(E))
                        bBound |= T->Texture && T->Texture->GetName()==Key;
                if (!bBound) return false;
            }
        }
        if (Found!=1) return false;
        if (!bGrid) UE_LOG(LogSceneDumper,Display,TEXT("Verified water preview %.5f m, %.1f m extent and material"),Level,Extent);
    }
    const TArray<TSharedPtr<FJsonValue>>* Camera;
    if (Data->TryGetArrayField(TEXT("camera"),Camera) && Camera->Num()==6)
    {
        const auto& C = *Camera;
        TActorIterator<ACameraActor> View(World);
        if (!View || !View->GetActorLocation().Equals(FVector(C[0]->AsNumber(),C[1]->AsNumber(),C[2]->AsNumber()),1e-4)
            || !View->GetActorQuat().Equals(FRotator(C[3]->AsNumber(),C[4]->AsNumber(),C[5]->AsNumber()).Quaternion(),1e-6))
            return false;
        double FOV;
        if (Data->TryGetNumberField(TEXT("horizontal_fov"),FOV) &&
            (!FMath::IsNearlyEqual(double(View->GetCameraComponent()->FieldOfView),FOV,1e-4)
             || !FMath::IsNearlyEqual(double(View->GetCameraComponent()->AspectRatio),Data->GetNumberField(TEXT("aspect_ratio")),1e-5)))
            return false;
        UE_LOG(LogSceneDumper,Display,TEXT("Verified captured camera transform and saved field of view %.4f"),View->GetCameraComponent()->FieldOfView);
    }
    FVector Ray;
    if (SunDirection(Data,Ray))
    {
        TActorIterator<ADirectionalLight> Sun(World);
        if (!Sun || !Sun->GetActorForwardVector().Equals(Ray,1.e-5))
        {
            UE_LOG(LogSceneDumper,Error,TEXT("Directional light expected %s, loaded %s"),
                *Ray.ToString(),Sun ? *Sun->GetActorForwardVector().ToString() : TEXT("no actor"));
            return false;
        }
        UE_LOG(LogSceneDumper,Display,TEXT("Verified directional light orientation %s"),*Ray.ToString());
        auto* Light = CastChecked<UDirectionalLightComponent>(Sun->GetLightComponent());
        if (Data->HasField(TEXT("sun_rgb")))
        {
            TActorIterator<ASkyAtmosphere> Atmos(World);
            float Incident = Light->Intensity;
            if (!Atmos || Light->LightColor!=IncidentLight(Data,Atmos->GetComponent(),Light,Incident).ToFColor(true) ||
                !FMath::IsNearlyEqual(Incident,Light->Intensity,1.e-4f)) return false;
            UE_LOG(LogSceneDumper,Display,TEXT("Verified directional light color %s, intensity %.5f"),
                *Light->LightColor.ToString(),Light->Intensity);
        }
        bool bSuppress = false;
        if (Data->TryGetBoolField(TEXT("suppress_sun_disc"),bSuppress) && bSuppress &&
            !Light->GetAtmosphereSunDiskColorScale().Equals(FLinearColor::Black)) return false;
        double Angle;
        if (Data->TryGetNumberField(TEXT("sun_angle"),Angle))
        {
            if (FMath::Abs(double(Light->LightSourceAngle)-Angle)>1.e-5) return false;
            UE_LOG(LogSceneDumper,Display,TEXT("Verified sun diameter %.6f degrees"),Angle);
            bool bMeshDisc = false;
            if (Data->TryGetBoolField(TEXT("mesh_sun_disc"),bMeshDisc) && bMeshDisc)
            {
                if (!Light->GetAtmosphereSunDiskColorScale().Equals(FLinearColor::Black)) return false;
                UE_LOG(LogSceneDumper,Display,TEXT("Verified suppression of duplicate atmospheric sun disc"));
            }
        }
    }
    TMap<FString,UInstancedStaticMeshComponent*> Loaded, Hidden;
    TMap<FString,ATargetPoint*> Markers;
    for (TActorIterator<AActor> It(World);It;++It)
    {
        if (auto* Mark = Cast<ATargetPoint>(*It)) Markers.Add(Mark->GetActorLabel(),Mark);
        if (auto* C = It->FindComponentByClass<UInstancedStaticMeshComponent>())
        {
            auto& Table = It->ActorHasTag(FName(TEXT("HD2MaskZero"))) ? Hidden : Loaded;
            if (!C->GetStaticMesh() || Table.Contains(C->GetStaticMesh()->GetName())) return false;
            Table.Add(C->GetStaticMesh()->GetName(),C);
        }
    }
    const FJson* LocalWater;
    if (Data->TryGetObjectField(TEXT("local_water_material"),LocalWater))
    {
        if (Data->HasField(TEXT("water"))) return false;
        for (TActorIterator<AStaticMeshActor> It(World);It;++It)
            if (It->ActorHasTag(FName(TEXT("HD2Water")))) return false;
        auto* Pond = Loaded.FindRef((*LocalWater)->GetStringField(TEXT("asset")));
        auto* Mat = Pond ? Pond->GetMaterial(0) : nullptr;
        if (!Mat || Mat->GetName()!=TEXT("M_WaterPreview") ||
            !Mat->GetMaterial()->GetShadingModels().HasShadingModel(MSM_SingleLayerWater)) return false;
        UE_LOG(LogSceneDumper,Display,TEXT("Verified pond material without a global water plane"));
    }
    const TArray<TSharedPtr<FJsonValue>>* Stamps;
    if (Data->TryGetArrayField(TEXT("stamps"),Stamps))
    {
        if (Markers.Num()!=Stamps->Num()) return false;
        for (const auto& Item : *Stamps)
        {
            const auto& Stamp = Item->AsObject();
            auto* Mark = Markers.FindRef(Stamp->GetStringField(TEXT("label")));
            const auto& Values = Stamp->GetArrayField(TEXT("pose"));
            if (!Mark || !Mark->ActorHasTag(*Stamp->GetStringField(TEXT("hash"))) || Values.Num()!=16)
                return false;
            FMatrix Expected;
            for (int i=0;i<16;++i) Expected.M[i/4][i%4] = Values[i]->AsNumber();
            if (!Mark->GetTransform().ToMatrixWithScale().Equals(Expected,1e-4)) return false;
        }
        UE_LOG(LogSceneDumper,Display,TEXT("Verified %d stamp origins"),Markers.Num());
    }
    int32 HiddenCount = 0;
    int64 Vertices=0, Triangles=0;
    for (const auto& Item : Data->GetArrayField(TEXT("assets")))
    {
        const auto& Asset = Item->AsObject();
        const auto Key = Asset->GetStringField(TEXT("key"));
        auto* Visible = Loaded.FindRef(Key);
        auto* Disabled = Hidden.FindRef(Key);
        auto* C = Visible ? Visible : Disabled;
        TArray<uint8> Bytes;
        TBitArray<> Mask;
        int32 NumHidden;
        if (!C || !FFileHelper::LoadFileToArray(Bytes,*Asset->GetStringField(TEXT("instances"))) ||
            !Bytes.Num() || Bytes.Num()%64 || !MaskedRows(Asset,Bytes.Num()/64,Mask,NumHidden) ||
            (Visible ? Visible->GetInstanceCount() : 0)!=Bytes.Num()/64-NumHidden ||
            (Disabled ? Disabled->GetInstanceCount() : 0)!=NumHidden ||
            (Disabled && (Disabled->GetVisibleFlag() || !Disabled->bHiddenInGame ||
             Disabled->GetStaticMesh()!=C->GetStaticMesh()))) return false;
        const FJson* Cull;
        if (Asset->TryGetObjectField(TEXT("scatter_cull"),Cull))
        {
            for (auto* Group : {Visible,Disabled})
            {
                if (!Group) continue;
                int32 Start, End;
                Group->GetCullDistances(Start,End);
                if (Start!=(*Cull)->GetIntegerField(TEXT("start_cm")) ||
                    End!=(*Cull)->GetIntegerField(TEXT("end_cm"))) return false;
            }
        }
        if (!VerifyMesh(C->GetStaticMesh(),Asset,Vertices,Triangles))
        {
            UE_LOG(LogSceneDumper,Error,TEXT("Mesh source mismatch for %s"),*C->GetStaticMesh()->GetName());
            return false;
        }
        bool bHelper = false;
        Asset->TryGetBoolField(TEXT("helper"), bHelper);
        if (Visible && Visible->GetVisibleFlag() == bHelper) return false;
        const auto& Slots = Asset->GetArrayField(TEXT("materials"));
        if (Slots.Num()!=C->GetNumMaterials()) return false;
        for (int i=0;i<Slots.Num();++i)
        {
            auto* Mat = C->GetMaterial(i);
            if (!Mat || Mat->GetName()!=Slots[i]->AsObject()->GetStringField(TEXT("key")) || (Disabled && Disabled->GetMaterial(i)!=Mat))
                return false;
            const FJson& Slot = Slots[i]->AsObject();
            const FJson* Ring;
            if (Slot->TryGetObjectField(TEXT("planet_ring"),Ring))
            {
                auto* Surface = Mat->GetMaterial();
                auto* Ed = Surface->GetEditorOnlyData();
                auto* Expr = Cast<UMaterialExpressionCustom>(Ed->EmissiveColor.Expression);
                auto* LUT = Cast<UMaterialExpressionTextureSample>(Ed->Opacity.Expression);
                if (Surface->BlendMode!=BLEND_Translucent || !Expr || Expr->Inputs.Num()!=10 ||
                    !LUT || !LUT->Texture || LUT->Texture->SRGB || Ed->Opacity.OutputIndex!=4) return false;
                auto* Factor = Cast<UMaterialExpressionConstant>(Expr->Inputs[2].Input.Expression);
                double Expected = 1.;
                (*Ring)->TryGetNumberField(TEXT("radiance_scale"),Expected);
                if (!Factor || !FMath::IsNearlyEqual(Factor->R,float(Expected),1.e-6f)) return false;
            }
            const FJson* Rock = nullptr;
            const bool bRockGraph = Slot->HasField(TEXT("weathering_info")) &&
                Slot->TryGetObjectField(TEXT("rock"),Rock) &&
                ((*Rock)->HasField(TEXT("cover")) || (*Rock)->HasField(TEXT("dirt")));
            if (bRockGraph || Slot->HasField(TEXT("weathering")) || Slot->HasField(TEXT("special_weathering")))
            {
                // A material key alone also matches a job imported by an old
                // commandlet which silently skipped its new surface fields.
                bool bControl = false;
                for (UMaterialExpression* E : Mat->GetMaterial()->GetExpressions())
                {
                    auto* P = Cast<UMaterialExpressionScalarParameter>(E);
                    if (P && P->ParameterName==TEXT("WXDebug")) { bControl = true; break; }
                }
                if (!bControl)
                {
                    UE_LOG(LogSceneDumper,Error,TEXT("Missing weathering graph on %s"),*Mat->GetName());
                    return false;
                }
            }
        }
        int32 NextVisible=0, NextHidden=0;
        for (int i=0;i<Bytes.Num()/64;++i)
        {
            C = Mask[i] ? Disabled : Visible;
            int32 Row = Mask[i] ? NextHidden++ : NextVisible++;
            FMatrix44f Expected;
            FMemory::Memcpy(&Expected,Bytes.GetData()+i*64,64);
            const FMatrix Actual = C->PerInstanceSMData[Row].Transform *
                C->GetComponentTransform().ToMatrixWithScale();
            if (!Actual.Equals(FMatrix(Expected),0.00001))
            {
                UE_LOG(LogSceneDumper,Error,TEXT("Transform mismatch: %s[%d]"),*C->GetName(),i);
                return false;
            }
        }
        Count+=NextHidden+NextVisible;
        HiddenCount+=NextHidden;
        Loaded.Remove(Key);
        Hidden.Remove(Key);
    }
    if (Loaded.Num() || Hidden.Num()) return false;
    UE_LOG(LogSceneDumper,Display,TEXT("Verified %d masked placements and their source indices"),HiddenCount);
    UE_LOG(LogSceneDumper,Display,TEXT("Verified %lld source vertices, normals and UVs, %lld triangles and slots"),
        Vertices,Triangles);
    const TArray<TSharedPtr<FJsonValue>>* Decals;
    if (Data->TryGetArrayField(TEXT("decals"),Decals))
    {
        TMap<FString,ADecalActor*> Actors;
        for (TActorIterator<ADecalActor> It(World);It;++It) Actors.Add(It->GetActorLabel(),*It);
        if (Actors.Num()!=Decals->Num())
        {
            UE_LOG(LogSceneDumper,Error,TEXT("Loaded %d decal labels, expected %d"),Actors.Num(),Decals->Num());
            return false;
        }
        bool bValidDecals = true;
        for (const auto& V : *Decals)
        {
            const auto& Row = V->AsObject();
            auto* A = Actors.FindRef(Row->GetStringField(TEXT("label")));
            if (Row->GetArrayField(TEXT("pose")).Num()!=16) return false;
            if (!A || !A->ActorHasTag(*Row->GetStringField(TEXT("hash"))) ||
                !A->GetTransform().ToMatrixWithScale().Equals(DecalPose(Row),1.e-4) ||
                !A->GetDecal()->DecalSize.Equals(FVector(50.)))
            {
                UE_LOG(LogSceneDumper,Error,TEXT("Decal transform or metadata mismatch %s. Expected %s, got %s"),
                    *Row->GetStringField(TEXT("label")), *DecalPose(Row).ToString(),
                    A ? *A->GetTransform().ToMatrixWithScale().ToString() : TEXT("missing"));
                bValidDecals = false;
                continue;
            }
            auto* Mat = A->GetDecal()->GetDecalMaterial();
            if (!Mat || Mat->GetName()!=Row->GetObjectField(TEXT("material"))->GetStringField(TEXT("key"))
                || Mat->GetMaterial()->MaterialDomain!=MD_DeferredDecal)
            {
                UE_LOG(LogSceneDumper,Error,TEXT("Decal material mismatch %s"),*A->GetActorLabel());
                bValidDecals = false;
            }
        }
        if (!bValidDecals) return false;
        UE_LOG(LogSceneDumper,Display,TEXT("Verified %d projected decals"),Actors.Num());
    }
    const FJson* Ground;
    if (Data->TryGetObjectField(TEXT("terrain"),Ground))
    {
        TActorIterator<ALandscape> It(World);
        if (!It || !It->GetLandscapeInfo() || !It->LandscapeMaterial) return false;
        const int W = (*Ground)->GetIntegerField(TEXT("width"));
        const int H = (*Ground)->GetIntegerField(TEXT("height"));
        if (!It->GetActorScale3D().Equals(FVector(204800./(W-1),204800./(H-1),12800000./65535.),1e-4)
            || !It->GetActorLocation().Equals(FVector(-102400,-102400,50000./65535.),1e-4))
            return false;
        TArray<uint8> Raw;
        if (!FFileHelper::LoadFileToArray(Raw,*(*Ground)->GetStringField(TEXT("height_file"))) ||
            Raw.Num()!=W*H*2) return false;
        FLandscapeEditDataInterface Edit(It->GetLandscapeInfo());
        TArray<uint16> Actual;
        Actual.SetNumZeroed(W*H);
        Edit.GetHeightDataFast(0,0,W-1,H-1,Actual.GetData(),W);
        if (FMemory::Memcmp(Actual.GetData(),Raw.GetData(),Raw.Num())) return false;
        // Compare every saved weight texture to the original channel bytes,
        // including alpha. The padding of the Landscape does not enter these maps.
        UMaterial* Material = It->LandscapeMaterial->GetMaterial();
        if (!Material) return false;
        TMap<FString,UTexture2D*> Bound;
        TMap<FString,UTexture2DArray*> SavedArrays;
        for (UMaterialExpression* Expr : Material->GetExpressions())
        {
            if (auto* S = Cast<UMaterialExpressionTextureBase>(Expr))
            {
                if (auto* Array = Cast<UTexture2DArray>(S->Texture))
                {
                    SavedArrays.Add(Array->GetName(),Array);
                    continue;
                }
                UTexture2D* Tex = Cast<UTexture2D>(S->Texture);
                if (!Tex) return false;
                Bound.Add(Tex->GetName(),Tex);
            }
        }
        FGroundArrays Arrays;
        if (!Arrays.Load(*Ground,FString(),&SavedArrays)) return false;
        TSet<FString> Checked, UsedSlices;
        for (const auto& Item : (*Ground)->GetArrayField(TEXT("layers")))
        {
            const auto& Layer = Item->AsObject();
            for (auto Field : {TEXT("weight"),TEXT("albedo"),TEXT("nar"),TEXT("displacement")})
            {
                FString File;
                if (!Layer->TryGetStringField(Field,File)) continue;
                bool bWeight = FCString::Strcmp(Field,TEXT("weight"))==0;
                if (!bWeight && !SavedArrays.IsEmpty())
                {
                    const FString Ref = FGroundArrays::Key(Field,File);
                    if (!Arrays.Slices.Contains(Ref)) return false;
                    UsedSlices.Add(Ref);
                    continue;
                }
                auto Type = bWeight ? SAMPLERTYPE_LinearColor :
                    (FCString::Strcmp(Field,TEXT("albedo"))==0 ? SAMPLERTYPE_Color : SAMPLERTYPE_Masks);
                const FString Key = FString::Printf(TEXT("T_%d_%s"),int(Type),*FPaths::GetBaseFilename(File));
                auto* Tex = Bound.FindRef(Key);
                if (!Tex) return false;
                if (bWeight && !Checked.Contains(Key))
                {
                    FImage Image;
                    TArray64<uint8> Pixels;
                    if (!FImageUtils::LoadImage(*File,Image) || !Tex->Source.GetMipData(Pixels,0)) return false;
                    Image.ChangeFormat(ERawImageFormat::BGRA8,Image.GammaSpace);
                    if (Tex->SRGB || Image.SizeX!=Tex->Source.GetSizeX() || Image.SizeY!=Tex->Source.GetSizeY()
                        || Image.RawData!=Pixels) return false;
                    Checked.Add(Key);
                }
            }
        }
        if (UsedSlices.Num()!=Arrays.Slices.Num()) return false;
        UE_LOG(LogSceneDumper,Display,TEXT("Verified %d weight maps and %d ground resources including %d arrays, %d source slices"),
            Checked.Num(),Bound.Num()+SavedArrays.Num(),SavedArrays.Num(),UsedSlices.Num());
    }
    return true;
}
}

UImportSceneCommandlet::UImportSceneCommandlet()
{
    IsClient = false;
    IsEditor = true;
    IsServer = false;
    LogToConsole = true;
}

int32 UImportSceneCommandlet::Main(const FString& Params)
{
    using namespace SceneDump;
    FString Job, Text;
    FJson Data;
    if (!FParse::Value(*Params,TEXT("Job="),Job) || !FFileHelper::LoadFileToString(Text,*Job) ||
        !FJsonSerializer::Deserialize(TJsonReaderFactory<>::Create(Text),Data)) return 1;
    const FString Folder = Data->GetStringField(TEXT("folder"));
    if (!Folder.StartsWith(TEXT("/Game/Captures/")) || Folder.Contains(TEXT("..")) ||
        !FPackageName::IsValidLongPackageName(Folder)) return 2;
    const FString Map = Folder / TEXT("Scene");
    const FString Path = FPackageName::LongPackageNameToFilename(Map,FPackageName::GetMapPackageExtension());
    if (FParse::Param(*Params,TEXT("ApplyReference")))
    {
        const FJson* Colors;
        if (!Data->TryGetObjectField(TEXT("sky_colors"),Colors) ||
            !(*Colors)->HasField(TEXT("baseline_gain")) || !(*Colors)->HasField(TEXT("highlight_gain")) ||
            !FPaths::FileExists(Path)) return 15;
        UWorld* Loaded = UEditorLoadingAndSavingUtils::LoadMap(Path);
        if (!Loaded) return 15;
        TActorIterator<APostProcessVolume> Vol(Loaded);
        const auto Before = LinearRGB(*Colors,TEXT("baseline_gain"));
        const auto After = LinearRGB(*Colors,TEXT("gain"));
        const auto High = LinearRGB(*Colors,TEXT("highlight_gain"));
        if (!Vol || !Vol->Settings.bOverride_ColorGain ||
            !Vol->Settings.ColorGain.Equals(FVector4(Before.R,Before.G,Before.B,1.),1.e-5) ||
            High.GetMin()<.5f || High.GetMax()>2.f || !FMath::IsFinite(High.R+High.G+High.B) ||
            After.GetMin()<.25f || After.GetMax()>3.f || !FMath::IsFinite(After.R+After.G+After.B)) return 15;
        FReferenceBand Band;
        if (!Band.Read(**Colors)) return 15;
        SetReferenceGrade(Vol->Settings,FVector4(After.R,After.G,After.B,1.),FVector4(High.R,High.G,High.B,1.),Band);
        if (!VerifyEnvironment(Loaded,Data)) return 15;
        Loaded->MarkPackageDirty();
        if (!UEditorLoadingAndSavingUtils::SaveMap(Loaded,Map)) return 15;
        UE_LOG(LogSceneDumper,Display,TEXT("Saved validated F9 reference gain"));
        return 0;
    }
    if (FParse::Param(*Params,TEXT("Verify")))
    {
        int32 Count=0;
        if (!Verify(UEditorLoadingAndSavingUtils::LoadMap(Path),Data,Count)) return 10;
        UE_LOG(LogSceneDumper,Display,TEXT("Verified %d placements and source heights"),Count);
        return 0;
    }
    if (FPaths::FileExists(Path)) return 3;
    UWorld* World = UEditorLoadingAndSavingUtils::NewBlankMap(false);
    if (!World) return 4;
    FBuilder Builder{Folder,World,{},{}};
    const FJson* Ground;
    if (Data->TryGetObjectField(TEXT("terrain"),Ground) && !Builder.Terrain(*Ground)) return 5;
    const FJson* Water;
    if (Data->TryGetObjectField(TEXT("water"),Water) && !Builder.Water(*Water)) return 12;
    if (Data->TryGetObjectField(TEXT("local_water_material"),Water) &&
        (Data->HasField(TEXT("water")) || !Builder.WaterMaterial(*Water))) return 12;
    for (const auto& Entry : Data->GetArrayField(TEXT("assets")))
    {
        UE_LOG(LogSceneDumper,Display,TEXT("Building %s"),*Entry->AsObject()->GetStringField(TEXT("key")));
        if (!Builder.Place(Entry->AsObject())) return 6;
    }
    const TArray<TSharedPtr<FJsonValue>>* Decals;
    if (Data->TryGetArrayField(TEXT("decals"),Decals))
        for (const auto& V : *Decals) if (!Builder.PlaceDecal(V->AsObject())) return 11;
    const TArray<TSharedPtr<FJsonValue>>* Stamps;
    if (Data->TryGetArrayField(TEXT("stamps"),Stamps))
    {
        for (const auto& Entry : *Stamps)
        {
            const auto& Stamp = Entry->AsObject();
            const auto& Values = Stamp->GetArrayField(TEXT("pose"));
            if (Values.Num()!=16) return 8;
            FMatrix Pose;
            for (int i=0;i<16;++i) Pose.M[i/4][i%4] = Values[i]->AsNumber();
            auto* Mark = World->SpawnActor<ATargetPoint>();
            Mark->SetActorTransform(FTransform(Pose));
            Mark->SetActorLabel(Stamp->GetStringField(TEXT("label")));
            Mark->Tags.Add(FName(*Stamp->GetStringField(TEXT("hash"))));
            Mark->SetFolderPath(TEXT("Stamp origins"));
            if (Mark->GetRootComponent()) Mark->GetRootComponent()->SetVisibility(false,true);
            Mark->SetIsTemporarilyHiddenInEditor(true);
        }
    }
    // A moon or a fallback light can illuminate a scene with the star below the horizon.
    FVector Ray;
    const bool bSunPose = SunDirection(Data,Ray);
    auto* Sun = World->SpawnActor<ADirectionalLight>(FVector(0,0,20000),
        bSunPose ? Ray.Rotation() : FRotator(-47,-32,0));
    Sun->SetActorLabel(bSunPose ? TEXT("Mission key light") : TEXT("Preview Sun"));
    Sun->GetLightComponent()->SetMobility(EComponentMobility::Movable);
    Sun->SetActorRotation(bSunPose ? Ray.Rotation() : FRotator(-47,-32,0));
    Sun->GetLightComponent()->SetIntensity(4.f);
    if (Data->HasField(TEXT("sun_rgb")))
        Sun->GetLightComponent()->SetLightColor(LinearRGB(Data,TEXT("sun_rgb")),true);
    double Angle;
    if (Data->TryGetNumberField(TEXT("sun_angle"),Angle))
        CastChecked<UDirectionalLightComponent>(Sun->GetLightComponent())->SetLightSourceAngle(Angle);
    bool bMeshDisc = false, bSuppress = false;
    if ((Data->TryGetBoolField(TEXT("mesh_sun_disc"),bMeshDisc) && bMeshDisc) ||
        (Data->TryGetBoolField(TEXT("suppress_sun_disc"),bSuppress) && bSuppress))
        CastChecked<UDirectionalLightComponent>(Sun->GetLightComponent())->SetAtmosphereSunDiskColorScale(FLinearColor::Black);
    auto* Sky = World->SpawnActor<ASkyLight>();
    Sky->SetActorLabel(TEXT("Preview Sky"));
    Sky->GetLightComponent()->SetMobility(EComponentMobility::Movable);
    const FJson* Colors;
    if (Data->TryGetObjectField(TEXT("sky_colors"),Colors))
    {
        Sky->SetActorLabel(TEXT("Mission ambient tint (preview)"));
        Sky->GetLightComponent()->SetLightColor(LinearRGB(*Colors,TEXT("diffuse")));
        Sky->GetLightComponent()->SetIntensity((*Colors)->GetNumberField(TEXT("sky_intensity")));
        Sun->GetLightComponent()->SetIntensity((*Colors)->GetNumberField(TEXT("sun_intensity")));
        Sky->GetLightComponent()->SetRealTimeCapture(true);
    }
    BuildEnvironment(World,Data);
    if (!BuildClouds(World,Data) || !MissionLights(World,Data,false) || !GroundMist(World,Data,false)) return 14;
    const TArray<TSharedPtr<FJsonValue>>* Camera;
    if (Data->TryGetArrayField(TEXT("camera"),Camera) && Camera->Num()==6)
    {
        const auto& C = *Camera;
        auto* CameraActor = World->SpawnActor<ACameraActor>(
            FVector(C[0]->AsNumber(),C[1]->AsNumber(),C[2]->AsNumber()),
            FRotator(C[3]->AsNumber(),C[4]->AsNumber(),C[5]->AsNumber()));
        CameraActor->SetActorLabel(TEXT("Captured view"));
        double FOV;
        if (Data->TryGetNumberField(TEXT("horizontal_fov"),FOV))
        {
            CameraActor->GetCameraComponent()->SetAspectRatio(Data->GetNumberField(TEXT("aspect_ratio")));
            CameraActor->GetCameraComponent()->SetFieldOfView(FOV);
        }
    }
    FAssetCompilingManager::Get().FinishAllCompilation();
    if (World->EditorViews.IsValidIndex(LVT_Perspective))
    {
        World->EditorViews[LVT_Perspective] = FLevelViewportInfo(
            FVector(-28500,-32500,26000),FRotator(-26,48,0),DEFAULT_ORTHOZOOM);
    }
    if (!UEditorLoadingAndSavingUtils::SaveMap(World,Map)) return 7;
    UE_LOG(LogSceneDumper,Display,TEXT("Saved %s with %d placements"),*Path,Builder.Instances);
    return 0;
}
