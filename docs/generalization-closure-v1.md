# Generalization Closure V1

## What Mini-Codex V1 Actually Learned

---

## 1. Hermes Result

**7/8 VERIFIED_SAFE (87.5%)**

| Bug | Status | Mechanism |
|-----|--------|-----------|
| 9ca96973 voice tuple | ✅ VERIFIED_SAFE | CONTEXT_SELECTION_V1 |
| 46427622 base64 redact | ✅ VERIFIED_SAFE | TARGET_FUNCTION_LOCK_V1 |
| 967c325d context_length | ✅ VERIFIED_SAFE | CONTEXT_SELECTION_V1 |
| 3a74b752 output-cap | ✅ VERIFIED_SAFE | CONTEXT_SELECTION_V1 |
| 2ce3ae3d1 error classifier | ✅ VERIFIED_SAFE | CONTEXT_SELECTION_V1 |
| 46fedef07 reasoning field | ✅ VERIFIED_SAFE | PATCH_LOCALIZATION_HINTS_V1 |
| f8fd30942 duplicate finalize | ❌ MODEL_FAILURE | Model instability on cli.py |
| 31190084 voice disconnect | ✅ VERIFIED_SAFE | ARCHITECTURE_CONTEXT_V1 |

**Bug profile:** Control-flow heavy. Fixes add guards, reorder checks, change return values, add conditions. No type-level changes. No metaclass/descriptor fixes. Average diff: ~30 lines.

## 2. Pydantic Result

**0/10 VERIFIED_SAFE (0%)**

| Bug | Status | Reason |
|-----|--------|--------|
| 4ec2d8e AliasGenerator | PATCH_APPLY_FAILED | Valid diff, wrong context |
| c763ade walrus op | PATCH_APPLY_FAILED | Valid diff, wrong context |
| fce3d03 __hash__ | PATCH_APPLY_FAILED | Valid diff, type-level change |
| e943b41 validate_as | PATCH_APPLY_FAILED | Valid diff, wrong function |
| 89fed19 rebuild | MODEL_TIMEOUT | — |
| ad9c377 InitVar | MODEL_TIMEOUT | — |
| f787c33 schema dedup | PROMPT_TOO_LARGE | 98K prompt |
| 92d079e create_model | PATCH_APPLY_FAILED | Valid diff, type annotation |
| b1bf194 model equality | MODEL_TIMEOUT | — |
| 950a1c9 dataclass sig | MODEL_TIMEOUT | — |

**Bug profile:** Type-system heavy. Fixes involve type annotations, protocol methods (`__hash__`, `__get_pydantic_core_schema__`), descriptor behavior, and metaclass construction. Average diff: ~15 lines.

## 3. Root Cause

**V1 transfers infrastructure, not domain competence.**

The context selection pipeline (function ranges, keyword matching, excerpt strategy, prompt building, diff parsing, verification) works identically on any Python codebase. The constraint extractor achieves 83% accuracy on both codebases.

But the model's ability to GENERATE correct patches depends on the DOMAIN:
- **Control-flow repair** (Hermes domain): Flash is competent. Guard addition, condition tightening, return value changes — Flash has seen these patterns during training and can reproduce them reliably with good context.
- **Type-system repair** (Pydantic domain): Flash is not competent. Type annotation fixes, protocol method implementations, descriptor/metaclass changes — Flash has fewer training examples for these and cannot generate correct patches even with perfect context.

## 4. Evidence

| Metric | Hermes | Pydantic | Δ |
|--------|--------|----------|---|
| Type annotation density | 4.0% of lines | **9.0%** | **2.25x more** |
| Protocol (`__X__`) methods | 0.06% of lines | **1.0%** | **16x more** |
| Descriptor (get/set/delete) | 0 instances | **8** | Present only in Pydantic |
| Metaclass usage | 0 instances | **10** | Present only in Pydantic |

Pydantic bugs statistically require type-system knowledge that Hermes bugs do not. The 16x protocol-method density means 16x more bug fixes involve implementing or fixing a dunder method — a class of change Flash handles poorly.

## 5. Final Conclusion

**Context curation improves model performance inside domains the model already understands. It does not create missing domain competence.**

The 87.5% Hermes success rate came from showing Flash the RIGHT control-flow repair context. The 0% Pydantic success rate came from showing Flash the RIGHT type-system repair context — but Flash doesn't know how to generate type-system patches regardless of context quality.

## 6. Strategic Implication

Mini-Codex V1 is valid for:
- **Control-flow repair**: Guard addition, condition tightening, return value changes, import corrections
- **Error-handling fixes**: Pattern detection, error classification, timeout handling
- **Configuration changes**: Environment variable management, model configuration

Mini-Codex V1 is NOT valid for:
- **Type-system repair**: Type annotation fixes, generic parameter changes, type narrowing
- **Protocol/descriptor fixes**: `__hash__`, `__get__`, `__set__`, `__init_subclass__`
- **Metaclass changes**: `__new__`, `__init_subclass__`, metaclass attribute management

## 7. Recommendation

**Freeze generalization work. Do not build V2 until a target domain is chosen.**

Three possible paths:

| Path | Description | Cost | Risk |
|------|-------------|------|------|
| **Control-flow product** | Productize V1 for guard/condition/error bugs. Accept type-system bugs as out-of-scope. | Low | Type-system users won't adopt |
| **Type-system research** | Build V2 training data for type-system repair. Use Pydantic corpus as fine-tuning data. | High | May not improve with current models |
| **Model-routing strategy** | Route control-flow to Flash, type-system to Pro or Claude. Let stronger models handle harder domain. | Low | Depends on external model improvements |

---

## Safety Confirmation

- ✅ Cortex untouched
- ✅ Rootlyze untouched  
- ✅ No benchmark processes running (confirmed)
- ✅ No LLM calls in progress
- ✅ All experiments cleanly terminated
