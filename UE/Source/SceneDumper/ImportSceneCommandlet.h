#pragma once
#include "CoreMinimal.h"
#include "Commandlets/Commandlet.h"
#include "ImportSceneCommandlet.generated.h"

UCLASS()
class UImportSceneCommandlet final : public UCommandlet
{
    GENERATED_BODY()
public:
    UImportSceneCommandlet();
    virtual int32 Main(const FString& Params) override;
};
