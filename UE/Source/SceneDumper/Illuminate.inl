// Within FBuilder::Projected. Matched PS 0x4c37cea5 and emissive PS 0x00941364.
if (Data->HasField(TEXT("il_mask")))
{
    Expr->Description = TEXT("Illuminate five-layer surface and emissive mask");
    Output(TEXT("ILNormal"),CMOT_Float3);
    Output(TEXT("ILAO"),CMOT_Float1);
    Output(TEXT("ILRough"),CMOT_Float1);
    Output(TEXT("ILMetal"),CMOT_Float1);
    Output(TEXT("ILGlow"),CMOT_Float3);
    Expr->RebuildOutputs();
    Add(TEXT("ILUV"),Node<UMaterialExpressionTextureCoordinate>(M,-950,-960));
    auto* Local = Node<UMaterialExpressionTransformPosition>(M,-950,-780);
    Local->TransformSourceType = TRANSFORMPOSSOURCE_World;
    Local->TransformType = TRANSFORMPOSSOURCE_Instance;
    Local->Input.Connect(0,Node<UMaterialExpressionWorldPosition>(M,-1250,-780));
    Add(TEXT("ILPosition"),Local);
    auto* Tint = Node<UMaterialExpressionConstant3Vector>(M,-950,-600);
    Tint->Constant = LinearRGB(Data,TEXT("radiance"));
    Add(TEXT("ILRadiance"),Tint);
    auto* Params = Node<UMaterialExpressionConstant3Vector>(M,-950,-400);
    Params->Constant = LinearRGB(Data,TEXT("tiling_size_gradient"));
    Add(TEXT("ILParams"),Params);
    if (!MapInput(TEXT("ILMask"),Data->GetStringField(TEXT("il_mask")),SAMPLERTYPE_Masks,-950,-200)
        || !MapInput(TEXT("ILBase"),Data->GetStringField(TEXT("base")),SAMPLERTYPE_Masks,-950,80)
        || !MapInput(TEXT("ILEmission"),Data->GetStringField(TEXT("emission")),SAMPLERTYPE_Masks,-950,360))
        return false;
    const auto& Colors = Data->GetArrayField(TEXT("colors"));
    const auto& Normals = Data->GetArrayField(TEXT("normals"));
    if (Colors.Num()!=5 || Normals.Num()!=5) return false;
    for (int32 I=0; I<5; ++I)
    {
        if (!MapInput(*FString::Printf(TEXT("ILC%d"),I),Colors[I]->AsString(),SAMPLERTYPE_Color,-1250,640+I*280)
            || !MapInput(*FString::Printf(TEXT("ILD%d"),I),Normals[I]->AsString(),SAMPLERTYPE_Masks,-950,640+I*280))
            return false;
    }
    Expr->Code = TEXT(R"SHADER(
// VS 0xa15dbedd uses a common scalar hash for both UV axes. Instance
// seeds are unavailable. Keep the rotation and use the seed-zero phase.
float2 tiled = (float2(ILUV.y-ILUV.x, ILUV.x+ILUV.y) * .7071067812 + 1376312589.0 / 2147483648.0) * ILParams.x;
float4 mask = Texture2DSample(ILMask, ILMaskSampler, ILUV);
float4 baseData = Texture2DSample(ILBase, ILMaskSampler, ILUV);
float4 c0 = Texture2DSample(ILC0, ILC0Sampler, tiled);
float4 c1 = Texture2DSample(ILC1, ILC0Sampler, tiled);
float4 c2 = Texture2DSample(ILC2, ILC0Sampler, tiled);
float4 c3 = Texture2DSample(ILC3, ILC0Sampler, tiled);
float4 c4 = Texture2DSample(ILC4, ILC0Sampler, tiled);
float4 d0 = Texture2DSample(ILD0, ILMaskSampler, tiled);
float4 d1 = Texture2DSample(ILD1, ILMaskSampler, tiled);
float4 d2 = Texture2DSample(ILD2, ILMaskSampler, tiled);
float4 d3 = Texture2DSample(ILD3, ILMaskSampler, tiled);
float4 d4 = Texture2DSample(ILD4, ILMaskSampler, tiled);
float4 w = saturate(mask / max(float4(c1.a,c2.a,c3.a,c4.a),.000001));
// The second mask overlays in gamma space for RGB and in linear space
// for roughness. The remaining data channels interpolate linearly.
float4 data = lerp(d0,d1,w.r);
float4 a = float4(pow(abs(lerp(c0.rgb,c1.rgb,w.r)),1./2.2),data.a);
float4 b = float4(pow(abs(c2.rgb),1./2.2),d2.a);
float4 overlay = lerp(2*a*b,1-2*(1-a)*(1-b),step(.5,a));
float4 mixed = lerp(a,overlay,w.g);
float3 albedo = lerp(lerp(pow(abs(mixed.rgb),2.2),c3.rgb,w.b),c4.rgb,w.a);
data = float4(lerp(data.rgb,d2.rgb,w.g),mixed.a);
data = lerp(lerp(data,d3,w.b),d4,w.a);
float2 xy = baseData.rg*2-1;
float2 detail = data.rg*2-1;
float3 n0 = normalize(float3(xy,sqrt(abs(1-dot(xy,xy)))));
float3 n1 = normalize(float3(detail,sqrt(abs(1-dot(detail,detail)))));
ILNormal = normalize(float3(n0.xy+n1.xy,n0.z*n1.z));
ILAO = saturate(HD2_IL_AO * data.b);
ILRough = .045 + .955 * saturate(data.a);
ILMetal = saturate(baseData.a);
// Static phase only. All emitting materials in this family select local Z.
float wave = 1 - frac(abs(128 + ILPosition.z * .01 / ILParams.y));
float amplitude = ILParams.z > 0 ? pow(max(wave, .000001),ILParams.z) : 1;
ILGlow = Texture2DSample(ILEmission,ILMaskSampler,ILUV).r * ILRadiance * amplitude;
return saturate(albedo);
)SHADER");
    Expr->Code.ReplaceInline(TEXT("HD2_IL_AO"),Data->GetBoolField(TEXT("original_ao")) ? TEXT("baseData.b") : TEXT("1.0"));
    Ed->BaseColor.Connect(0,Expr);
    Ed->Normal.Connect(1,Expr);
    Ed->AmbientOcclusion.Connect(2,Expr);
    Ed->Roughness.Connect(3,Expr);
    Ed->Metallic.Connect(4,Expr);
    Ed->EmissiveColor.Connect(5,Expr);
    return true;
}
