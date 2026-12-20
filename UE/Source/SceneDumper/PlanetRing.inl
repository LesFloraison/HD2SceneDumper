        // Surface() already installed the same camera-relative WPO as the host.
        // Use ordinary scene depth and straight alpha for UE translucency.
        const FJson* RingData = nullptr;
        if (Data->TryGetObjectField(TEXT("planet_ring"),RingData))
        {
            const auto& Ring = *RingData;
            M->SetShadingModel(MSM_Unlit);
            M->BlendMode = BLEND_Translucent;
            M->TranslucencyPass = MTP_BeforeDOF;
            // The original 2048 x 1 lookup is RGBA8 UNORM. Use the same
            // clamped, uncompressed linear import as the weight maps.
            auto* LUT = Sample(M,Data->GetStringField(TEXT("albedo")),SAMPLERTYPE_LinearColor,-930,-470,true);
            if (!LUT) return nullptr;
            auto* Expr = Node<UMaterialExpressionCustom>(M,-300,-300);
            Expr->Description = TEXT("Satellite ring, radial LUT and host shadow");
            Expr->OutputType = CMOT_Float3;
            Expr->Inputs.Reset();
            auto AddRingInput = [&](const TCHAR* Name, UMaterialExpression* Value, int Index=0)
            {
                auto& Input = Expr->Inputs.AddDefaulted_GetRef();
                Input.InputName = Name;
                Input.Input.Connect(Index,Value);
            };
            auto RingVector = [&](const TCHAR* Name, const TCHAR* Field, int Row)
            {
                auto* V = Node<UMaterialExpressionConstant3Vector>(M,-1250,-490+160*Row);
                V->Constant = LinearRGB(Ring,Field);
                AddRingInput(Name,V);
            };
            auto* Pos = Node<UMaterialExpressionWorldPosition>(M,-930,-160);
            Pos->WorldPositionShaderOffset = WPT_ExcludeAllShaderOffsets;
            auto* Radius = Node<UMaterialExpressionConstant>(M,-930,50);
            Radius->R = Ring->GetNumberField(TEXT("radius"));
            AddRingInput(TEXT("RingPosition"),Pos);
            AddRingInput(TEXT("RingRadius"),Radius);
            auto* RadianceScale = Node<UMaterialExpressionConstant>(M,-930,210);
            double Factor = 1.;
            Ring->TryGetNumberField(TEXT("radiance_scale"),Factor);
            RadianceScale->R = Factor;
            AddRingInput(TEXT("RingRadianceScale"),RadianceScale);
            AddRingInput(TEXT("RingRGB"),LUT);
            AddRingInput(TEXT("RingAlpha"),LUT,4);
            RingVector(TEXT("RingCenter"),TEXT("center"),0);
            RingVector(TEXT("RingAxis"),TEXT("axis"),1);
            RingVector(TEXT("RingLight"),TEXT("light_direction"),2);
            RingVector(TEXT("RingRadiance"),TEXT("light_color"),3);
            RingVector(TEXT("RingEmission"),TEXT("emission"),4);
            // Build 25480438 PS a3aa4a45. Approximate the nine-body eclipse
            // buffer with the host sphere, in the original pre-WPO metres.
            Expr->Code = TEXT(R"SHADER(
float3 pointM = RingPosition * .01;
float3 toEye = -normalize(pointM);
float3 toLight = -normalize(RingLight);
float3 normalDir = dot(RingAxis,toEye) < 0 ? -RingAxis : RingAxis;
float nv = saturate(dot(normalDir,toEye));
float nl = saturate(dot(normalDir,toLight));
float vl = clamp(dot(toEye,toLight), -1., 1.);
float vh = sqrt(.5 + .5 * vl);
float fd = 2. * vh * vh - .5;
float diffuse = (1. + fd*pow(1.-nl,5.)) * (1. + fd*pow(1.-nv,5.));
float fresnel = lerp(RingRGB.r,1.,pow(1.-vh,5.));
float spec = fresnel / ((1.+nl)*(1.+nv));
float phase = 1. - .8704 * pow(saturate(-vl),2.);
float scatter = (.1 + .7 * (1.-RingAlpha)) * .6 / (phase*phase);
float3 toHost = RingCenter - pointM;
float projection = dot(toHost,toLight);
float3 nearest = toHost - max(projection,0.)*toLight;
float lit = step(RingRadius*RingRadius, dot(nearest,nearest));
float3 direct = (nl*(diffuse+spec) + scatter*RingRGB) * RingRadiance * .318309886;
return max(0., RingEmission + RingRGB * (.1 + lit*direct)) * RingRadianceScale;
)SHADER");
            Ed->EmissiveColor.Connect(0,Expr);
            Ed->Opacity.Connect(4,LUT);
            M->PostEditChange();
            if (!Save(M)) return nullptr;
            Materials.Add(Key,M);
            return M;
        }
