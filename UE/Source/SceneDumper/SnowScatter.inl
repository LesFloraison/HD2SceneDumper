// Member of FBuilder. The snow set has no material-local color or normal map.
// Both textures are bound by Snow Resources in the captured environment.
bool SnowScatter(UMaterial* M, const FJson& Data)
{
    auto* Expr = Node<UMaterialExpressionCustom>(M,-300,-240);
    Expr->Description = TEXT("Snow scatter, world projection");
    Expr->OutputType = CMOT_Float3;
    Expr->Inputs.Reset();
    auto Input = [&](const TCHAR* Name, UMaterialExpression* Value)
    {
        auto& In = Expr->Inputs.AddDefaulted_GetRef();
        In.InputName = Name;
        In.Input.Connect(0,Value);
    };
    auto Output = [&](const TCHAR* Name, ECustomMaterialOutputType Type)
    {
        auto& Out = Expr->AdditionalOutputs.AddDefaulted_GetRef();
        Out.OutputName = Name;
        Out.OutputType = Type;
    };
    Output(TEXT("SnowNormal"),CMOT_Float3);
    Output(TEXT("SnowRoughness"),CMOT_Float1);
    Output(TEXT("SnowSpecular"),CMOT_Float1);
    Expr->RebuildOutputs();
    auto Map = [&](const TCHAR* Name, const TCHAR* Key, int Y)
    {
        auto* T = Node<UMaterialExpressionTextureObject>(M,-860,Y);
        T->SamplerType = SAMPLERTYPE_Masks;
        T->Texture = Texture(Data->GetStringField(Key),T->SamplerType);
        if (!T->Texture) return false;
        Input(Name,T);
        return true;
    };
    if (!Map(TEXT("SnowPNRB"),TEXT("pnrb"),-660) ||
        !Map(TEXT("SnowGlints"),TEXT("glints"),-370)) return false;
    auto Constant = [&](const TCHAR* Name, const FLinearColor& Color, int Y)
    {
        auto* V = Node<UMaterialExpressionConstant3Vector>(M,-780,Y);
        V->Constant = Color;
        Input(Name,V);
    };
    Input(TEXT("SnowPosition"),Node<UMaterialExpressionWorldPosition>(M,-840,-850));
    Constant(TEXT("SnowBase"),LinearRGB(Data,TEXT("snow_base_color")),-80);
    Constant(TEXT("SnowFuzz"),LinearRGB(Data,TEXT("snow_fuzz_color")),100);
    Constant(TEXT("SnowSurface"),FLinearColor(Data->GetNumberField(TEXT("tiling")),
        Data->GetNumberField(TEXT("intensity")),Data->GetNumberField(TEXT("snow_specular"))),280);
    Constant(TEXT("SnowGlintParams"),FLinearColor(Data->GetNumberField(TEXT("snow_glint_size")),
        Data->GetNumberField(TEXT("snow_glint_amount")),Data->GetNumberField(TEXT("snow_glint_roughness"))),460);
    auto* Rough = Node<UMaterialExpressionConstant>(M,-780,640);
    Rough->R = Data->GetNumberField(TEXT("snow_roughness"));
    Input(TEXT("SnowRoughBase"),Rough);
    // PS 0x8ac281ea uses a dominant-axis projection with a world-space
    // gradient. Use the direct reflected color, without the game's
    // checkerboard subsurface pass or the alternating wetness channel.
    Expr->Code = TEXT(R"SHADER(
float3 flipY = float3(1,-1,1);
float3 P = SnowPosition * (.01 * flipY);
float3 N = Parameters.TangentToWorld[2] * flipY;
float3 w = abs(N);
bool useX = w.x > w.y && w.x > w.z;
bool useY = w.y >= w.x && w.y > w.z;
float2 plane = useX ? P.yz : (useY ? P.xz : P.xy);
float4 pnrb = Texture2DSample(SnowPNRB,SnowPNRBSampler,plane*SnowSurface.x);
float2 d = pnrb.rg*2 - 1;
float2 slope = -d * rsqrt(max(1-dot(d,d),max(d.x*d.x,d.y*d.y)/16384.0));
float3 grad = useX ? float3(0,slope) : (useY ? float3(slope.x,0,slope.y) : float3(slope,0));
grad -= dot(grad,N)*N;
float strength = SnowSurface.y;
float3 detail = normalize(N + strength*grad + float3(0,0,1-strength));
float3 nWS = normalize(lerp(N,detail,strength)) * flipY;
SnowNormal = normalize(mul(Parameters.TangentToWorld,nWS));
float3 glitter = Texture2DSample(SnowGlints,SnowGlintsSampler,plane*SnowGlintParams.x).rgb*2-1;
float3 micro = float3(glitter.xy,sqrt(abs(1-dot(glitter.xy,glitter.xy))));
float threshold = max(.0001,1-SnowGlintParams.y);
float shine = saturate(dot(micro,ResolvedView.ViewForward*flipY)/threshold - 1);
SnowRoughness = .045 + .955*saturate(SnowRoughBase + glitter.z*SnowGlintParams.z - shine);
SnowSpecular = saturate(pnrb.a*SnowSurface.z);
float3 base = pow(max(SnowBase,.000001),1+pnrb.b);
return lerp(SnowFuzz,base,saturate(dot(nWS,Parameters.CameraVector)));
)SHADER");
    auto* Ed = M->GetEditorOnlyData();
    Ed->BaseColor.Connect(0,Expr);
    Ed->Normal.Connect(1,Expr);
    Ed->Roughness.Connect(2,Expr);
    Ed->Specular.Connect(3,Expr);
    return true;
}
