// Within FBuilder. Keep controls on the imported material so each layer can
// be isolated in an instance without rebuilding the scene or editing HLSL.
void WeatherControls(UMaterial* M, UMaterialExpressionCustom* Expr)
{
    int Y = -740;
    for (const TCHAR* Name : {TEXT("WXCover"),TEXT("WXDirt"),TEXT("WXZone"),TEXT("WXDebug")})
    {
        auto* P = Node<UMaterialExpressionScalarParameter>(M,-2220,Y);
        P->ParameterName = Name;
        P->Group = TEXT("Weathering");
        P->DefaultValue = P->ParameterName == TEXT("WXDebug") ? 0.f : 1.f;
        P->SliderMax = P->ParameterName == TEXT("WXDebug") ? 2.f : 1.f;
        auto& In = Expr->Inputs.AddDefaulted_GetRef();
        In.InputName = Name;
        In.Input.Connect(0,P);
        Y += 160;
    }
}

bool WeatherSurface(UMaterial* M, const FJson& Data)
{
    const FJson* Layer = nullptr;
    if (!Data->TryGetObjectField(TEXT("weathering"),Layer)) return true;
    const FJson& W = *Layer;
    const bool bBark = W->GetStringField(TEXT("kind")) == TEXT("bark");
    const FJson *Dirt = nullptr, *Cover = nullptr;
    const bool bDirt = W->TryGetObjectField(TEXT("dirt"),Dirt);
    const bool bCover = W->TryGetObjectField(TEXT("cover"),Cover);
    if (bBark && (bCover || bDirt)) return false;

    auto* Ed = M->GetEditorOnlyData();
    auto* Expr = Node<UMaterialExpressionCustom>(M,-120,850);
    Expr->Description = bBark ? TEXT("Bark weathering") : TEXT("Environment dirt and upper surface cover");
    Expr->OutputType = CMOT_Float3;
    Expr->Inputs.Reset();
    auto Add = [&](const TCHAR* Name, UMaterialExpression* Value, int Index=0)
    {
        auto& In = Expr->Inputs.AddDefaulted_GetRef();
        In.InputName = Name;
        In.Input.Connect(Index,Value);
    };
    auto Out = [&](const TCHAR* Name, ECustomMaterialOutputType Type)
    {
        auto& O = Expr->AdditionalOutputs.AddDefaulted_GetRef();
        O.OutputName = Name;
        O.OutputType = Type;
    };
    auto Vector = [&](const TCHAR* Name, FLinearColor Value)
    {
        auto* V = Node<UMaterialExpressionConstant3Vector>(M,-1840,200*Expr->Inputs.Num()-900);
        V->Constant = Value;
        Add(Name,V);
    };
    auto Map = [&](const TCHAR* Name, const FString& File, EMaterialSamplerType Type)
    {
        auto* T = Node<UMaterialExpressionTextureObject>(M,-1410,270*Expr->Inputs.Num()-2100);
        T->SamplerType = Type;
        T->Texture = Texture(File,Type);
        if (!T->Texture) return false;
        Add(Name,T);
        return true;
    };
    auto Scalar = [&](const TCHAR* Name,float Value)
    {
        auto* V = Node<UMaterialExpressionConstant>(M,-1220,200*Expr->Inputs.Num());
        V->R = Value;
        Add(Name,V);
    };
    Out(TEXT("WXNormal"), CMOT_Float3);
    Out(TEXT("WXRough"), CMOT_Float1);
    Out(TEXT("WXOcclusion"), CMOT_Float1);
    WeatherControls(M,Expr);
    Add(TEXT("WXBase"),Ed->BaseColor.Expression,Ed->BaseColor.OutputIndex);
    if (Ed->Normal.Expression) Add(TEXT("WXBaseN"),Ed->Normal.Expression,Ed->Normal.OutputIndex);
    else Vector(TEXT("WXBaseN"),FLinearColor(0,0,1));
    if (Ed->AmbientOcclusion.Expression)
        Add(TEXT("WXBaseAO"),Ed->AmbientOcclusion.Expression,Ed->AmbientOcclusion.OutputIndex);
    else Scalar(TEXT("WXBaseAO"),1);
    if (Ed->Roughness.Expression) Add(TEXT("WXBaseR"),Ed->Roughness.Expression,Ed->Roughness.OutputIndex);
    else Scalar(TEXT("WXBaseR"),Data->GetNumberField(TEXT("roughness")));
    auto* WorldPos = Node<UMaterialExpressionWorldPosition>(M,-1480,-1050);
    WorldPos->WorldPositionShaderOffset = WPT_ExcludeAllShaderOffsets;
    Add(TEXT("WXWorld"),WorldPos);
    auto* Local = Node<UMaterialExpressionTransformPosition>(M,-1050,-1050);
    Local->TransformSourceType = TRANSFORMPOSSOURCE_World;
    Local->TransformType = TRANSFORMPOSSOURCE_Instance;
    Local->Input.Connect(0,WorldPos);
    Add(TEXT("WXLocal"),Local);
    double Wetness = 0;
    W->TryGetNumberField(TEXT("wetness"),Wetness);
    Scalar(TEXT("WXWet"),Wetness);
    if (bDirt)
    {
        const FJson& D = *Dirt;
        if (!Map(TEXT("WXMask"),D->GetStringField(TEXT("mask")),SAMPLERTYPE_Masks)) return false;
        Vector(TEXT("WXStain"),LinearRGB(D,TEXT("dirt_color")));
        Vector(TEXT("WXGradient"),FLinearColor(D->GetNumberField(TEXT("low")),D->GetNumberField(TEXT("high")),
                                              D->GetNumberField(TEXT("tile"))));
        Vector(TEXT("WXFactors"),FLinearColor(D->GetNumberField(TEXT("dirt_global_amount")),
                                             D->GetNumberField(TEXT("dirt_ao_coverage")),
                                             D->GetNumberField(TEXT("dirt_detail_masking"))));
        Vector(TEXT("WXStrength"),FLinearColor(D->GetNumberField(TEXT("dirt_amount")),
                                              D->GetNumberField(TEXT("dirt_power")),
                                              D->GetNumberField(TEXT("dirt_detailing"))));
        Vector(TEXT("WXFinish"),FLinearColor(D->GetNumberField(TEXT("dirt_globalroughness")),
                                            D->GetNumberField(TEXT("dirt_roughness")),0));
    }
    FString Grade = TEXT("wxColor");
    if (bCover || bBark)
    {
        const FJson& C = bBark ? W : *Cover;
        if (!Map(TEXT("WXColorMap"),C->GetStringField(TEXT("albedo")),SAMPLERTYPE_Color)
            || !Map(TEXT("WXNAR"),C->GetStringField(TEXT("nar")),SAMPLERTYPE_Masks)) return false;
        const TArray<TSharedPtr<FJsonValue>>* Rows;
        if (C->TryGetArrayField(TEXT("color_grade"),Rows) &&
            (Rows->Num()!=1 || !GradeTerms(*Rows,TEXT("wxColor"),&Grade))) return false;
        if (bBark)
        {
            Add(TEXT("WXBarkUV"),Node<UMaterialExpressionTextureCoordinate>(M,-1440,-800));
            Vector(TEXT("WXWrap"),FLinearColor(C->GetNumberField(TEXT("amount")),C->GetNumberField(TEXT("wrap")),
                                              C->GetNumberField(TEXT("curve"))));
            Vector(TEXT("WXFade"),FLinearColor(C->GetNumberField(TEXT("up_fade_distance")),
                                              C->GetNumberField(TEXT("up_fade_curve")),
                                              C->GetNumberField(TEXT("up_fade_influence"))));
            Vector(TEXT("WXDetail"),FLinearColor(C->GetNumberField(TEXT("tiling")),C->GetNumberField(TEXT("thickness")),
                                                C->GetNumberField(TEXT("normal_intensity"))));
        }
        else
        {
            Vector(TEXT("WXSurface"),FLinearColor(C->GetNumberField(TEXT("coverage")),C->GetNumberField(TEXT("masking")),
                                                 C->GetNumberField(TEXT("tile"))*C->GetNumberField(TEXT("dynamic_tiling"))));
            Vector(TEXT("WXEnvironment"),FLinearColor(C->GetNumberField(TEXT("amount")),C->GetNumberField(TEXT("power")),
                                                     C->GetNumberField(TEXT("thickness"))));
        }
    }
    Expr->Code =
#include "SurfaceWeathering.inl"
    ;
    Expr->Code.ReplaceInline(TEXT("HD2_WX_BARK"),bBark ? TEXT("1") : TEXT("0"));
    Expr->Code.ReplaceInline(TEXT("HD2_WX_DIRT"),bDirt ? TEXT("1") : TEXT("0"));
    Expr->Code.ReplaceInline(TEXT("HD2_WX_COVER"),bCover ? TEXT("1") : TEXT("0"));
    Expr->Code.ReplaceInline(TEXT("HD2_WX_GRADE"),*Grade);
    Expr->RebuildOutputs();
    Ed->BaseColor.Connect(0,Expr);
    Ed->Normal.Connect(1,Expr);
    Ed->Roughness.UseConstant = false;
    Ed->Roughness.Connect(2,Expr);
    Ed->AmbientOcclusion.Connect(3,Expr);
    return true;
}
