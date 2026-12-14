#pragma once

#include "Components/PointLightComponent.h"
#include "Components/SpotLightComponent.h"
#include "Engine/PointLight.h"
#include "Engine/SpotLight.h"
#include "EngineUtils.h"
#include "Json.h"

namespace SceneDump
{
// These are estimates from authored light slots at live F9 transforms.
// Keep them editable as a group. Hundreds of shadowed local lights would
// overwhelm the editor, and the capture has no per-light shadow visibility.
static bool MissionLights(UWorld* World, const TSharedPtr<FJsonObject>& Data, bool bVerify)
{
    const TArray<TSharedPtr<FJsonValue>>* Lights;
    if (!Data->TryGetArrayField(TEXT("local_lights"),Lights)) return true;
    const FName Tag(TEXT("HD2LocalLight"));
    TMap<FString,ALight*> Loaded;
    if (bVerify)
    {
        for (TActorIterator<ALight> It(World); It; ++It)
        {
            if (!It->ActorHasTag(Tag)) continue;
            if (Loaded.Contains(It->GetActorLabel())) return false;
            Loaded.Add(It->GetActorLabel(),*It);
        }
        if (Loaded.Num()!=Lights->Num()) return false;
    }
    for (const auto& Item : *Lights)
    {
        const auto& Row = Item->AsObject();
        auto Vector = [&](const TCHAR* Field)
        {
            const auto& Values = Row->GetArrayField(Field);
            return FVector(Values[0]->AsNumber(),Values[1]->AsNumber(),Values[2]->AsNumber());
        };
        const FVector Pos = Vector(TEXT("location"));
        const FVector Axis = Vector(TEXT("direction"));
        const FLinearColor Color(Vector(TEXT("color")));
        const float Power = Row->GetNumberField(TEXT("candela"));
        const float Radius = Row->GetNumberField(TEXT("range_cm"));
        const bool bSpot = Row->GetStringField(TEXT("type"))==TEXT("spot");
        const float Cone = Row->GetNumberField(TEXT("outer_angle"));
        const FString Label = FString::Printf(TEXT("Fixture_%u_%d"),uint32(Row->GetNumberField(TEXT("unit"))),
            Row->GetIntegerField(TEXT("index")));
        if (!Axis.IsNormalized() || Pos.ContainsNaN() || !(Power>0.f && Radius>0.f)) return false;
        if (bVerify)
        {
            ALight* Actor = Loaded.FindRef(Label);
            if (!Actor || !Actor->GetActorLocation().Equals(Pos,.001) ||
                !Actor->GetActorForwardVector().Equals(Axis,1.e-5)) return false;
            auto* C = Cast<UPointLightComponent>(Actor->GetLightComponent());
            auto* Spot = Cast<USpotLightComponent>(C);
            if (!C || (Spot!=nullptr)!=bSpot || C->Mobility!=EComponentMobility::Movable ||
                C->CastShadows || C->IntensityUnits!=ELightUnits::Candelas || !C->bUseInverseSquaredFalloff ||
                C->Intensity!=Power || C->AttenuationRadius!=Radius || C->LightColor!=Color.ToFColor(true) ||
                C->VolumetricScatteringIntensity!=0.f || C->IndirectLightingIntensity!=0.f ||
                (Spot && (Spot->OuterConeAngle!=Cone || Spot->InnerConeAngle!=0.f))) return false;
            Loaded.Remove(Label);
            continue;
        }
        ALight* Actor = bSpot ? static_cast<ALight*>(World->SpawnActor<ASpotLight>(Pos,Axis.Rotation()))
                              : static_cast<ALight*>(World->SpawnActor<APointLight>(Pos,Axis.Rotation()));
        Actor->SetActorLabel(Label);
        Actor->SetFolderPath(TEXT("Mission lights"));
        Actor->Tags.Add(Tag);
        auto* C = CastChecked<UPointLightComponent>(Actor->GetLightComponent());
        C->SetMobility(EComponentMobility::Movable);
        Actor->SetActorLocationAndRotation(Pos,Axis.Rotation());
        C->SetCastShadows(false);
        C->SetIndirectLightingIntensity(0.f);
        C->SetVolumetricScatteringIntensity(0.f);
        C->SetUseInverseSquaredFalloff(true);
        C->SetIntensityUnits(ELightUnits::Candelas);
        C->SetLightColor(Color,true);
        C->SetIntensity(Power);
        C->SetAttenuationRadius(Radius);
        if (auto* Spot = Cast<USpotLightComponent>(C))
        {
            Spot->SetInnerConeAngle(0.f);
            Spot->SetOuterConeAngle(Cone);
        }
    }
    if (bVerify) UE_LOG(LogTemp,Display,TEXT("Verified %d local fixture positions, directions, colors, powers and cones"), Lights->Num());
    return Loaded.IsEmpty();
}
}
