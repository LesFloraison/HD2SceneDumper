// FBuilder member. Preserve the incoming LUT material for neutral weights.
bool SpecialWeathering(UMaterial* M, const FJson& Data)
{
    const FJson* Layer;
    if (!Data->TryGetObjectField(TEXT("special_weathering"),Layer)) return true;
    const FJson& W = *Layer;
    auto* Ed = M->GetEditorOnlyData();
    if (!Ed->BaseColor.Expression) return false;
    auto* Expr = Node<UMaterialExpressionCustom>(M,-120,1840);
    Expr->Description = TEXT("Equipment directional weathering (static defaults)");
    Expr->OutputType = CMOT_Float3;
    Expr->Inputs.Reset();
    auto Input = [&](const TCHAR* Name, UMaterialExpression* Value, int Index=0)
    {
        auto& In = Expr->Inputs.AddDefaulted_GetRef();
        In.InputName = Name;
        In.Input.Connect(Index,Value);
    };
    auto Output = [&](const TCHAR* Name, ECustomMaterialOutputType Type)
    {
        auto& Out = Expr->AdditionalOutputs.AddDefaulted_GetRef();
        Out.OutputName = Name;
        Out.OutputType = Type;
    };
    Output(TEXT("EquippedNormal"),CMOT_Float3);
    Output(TEXT("EquippedRoughness"),CMOT_Float1);
    Output(TEXT("EquippedMetallic"),CMOT_Float1);
    Expr->RebuildOutputs();
    Input(TEXT("FabricColor"),Ed->BaseColor.Expression,Ed->BaseColor.OutputIndex);
    if (Ed->Normal.Expression)
        Input(TEXT("FabricNormal"),Ed->Normal.Expression,Ed->Normal.OutputIndex);
    else
    {
        auto* N = Node<UMaterialExpressionConstant3Vector>(M,-970,960);
        N->Constant = FLinearColor(0,0,1);
        Input(TEXT("FabricNormal"),N);
    }
    auto Scalar = [&](const TCHAR* Name, const auto& Pin, int Y)
    {
        if (Pin.Expression) Input(Name,Pin.Expression,Pin.OutputIndex);
        else
        {
            auto* V = Node<UMaterialExpressionConstant>(M,-970,Y);
            V->R = Pin.Constant;
            Input(Name,V);
        }
    };
    Scalar(TEXT("FabricRoughness"),Ed->Roughness,1120);
    Scalar(TEXT("FabricMetallic"),Ed->Metallic,1280);
    auto Map = [&](const TCHAR* Name, const TCHAR* File, int Y)
    {
        auto* T = Node<UMaterialExpressionTextureObject>(M,-970,Y);
        T->SamplerType = SAMPLERTYPE_Masks;
        T->Texture = Texture(W->GetStringField(File),T->SamplerType);
        if (!T->Texture) return false;
        Input(Name,T);
        return true;
    };
    if (!Map(TEXT("DirtTile"),TEXT("dirt"),1450) || !Map(TEXT("SpecialTile"),TEXT("special"),1720))
        return false;
    auto* UV = Node<UMaterialExpressionTextureCoordinate>(M,-970,2000);
    UV->CoordinateIndex = 1;
    Input(TEXT("LayerUV"),UV);
    auto* BaseUV = Node<UMaterialExpressionTextureCoordinate>(M,-970,2150);
    Input(TEXT("BaseUV"),BaseUV);
    auto Weight = [&](const TCHAR* Name, const TCHAR* Field, int Y)
    {
        auto* V = Node<UMaterialExpressionVectorParameter>(M,-650,Y);
        V->ParameterName = Name;
        V->Group = TEXT("Weathering");
        V->DefaultValue = LinearRGB(W,Field);
        Input(Name,V);
    };
    Weight(TEXT("WXDirtPositive"),TEXT("dirt_positive"),1100);
    Weight(TEXT("WXDirtNegative"),TEXT("dirt_negative"),1300);
    Weight(TEXT("WXSpecialPositive"),TEXT("special_positive"),1500);
    Weight(TEXT("WXSpecialNegative"),TEXT("special_negative"),1700);
    auto* Case = Node<UMaterialExpressionScalarParameter>(M,-650,1920);
    Case->ParameterName = TEXT("WXSpecialCase");
    Case->Group = TEXT("Weathering");
    Case->DefaultValue = W->GetNumberField(TEXT("special_case"));
    Input(TEXT("WXSpecialCase"),Case);
    auto* Tile = Node<UMaterialExpressionConstant>(M,-650,2110);
    Tile->R = W->GetNumberField(TEXT("tile_factor"));
    Input(TEXT("WXTile"),Tile);
    WeatherControls(M,Expr);
    Expr->Code = TEXT(R"SHADER(
// 0x9e0a4db5c90ed6d3 PS 113 and 0xdafef1303e987a57 PS 25.
// Live idata, per-pixel wear rejection and wash are unavailable. Use
// geometry for the directional interpolator, with the cape's UV falloff.
float3 direction = normalize(Parameters.TangentToWorld[2])*float3(1,-1,1);
#if HD2_IS_CAPE
float capeTop = 1-saturate((BaseUV.y+.15)/1.15);
capeTop *= capeTop;
direction = normalize(float3(0,1-capeTop,capeTop))*Parameters.TwoSidedSign;
#endif
float3 positive = saturate(direction), negative = saturate(-direction);
float dirtWeight = saturate(dot(positive,WXDirtPositive.rgb)+dot(negative,WXDirtNegative.rgb));
float specialWeight = saturate(dot(positive,WXSpecialPositive.rgb)+dot(negative,WXSpecialNegative.rgb));
float4 d = Texture2DSample(DirtTile,DirtTileSampler,LayerUV*(WXTile*.66));
float4 s = Texture2DSample(SpecialTile,SpecialTileSampler,LayerUV*(WXTile*.33));
float dirt = saturate(2*(dirtWeight+d.a-1))*saturate(WXDirt);
float extra = WXSpecialCase >= .5 && WXSpecialCase < 1.5
    ? saturate(8*(specialWeight+s.a-1))*saturate(WXCover) : 0;
float mask = saturate(dirt+extra);
float4 xy = (float4(d.rg,s.rg)*2-1)*float4(1,-1,1,-1);
float4 sq = xy*xy;
float2 invZ = rsqrt(max(1-sq.xz-sq.yw,max(sq.xz,sq.yw)/16384.0));
float2 slope = lerp(xy.xy*invZ.x*mask,xy.zw*invZ.y,extra);
EquippedNormal = mask > 0 ? normalize(FabricNormal+float3(slope*max(.001,FabricNormal.z),0)) : FabricNormal;
EquippedRoughness = lerp(FabricRoughness,1,mask);
EquippedMetallic = FabricMetallic*(1-mask*mask*mask);
if (WXDebug > .5) return WXDebug < 1.5 ? extra.xxx : dirt.xxx;
return FabricColor*(1-mask);
)SHADER");
    Expr->Code.ReplaceInline(TEXT("HD2_IS_CAPE"),Data->GetStringField(TEXT("source"))==TEXT("cape_lut_base") ? TEXT("1") : TEXT("0"));
    Ed->BaseColor.Connect(0,Expr);
    Ed->Normal.Connect(1,Expr);
    Ed->Roughness.UseConstant = Ed->Metallic.UseConstant = false;
    Ed->Roughness.Connect(2,Expr);
    Ed->Metallic.Connect(3,Expr);
    return true;
}
