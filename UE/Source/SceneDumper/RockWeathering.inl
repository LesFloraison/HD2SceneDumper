// Within FBuilder::Projected. Rock coverage is driven by the material and
// zone mask. Only the platform permutation consumes global coverage_amount.
FString CoverGrade;
if (bCover || bDirt)
{
    if (bVista) return false;
    WeatherControls(M,Expr);
    const FJson* Tint = nullptr;
    const bool bTint = (bCover ? *Cover : Data)->TryGetObjectField(TEXT("height_tint"),Tint);
    CoverVector(TEXT("RockBottomTint"),15,bTint ? LinearRGB(*Tint,TEXT("bottom")) : FLinearColor::White);
    CoverVector(TEXT("RockTopTint"),16,bTint ? LinearRGB(*Tint,TEXT("top")) : FLinearColor::White);
    CoverVector(TEXT("RockTintFade"),17,bTint ? FLinearColor((*Tint)->GetNumberField(TEXT("distance")),
        (*Tint)->GetNumberField(TEXT("curve")),0) : FLinearColor(1,1,0));
}
if (bCover)
{
    const FJson& W = *Cover;
    Add(TEXT("CoverPosition"),Node<UMaterialExpressionWorldPosition>(M,-1650,-700));
    CoverVector(TEXT("CoverLocal"),0,FLinearColor(W->GetNumberField(TEXT("coverage")),
        W->GetNumberField(TEXT("ao_amount")),W->GetNumberField(TEXT("ao_cutoff"))));
    CoverVector(TEXT("CoverSurface"),1,FLinearColor(W->GetNumberField(TEXT("tiling")),
        W->GetNumberField(TEXT("thickness")),W->GetNumberField(bSnow ? TEXT("snow_roughness") : TEXT("normal_mult"))));
    // Legacy snow jobs lack both fields. A height above 99.9 disables the fade.
    double Height=0., Curve=0.;
    const bool bFade = W->TryGetNumberField(TEXT("height"),Height) &&
                       W->TryGetNumberField(TEXT("height_curve"),Curve);
    CoverVector(TEXT("CoverHeight"),7,bFade ? FLinearColor(Height,Curve,0) : FLinearColor(100,1,0));
    if (bSnow)
    {
        if (!MapInput(TEXT("CoverPNRB"),W->GetStringField(TEXT("pnrb")),SAMPLERTYPE_Masks,-1650,-470)
            || !MapInput(TEXT("CoverGlints"),W->GetStringField(TEXT("glints")),SAMPLERTYPE_Masks,-1650,-180))
            return false;
        CoverVector(TEXT("CoverBase"),2,LinearRGB(W,TEXT("snow_base_color")));
        CoverVector(TEXT("CoverFuzz"),3,LinearRGB(W,TEXT("snow_fuzz_color")));
        CoverVector(TEXT("CoverGlitter"),4,FLinearColor(W->GetNumberField(TEXT("snow_glint_size")),
            W->GetNumberField(TEXT("snow_glint_amount")),W->GetNumberField(TEXT("snow_glint_roughness"))));
        auto* Spec = Node<UMaterialExpressionConstant>(M,-1650,1050);
        Spec->R = W->GetNumberField(TEXT("snow_specular"));
        Add(TEXT("CoverSpec"),Spec);
        Ed->Specular.Connect(4,Expr);
    }
    else
    {
        if (W->GetStringField(TEXT("kind"))!=TEXT("weathering")
            || !MapInput(TEXT("CoverAlbedo"),W->GetStringField(TEXT("albedo")),SAMPLERTYPE_Color,-1650,-470)
            || !MapInput(TEXT("CoverNAR"),W->GetStringField(TEXT("nar")),SAMPLERTYPE_Masks,-1650,-180))
            return false;
        const TArray<TSharedPtr<FJsonValue>>* CoverGrades;
        if (W->TryGetArrayField(TEXT("color_grade"),CoverGrades))
        {
            FString Term;
            if (CoverGrades->Num()!=1 || !GradeTerms(*CoverGrades,TEXT("coverRGB"),&Term)) return false;
            CoverGrade = FString::Printf(TEXT("coverRGB=%s;"),*Term);
        }
    }
    if (bZone)
    {
        auto* Zone = Node<UMaterialExpressionTextureObject>(M,-1650,1230);
        Zone->SamplerType = SAMPLERTYPE_LinearColor;
        Zone->Texture = Texture(ZoneFile,SAMPLERTYPE_LinearColor,true);
        if (!Zone->Texture) return false;
        Add(TEXT("CoverZone"),Zone);
        auto* Mult = Node<UMaterialExpressionConstant>(M,-1650,1510);
        Mult->R = W->GetNumberField(TEXT("coverage_multiplier"));
        Add(TEXT("CoverZoneMult"),Mult);
    }
}
if (bDirt)
{
    const FJson& D = *Dirt;
    CoverVector(TEXT("DirtAO"),9,FLinearColor(D->GetNumberField(TEXT("dirt_ao")),
        D->GetNumberField(TEXT("dirt_ao_sharpness")),D->GetNumberField(TEXT("weathering_on_dirt_amount"))));
    CoverVector(TEXT("DirtDetail"),10,FLinearColor(D->GetNumberField(TEXT("dirt_detail_ao")),
        D->GetNumberField(TEXT("dirt_detail_sharpness")),D->GetNumberField(TEXT("dirt_detail_mask"))));
    CoverVector(TEXT("DirtTint"),11,LinearRGB(D,TEXT("color")));
    // Older PNRB jobs only emitted a neutral gradient and zero tint weight.
    double Metallic=0., Low=0., High=0., Bottom=0., Top=0.;
    D->TryGetNumberField(TEXT("dirt_metallic"),Metallic);
    const bool bGradient = D->TryGetNumberField(TEXT("gradient_dirt_minheight"),Low)
        && D->TryGetNumberField(TEXT("gradient_dirt_maxheight"),High)
        && D->TryGetNumberField(TEXT("bottom_dirt_value"),Bottom)
        && D->TryGetNumberField(TEXT("top_dirt_value"),Top);
    CoverVector(TEXT("DirtFinish"),12,FLinearColor(D->GetNumberField(TEXT("dirt_roughness")),
        D->GetNumberField(TEXT("dirt_roughness_blend")),Metallic));
    CoverVector(TEXT("DirtHeight"),13,bGradient ? FLinearColor(Low,High,0) : FLinearColor::Black);
    CoverVector(TEXT("DirtValues"),14,bGradient ? FLinearColor(Bottom,Top,0) : FLinearColor::Black);
}
