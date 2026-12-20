#include "Modules/ModuleManager.h"
#include "AssetCompilingManager.h"
#include "Containers/Ticker.h"
#include "Editor.h"
#include "Engine/World.h"
#include "Engine/PostProcessVolume.h"
#include "EngineUtils.h"
#include "Components/InstancedStaticMeshComponent.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "ImageUtils.h"
#include "LevelEditorViewport.h"
#include "ShaderCompiler.h"
#include "UnrealClient.h"
#include "ReferenceGrade.h"

// Opt-in validation only. Open the saved level in a separate offscreen editor,
// wait for the actual perspective viewport, then capture it without saving edits.
class FSceneDumperModule : public FDefaultGameModuleImpl
{
    FTSTicker::FDelegateHandle Ticker;
    FString Probe;
    int32 Ready = 0;

    // Only used by the unattended preview process. Instance overrides are
    // transient and do not touch the imported materials or saved packages.
    static void MeshWeathering(UWorld* World, const FString& Mode)
    {
        TMap<UMaterialInterface*,UMaterialInstanceDynamic*> Overrides;
        for (TActorIterator<AActor> It(World); It; ++It)
        {
            auto* Mesh = It->FindComponentByClass<UInstancedStaticMeshComponent>();
            if (!Mesh) continue;
            for (int32 Index=0; Index<Mesh->GetNumMaterials(); ++Index)
            {
                auto* Base = Mesh->GetMaterial(Index);
                float Dummy;
                if (!Base || !Base->GetScalarParameterValue(FMaterialParameterInfo(TEXT("WXDebug")),Dummy))
                    continue;
                auto*& D = Overrides.FindOrAdd(Base);
                if (!D)
                {
                    D = UMaterialInstanceDynamic::Create(Base,World);
                    if (Mode==TEXT("NoCover") || Mode==TEXT("Off")) D->SetScalarParameterValue(TEXT("WXCover"),0);
                    if (Mode==TEXT("NoDirt") || Mode==TEXT("Off")) D->SetScalarParameterValue(TEXT("WXDirt"),0);
                    if (Mode==TEXT("NoZone")) D->SetScalarParameterValue(TEXT("WXZone"),0);
                    if (Mode==TEXT("CoverMask")) D->SetScalarParameterValue(TEXT("WXDebug"),1);
                    if (Mode==TEXT("DirtMask")) D->SetScalarParameterValue(TEXT("WXDebug"),2);
                }
                Mesh->SetMaterial(Index,D);
            }
        }
        UE_LOG(LogTemp,Display,TEXT("Mesh weathering %s on %d materials"),*Mode,Overrides.Num());
    }

    bool Capture(float)
    {
        if (!GEditor || !GEditor->GetEditorWorldContext().World()) return true;
        auto* World = GEditor->GetEditorWorldContext().World();
        if (!World->GetPackage()->GetName().StartsWith(TEXT("/Game/Captures/"))) return true;
        auto Remaining = FAssetCompilingManager::Get().GetNumRemainingAssets();
        if (GShaderCompilingManager) Remaining += GShaderCompilingManager->GetNumRemainingJobs();
        if (Remaining>0)
        {
            UE_LOG(LogTemp,Display,TEXT("Scene preview waiting on %d jobs"),Remaining);
            return true;
        }
        for (auto* View : GEditor->GetLevelViewportClients())
        {
            if (!View || !View->IsPerspective() || !View->Viewport) continue;
            auto* VP = View->Viewport;
            auto Size = VP->GetSizeXY();
            if (Size.X<100 || Size.Y<100) continue;
            // Use the largest centered rectangle with the archived back-buffer
            // ratio. Account for editor panels before computing horizontal FOV.
            auto Frame = Size;
            double Aspect;
            if (FParse::Value(FCommandLine::Get(),TEXT("PreviewAspect="),Aspect) && Aspect>.25 && Aspect<8)
            {
                Frame.X = FMath::Min(Size.X,FMath::RoundToInt(Size.Y*Aspect));
                Frame.Y = FMath::Min(Size.Y,FMath::RoundToInt(Size.X/Aspect));
            }
            if (Ready++==0)
            {
                FVector Position(-28500,-32500,26000);
                FRotator Rotation(-26,48,0);
                FParse::Value(FCommandLine::Get(),TEXT("ViewX="),Position.X);
                FParse::Value(FCommandLine::Get(),TEXT("ViewY="),Position.Y);
                FParse::Value(FCommandLine::Get(),TEXT("ViewZ="),Position.Z);
                FParse::Value(FCommandLine::Get(),TEXT("ViewYaw="),Rotation.Yaw);
                FParse::Value(FCommandLine::Get(),TEXT("ViewPitch="),Rotation.Pitch);
                FParse::Value(FCommandLine::Get(),TEXT("ViewRoll="),Rotation.Roll);
                View->SetViewLocation(Position);
                View->SetViewRotation(Rotation);
                View->SetGameView(true);
                View->ViewFOV = 68;
                double Vertical;
                if (FParse::Value(FCommandLine::Get(),TEXT("VerticalFOV="),Vertical) && Vertical>0 && Vertical<175)
                    View->ViewFOV = FMath::RadiansToDegrees(2.*FMath::Atan(
                        FMath::Tan(FMath::DegreesToRadians(Vertical*0.5)) * double(Size.X)/Frame.Y));
                // Compare materials and geometry without inheriting different
                // mission sun positions. This never changes the saved map.
                const bool bUnlit = FParse::Param(FCommandLine::Get(),TEXT("ScenePreviewUnlit"));
                View->SetViewMode(bUnlit ? VMI_Unlit : VMI_Lit);
                if (bUnlit)
                {
                    View->EngineShowFlags.SetCloud(false);
                    UE_LOG(LogTemp,Display,TEXT("Diagnostic unlit view"));
                }
                // A color trial is evaluated transiently in the saved camera.
                // This offscreen process never writes the map.
                if (!Probe.IsEmpty())
                {
                    TActorIterator<APostProcessVolume> V(World);
                    if (!V || !V->Settings.bOverride_ColorGain || bUnlit)
                    {
                        FPlatformMisc::RequestExitWithStatus(false,14);
                        return false;
                    }
                    auto Gain = V->Settings.ColorGain;
                    FVector4 High(1.,1.,1.,1.);
                    SceneDump::FReferenceBand Band;
                    FParse::Value(FCommandLine::Get(),TEXT("ProbeStart="),Band.Start);
                    FParse::Value(FCommandLine::Get(),TEXT("ProbeEnd="),Band.End);
                    if (FParse::Value(FCommandLine::Get(),TEXT("ProbeGainR="),Gain.X) &&
                        FParse::Value(FCommandLine::Get(),TEXT("ProbeGainG="),Gain.Y) &&
                        FParse::Value(FCommandLine::Get(),TEXT("ProbeGainB="),Gain.Z) &&
                        FParse::Value(FCommandLine::Get(),TEXT("ProbeHighR="),High.X) &&
                        FParse::Value(FCommandLine::Get(),TEXT("ProbeHighG="),High.Y) &&
                        FParse::Value(FCommandLine::Get(),TEXT("ProbeHighB="),High.Z) && Band.Valid())
                        SceneDump::SetReferenceGrade(V->Settings,Gain,High,Band);
                    UE_LOG(LogTemp,Display,TEXT("Alignment probe gain %.6f %.6f %.6f"),Gain.X,Gain.Y,Gain.Z);
                }
                if (FParse::Param(FCommandLine::Get(),TEXT("ScenePreviewNoFog")))
                {
                    View->EngineShowFlags.SetFog(false);
                    UE_LOG(LogTemp,Display,TEXT("Diagnostic view without height fog"));
                }
                FString Mode, Buffer;
                if (FParse::Value(FCommandLine::Get(),TEXT("MeshWeathering="),Mode))
                {
                    MeshWeathering(World,Mode);
                    if (Mode==TEXT("CoverMask") || Mode==TEXT("DirtMask")) Buffer = TEXT("BaseColor");
                }
                if (Buffer.IsEmpty()) FParse::Value(FCommandLine::Get(),TEXT("SceneBuffer="),Buffer);
                // Ground mist is a post-process material, independent of the
                // engine's exponential fog show flag. Exclude it from diagnostics.
                if (bUnlit || !Buffer.IsEmpty() || FParse::Param(FCommandLine::Get(),TEXT("ScenePreviewNoFog")))
                    for (TActorIterator<APostProcessVolume> V(World); V; ++V)
                        V->Settings.WeightedBlendables.Array.RemoveAll([](const FWeightedBlendable& B){
                            return B.Object && B.Object->GetName()==TEXT("M_MissionGroundMist");
                        });
                if (Buffer==TEXT("BaseColor") || Buffer==TEXT("WorldNormal")
                    || Buffer==TEXT("Roughness") || Buffer==TEXT("MaterialAO"))
                {
                    View->ChangeBufferVisualizationMode(FName(*Buffer));
                    UE_LOG(LogTemp,Display,TEXT("Diagnostic buffer %s"),*Buffer);
                }
            }
            View->Invalidate();
            if (Ready<8) return true;
            VP->Draw(false);
            TArray<FColor> Pixels;
            bool bOK = VP->ReadPixels(Pixels) && Pixels.Num()==Size.X*Size.Y;
            if (bOK && Frame!=Size)
            {
                const auto Offset = (Size-Frame)/2;
                for (int32 y=0;y<Frame.Y;++y)
                    FMemory::Memmove(Pixels.GetData()+y*Frame.X,
                        Pixels.GetData()+(y+Offset.Y)*Size.X+Offset.X,Frame.X*sizeof(FColor));
                Pixels.SetNum(Frame.X*Frame.Y);
            }
            int32 NonBlack=0;
            for (auto& P : Pixels)
            {
                P.A=255;
                NonBlack += P.R>4 || P.G>4 || P.B>4;
            }
            const FString File = FPaths::ProjectSavedDir() / (Probe.IsEmpty() ? FString(TEXT("ScenePreview.png"))
                : FString::Printf(TEXT("Alignment_%s.png"),*Probe));
            bOK = bOK && NonBlack>Pixels.Num()/100 &&
                FImageUtils::SaveImageByExtension(*File,FImageView(Pixels.GetData(),Frame.X,Frame.Y));
            UE_LOG(LogTemp,Display,TEXT("Scene viewport %d x %d, frame %d x %d, nonblack %d, saved %d"),
                Size.X,Size.Y,Frame.X,Frame.Y,NonBlack,bOK);
            FPlatformMisc::RequestExitWithStatus(false,bOK?0:13);
            return false;
        }
        return true;
    }
public:
    virtual void StartupModule() override
    {
        if (GIsEditor && !IsRunningCommandlet() && FParse::Param(FCommandLine::Get(),TEXT("ScenePreview"))
            && FParse::Param(FCommandLine::Get(),TEXT("RenderOffscreen"))
            && FParse::Param(FCommandLine::Get(),TEXT("unattended")))
        {
            FGuid Token;
            if (FParse::Value(FCommandLine::Get(),TEXT("AlignmentProbe="),Probe) &&
                !FGuid::ParseExact(Probe,EGuidFormats::Digits,Token))
            {
                FPlatformMisc::RequestExitWithStatus(false,14);
                return;
            }
            Ticker = FTSTicker::GetCoreTicker().AddTicker(FTickerDelegate::CreateRaw(this,&FSceneDumperModule::Capture),1.f);
        }
    }
    virtual void ShutdownModule() override
    {
        if (Ticker.IsValid()) FTSTicker::GetCoreTicker().RemoveTicker(Ticker);
    }
};

IMPLEMENT_PRIMARY_GAME_MODULE(FSceneDumperModule, SceneDumper, "SceneDumper");
