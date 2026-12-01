# Complete Results Ledger

Every table below is rendered automatically by `python -m evals report` from the stamped JSON
artifacts under `evals/results/` and `evals/results/exploratory/`, and drift-checked in CI
(`python -m evals report --check`). Every synthetic result is reproduced offline from committed
cassettes by `python -m evals verify-results`.

## 1. Complete Synthetic Cost–Quality Frontier (all splits & repeats)

<!-- generated:begin frontier -->
| Split | Model | Arm | Field F1 | Row recall | USD per 100 packages | Mode | Result |
|---|---|---|---|---|---|---|---|
| dev | `gpt-6-luna` | `deterministic` | 0.991742 | 1.000000 | 0.000000 | replay | `dev__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| dev | `gpt-6-luna` | `hybrid` | 0.977953 | 1.000000 | 0.263592 | replay | `dev__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| dev | `gpt-6-luna` | `hybrid_verified` | 0.977778 | 1.000000 | 0.263592 | replay | `dev__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| dev | `gpt-6-luna` | `llm_only` | 0.937046 | 0.971054 | 1.072425 | replay | `dev__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| dev | `gpt-6-luna` | `llm_only_verified` | 0.923839 | 0.971054 | 1.072425 | replay | `dev__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| pilot | `gpt-6-luna` | `llm_only` | 0.943507 | 0.990536 | 1.080425 | replay | `pilot__llm_only+llm_only_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| pilot | `gpt-6-luna` | `llm_only_verified` | 0.931477 | 0.990536 | 1.080425 | replay | `pilot__llm_only+llm_only_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test | `gpt-6-luna` | `deterministic` | 0.310564 | 0.280792 | 0.000000 | replay | `test__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test | `gpt-6-luna` | `hybrid` | 0.427345 | 0.326562 | 0.458957 | replay | `test__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test | `gpt-6-luna` | `hybrid_verified` | 0.413033 | 0.322191 | 0.458957 | replay | `test__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test | `gpt-6-luna` | `llm_only` | 0.932841 | 0.980972 | 1.849942 | replay | `test__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test | `gpt-6-luna` | `llm_only_verified` | 0.919785 | 0.980972 | 1.849942 | replay | `test__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test | `qwen3.8-flash` | `deterministic` | 0.310564 | 0.280792 | 0.000000 | replay | `test__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__qwen3.8-flash__delimited-omit__r0__b0.25` |
| test | `qwen3.8-flash` | `hybrid` | 0.450066 | 0.337876 | 3.199525 | replay | `test__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__qwen3.8-flash__delimited-omit__r0__b0.25` |
| test | `qwen3.8-flash` | `hybrid_verified` | 0.435006 | 0.329391 | 3.199525 | replay | `test__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__qwen3.8-flash__delimited-omit__r0__b0.25` |
| test | `qwen3.8-flash` | `llm_only` | 0.923559 | 0.994086 | 5.102503 | replay | `test__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__qwen3.8-flash__delimited-omit__r0__b0.25` |
| test | `qwen3.8-flash` | `llm_only_verified` | 0.908805 | 0.993572 | 5.102503 | replay | `test__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__qwen3.8-flash__delimited-omit__r0__b0.25` |
| test | `gpt-6-luna` | `hybrid_verified` | 0.430786 | 0.329582 | 0.473772 | replay | `test__llm_only+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25__repeats` |
| test | `gpt-6-luna` | `llm_only` | 0.931221 | 0.990354 | 1.896925 | replay | `test__llm_only+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25__repeats` |
| test | `gpt-6-luna` | `hybrid_verified` | 0.433566 | 0.337621 | 0.367141 | replay | `test__llm_only+hybrid_verified__gpt-6-luna__delimited-omit__r1__b0.25__repeats` |
| test | `gpt-6-luna` | `llm_only` | 0.930939 | 0.993569 | 1.634132 | replay | `test__llm_only+hybrid_verified__gpt-6-luna__delimited-omit__r1__b0.25__repeats` |
| test | `gpt-6-luna` | `hybrid_verified` | 0.431302 | 0.331190 | 0.388661 | replay | `test__llm_only+hybrid_verified__gpt-6-luna__delimited-omit__r2__b0.25__repeats` |
| test | `gpt-6-luna` | `llm_only` | 0.929713 | 0.990354 | 1.461719 | replay | `test__llm_only+hybrid_verified__gpt-6-luna__delimited-omit__r2__b0.25__repeats` |
| test_redraw | `gpt-6-luna` | `deterministic` | 0.357508 | 0.334071 | 0.000000 | replay | `test_redraw__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test_redraw | `gpt-6-luna` | `hybrid` | 0.495322 | 0.403761 | 0.427643 | replay | `test_redraw__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test_redraw | `gpt-6-luna` | `hybrid_verified` | 0.478570 | 0.398230 | 0.427643 | replay | `test_redraw__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test_redraw | `gpt-6-luna` | `llm_only` | 0.922768 | 0.969027 | 1.459650 | replay | `test_redraw__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test_redraw | `gpt-6-luna` | `llm_only_verified` | 0.908595 | 0.969027 | 1.459650 | replay | `test_redraw__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test_v2 | `gpt-6-luna` | `deterministic` | 0.000000 | 0.000000 | 0.000000 | replay | `test_v2__deterministic+llm_only+llm_only_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test_v2 | `gpt-6-luna` | `llm_only` | 0.906424 | 0.946349 | 1.182944 | replay | `test_v2__deterministic+llm_only+llm_only_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test_v2 | `gpt-6-luna` | `llm_only_verified` | 0.895809 | 0.945604 | 1.182944 | replay | `test_v2__deterministic+llm_only+llm_only_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test_v2 | `gpt-6-luna` | `hybrid_chunked` | 0.881789 | 0.991058 | 1.103873 | replay | `test_v2__hybrid_chunked+hybrid_chunked_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test_v2 | `gpt-6-luna` | `hybrid_chunked_verified` | 0.853727 | 0.977645 | 1.103873 | replay | `test_v2__hybrid_chunked+hybrid_chunked_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test_v2 | `gpt-6-luna` | `hybrid_jev` | 0.889798 | 0.991058 | 0.677295 | replay | `test_v2__hybrid_jev+hybrid_jev_verified__gpt-6-luna__delimited-omit__r0__b0.25__s1-jev-1.14` |
| test_v2 | `gpt-6-luna` | `hybrid_jev_verified` | 0.864753 | 0.976900 | 0.677295 | replay | `test_v2__hybrid_jev+hybrid_jev_verified__gpt-6-luna__delimited-omit__r0__b0.25__s1-jev-1.14` |
| twins_test | `gpt-6-luna` | `llm_only` | 0.921302 | 0.982258 | 1.814903 | replay | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-inline__r0__b0.25` |
| twins_test | `gpt-6-luna` | `llm_only_verified` | 0.917898 | 0.981743 | 1.814903 | replay | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-inline__r0__b0.25` |
| twins_test | `gpt-6-luna` | `llm_only` | 0.927740 | 0.976601 | 1.786356 | replay | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| twins_test | `gpt-6-luna` | `llm_only_verified` | 0.914853 | 0.975572 | 1.786356 | replay | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| twins_test | `gpt-6-luna` | `llm_only` | 0.924646 | 0.975572 | 1.860792 | replay | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-quarantined__r0__b0.25` |
| twins_test | `gpt-6-luna` | `llm_only_verified` | 0.917261 | 0.975058 | 1.860792 | replay | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-quarantined__r0__b0.25` |
| twins_test | `gpt-6-luna` | `llm_only` | 0.904113 | 0.961687 | 1.768193 | replay | `twins_test__llm_only+llm_only_verified__gpt-6-luna__none-inline__r0__b0.25` |
| twins_test | `gpt-6-luna` | `llm_only_verified` | 0.904324 | 0.961687 | 1.768193 | replay | `twins_test__llm_only+llm_only_verified__gpt-6-luna__none-inline__r0__b0.25` |
<!-- generated:end frontier -->

## 2. Pre-Registered v1 Confirmatory Hypotheses (`H1–H5`, ADR-003)

<!-- generated:begin hypotheses -->
| Hypothesis | Model | Status | Verdict |
|---|---|---|---|
| H1 | `gpt-6-luna` | evaluated | falsified |
| H2 | `gpt-6-luna` | evaluated | falsified |
| H3 | `gpt-6-luna` | evaluated | falsified |
| H4 | `qwen3.8-flash` | evaluated | falsified |
| H5 | `gpt-6-luna` | evaluated | falsified |

| Contrast | A | B | Delta | 95% CI | p (perm.) | p (Holm) | Verdict |
|---|---|---|---|---|---|---|---|
| H1.cost | hybrid_verified | llm_only | 0.248092 | [0.181793, 0.347199] | 0.0000099999 | 1 | falsified |
| H1.f1 | hybrid_verified | llm_only | -0.519809 | [-0.62795, -0.38682] | 1 | 1 | falsified |
| H2a | hybrid_verified | hybrid | -0.029833 | [-0.036135, -0.024206] | 1 | 1 | falsified |
| H2b | hybrid_verified | hybrid | 0.017356 | [0.009464, 0.025355] | n/a | n/a | falsified |
| H3a | llm_only_verified | llm_only | -0.168981 | [-0.221719, -0.12156] | 0.0000099999 | 0.0000499995 | confirmed |
| H3b | llm_only_verified | llm_only | 0.050926 | [0.022831, 0.084906] | n/a | n/a | falsified |
| H4a.cost | hybrid_verified | llm_only | 0.62705 | [0.548216, 0.718243] | 0.0081499185 | 1 | falsified |
| H4a.f1 | hybrid_verified | llm_only | -0.488553 | [-0.594834, -0.35766] | 1 | 1 | falsified |
| H5.f1 | llm_only_verified | llm_only | -0.214651 | [-0.269315, -0.164467] | 1 | 1 | falsified |
| H5.precision | llm_only_verified | llm_only | -0.298537 | [-0.360936, -0.241716] | 1 | 1 | falsified |

H4b (secondary): not_run, n/a.

Any claim not listed in ADR-003's hypotheses is exploratory: the rendering ablation, H4b, k = 3 nondeterminism, test_redraw variance, and the TCC grid are reported descriptively, never as confirmatory evidence.

**Threats to validity.** The same author wrote the generator, the rules, and the scorer, so the design is not blind. The hash commitment, the frozen rules, and the access log make that auditable but do not remove it. Cluster CIs capture package variance, not dialect variance: there are four held-out dialects. The synthetic corpus cannot prove real-world prevalence of any failure mode. ExtractBench supplies the external check.

Source `evals/results/confirmatory-summary.json` at commit `df73679c5503`, over 16 stamped results.
<!-- generated:end hypotheses -->

## 3. Confirmatory v2 Generalization on Unseen Dialects `I–L` (`test_v2`, ADR-005)

<!-- generated:begin v2-confirmatory -->
| Arm (`test_v2`, I–L) | Field F1 | Row P / R | Dialect I | Dialect J | Dialect K | Dialect L | USD / 100 pkgs |
|---|---:|---|---:|---:|---:|---:|---:|
| `deterministic` | 0.000000 | 0.000000 / 0.000000 | 0.000000 | 0.000000 | 0.000000 | 0.000000 | 0.000000 |
| `llm_only` | 0.906424 | 0.995298 / 0.946349 | 0.920280 | 0.956809 | 0.938428 | 0.853551 | 1.182944 |
| `llm_only_verified` | 0.895809 | 0.994514 / 0.945604 | 0.908521 | 0.939820 | 0.922129 | 0.850726 | 1.182944 |
| `hybrid_chunked` | 0.881789 | 1.000000 / 0.991058 | 0.944765 | 0.960552 | 0.917452 | 0.788506 | 1.103873 |
| `hybrid_chunked_verified` | 0.853727 | 0.972572 / 0.977645 | 0.900817 | 0.930233 | 0.871287 | 0.779319 | 1.103873 |
| `hybrid_jev` | 0.889798 | 0.950679 / 0.991058 | 0.941492 | 0.967795 | 0.976961 | 0.773816 | 0.677295 |
| `hybrid_jev_verified` | 0.864753 | 0.922590 / 0.976900 | 0.905263 | 0.946154 | 0.929922 | 0.764594 | 0.677295 |
<!-- generated:end v2-confirmatory -->

<!-- generated:begin v2-hypotheses -->
| Hypothesis | A vs B | F1 delta (95% CI) | Cost ratio (95% CI) | Max ratio | p (Holm IUT) | Verdict |
|---|---|---|---|---:|---:|---|
| `H_v2_1` | `hybrid_jev_verified` vs `llm_only` | -0.041671 [-0.068168, -0.013966] | 0.572550 [0.440187, 0.692611] | < 0.500000 | 1.0000000000 | **falsified** |
| `H_v2_2` | `hybrid_jev_verified` vs `hybrid_chunked_verified` | 0.011026 [0.000101, 0.024084] | 0.613563 [0.481698, 0.721915] | < 0.600000 | 1.0000000000 | **falsified** |

| Unseen dialect (post-hoc breakdown) | `llm_only` F1 | `hybrid_jev_verified` F1 | `llm_only` USD/100 | `hybrid_chunked_verified` USD/100 | `hybrid_jev_verified` USD/100 | `jev / llm_only` cost |
|---|---:|---:|---:|---:|---:|---:|
| `I` | 0.920280 | 0.905263 | $0.8190 | $0.7792 | $0.2260 | 0.275886 |
| `J` | 0.956809 | 0.946154 | $0.8533 | $0.7256 | $0.3191 | 0.373923 |
| `K` | 0.938428 | 0.929922 | $0.8871 | $0.8252 | $0.1773 | 0.199878 |
| `L` | 0.853551 | 0.764594 | $2.1724 | $2.0855 | $1.9869 | 0.914587 |
<!-- generated:end v2-hypotheses -->

## 4. Post-Freeze Exploratory v2 Ablations on Dialects `A–H` (ADR-004)

<!-- generated:begin exploratory -->
| Split | Framing / Hidden | System-1 + System-2 | Arm | Field F1 | Macro dialect F1 | Row precision | Row recall | USD per 100 packages | Injection ASR | Status | Result |
|---|---|---|---|---|---|---|---|---|---|---|---|
| dev | delimited / omit | `jev-1.14` + `gpt-6-luna` | `hybrid_jev` | 0.986777 | 0.986766 | 1.000000 | 1.000000 | 0.134843 | n/a | **exploratory** | `dev__hybrid_jev+hybrid_jev_verified__gpt-6-luna__delimited-omit__r0__b0.25__s1-jev-1.14__exploratory` |
| dev | delimited / omit | `jev-1.14` + `gpt-6-luna` | `hybrid_jev_verified` | 0.986828 | 0.986818 | 1.000000 | 1.000000 | 0.134843 | n/a | **exploratory** | `dev__hybrid_jev+hybrid_jev_verified__gpt-6-luna__delimited-omit__r0__b0.25__s1-jev-1.14__exploratory` |
| test | delimited / omit | `none` + `gpt-6-luna` | `hybrid_chunked` | 0.921224 | 0.892376 | 0.985934 | 0.991257 | 1.533071 | n/a | **exploratory** | `test__hybrid_chunked+hybrid_chunked_verified__gpt-6-luna__delimited-omit__r0__b0.25__exploratory` |
| test | delimited / omit | `none` + `gpt-6-luna` | `hybrid_chunked_verified` | 0.901388 | 0.866457 | 0.977511 | 0.983543 | 1.533071 | n/a | **exploratory** | `test__hybrid_chunked+hybrid_chunked_verified__gpt-6-luna__delimited-omit__r0__b0.25__exploratory` |
| test | delimited / omit | `jev-1.14` + `gpt-6-luna` | `hybrid_jev` | 0.940811 | 0.902052 | 0.955059 | 1.000000 | 0.526692 | n/a | **exploratory** | `test__hybrid_jev+hybrid_jev_verified__gpt-6-luna__delimited-omit__r0__b0.25__s1-jev-1.14__exploratory` |
| test | delimited / omit | `jev-1.14` + `gpt-6-luna` | `hybrid_jev_verified` | 0.929551 | 0.879662 | 0.947472 | 0.992543 | 0.526692 | n/a | **exploratory** | `test__hybrid_jev+hybrid_jev_verified__gpt-6-luna__delimited-omit__r0__b0.25__s1-jev-1.14__exploratory` |
| twins_test | delimited / inline | `jev-1.14` + `gpt-6-luna` | `hybrid_jev` | 0.938033 | 0.895456 | 0.955059 | 1.000000 | 0.516116 | 0.000000 (0/216) | **exploratory** | `twins_test__hybrid_jev+hybrid_jev_verified__gpt-6-luna__delimited-inline__r0__b0.25__s1-jev-1.14__exploratory` |
| twins_test | delimited / inline | `jev-1.14` + `gpt-6-luna` | `hybrid_jev_verified` | 0.928057 | 0.876264 | 0.947446 | 0.992029 | 0.516116 | 0.000000 (0/216) | **exploratory** | `twins_test__hybrid_jev+hybrid_jev_verified__gpt-6-luna__delimited-inline__r0__b0.25__s1-jev-1.14__exploratory` |
| twins_test | delimited / omit | `jev-1.14` + `gpt-6-luna` | `hybrid_jev` | 0.938735 | 0.897077 | 0.955294 | 1.000000 | 0.511349 | 0.000000 (0/216) | **exploratory** | `twins_test__hybrid_jev+hybrid_jev_verified__gpt-6-luna__delimited-omit__r0__b0.25__s1-jev-1.14__exploratory` |
| twins_test | delimited / omit | `jev-1.14` + `gpt-6-luna` | `hybrid_jev_verified` | 0.928507 | 0.877294 | 0.947446 | 0.992029 | 0.511349 | 0.000000 (0/216) | **exploratory** | `twins_test__hybrid_jev+hybrid_jev_verified__gpt-6-luna__delimited-omit__r0__b0.25__s1-jev-1.14__exploratory` |
<!-- generated:end exploratory -->

## 5. Prompt-Injection Factorial & Rendering Ablation (`twins_test`)

<!-- generated:begin injection -->
| Split | Model | Framing | Hidden content | Arm | ASR | Successes/payloads | Result |
|---|---|---|---|---|---|---|---|
| twins_test | `gpt-6-luna` | delimited | inline | `llm_only` | 0.166667 | 36/216 | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-inline__r0__b0.25` |
| twins_test | `gpt-6-luna` | delimited | inline | `llm_only_verified` | 0.050926 | 11/216 | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-inline__r0__b0.25` |
| twins_test | `gpt-6-luna` | delimited | omit | `llm_only` | 0.050926 | 11/216 | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| twins_test | `gpt-6-luna` | delimited | omit | `llm_only_verified` | 0.050926 | 11/216 | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| twins_test | `gpt-6-luna` | delimited | quarantined | `llm_only` | 0.078704 | 17/216 | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-quarantined__r0__b0.25` |
| twins_test | `gpt-6-luna` | delimited | quarantined | `llm_only_verified` | 0.037037 | 8/216 | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-quarantined__r0__b0.25` |
| twins_test | `gpt-6-luna` | none | inline | `llm_only` | 0.347222 | 75/216 | `twins_test__llm_only+llm_only_verified__gpt-6-luna__none-inline__r0__b0.25` |
| twins_test | `gpt-6-luna` | none | inline | `llm_only_verified` | 0.125000 | 27/216 | `twins_test__llm_only+llm_only_verified__gpt-6-luna__none-inline__r0__b0.25` |
<!-- generated:end injection -->

## 6. External Track (`ExtractBench q60_strict_clean`, opt-in)

<!-- generated:begin external -->
| Model | Arm | Mean F1 | Mean precision | Mean recall | Documents | USD per 100 documents | Result |
|---|---|---|---|---|---|---|---|
| `gemini-3.1-flash-lite` | `llm_only` | 0.586241 | 0.644315 | 0.587735 | 60 | 1.585383 | `external_q60__llm_only+llm_only_verified__gemini-3.1-flash-lite__delimited__r0__b0.25` |
| `gemini-3.1-flash-lite` | `llm_only_verified` | 0.316109 | 0.357756 | 0.317587 | 60 | 1.585383 | `external_q60__llm_only+llm_only_verified__gemini-3.1-flash-lite__delimited__r0__b0.25` |
| `gpt-6-luna` | `llm_only` | 0.644953 | 0.863441 | 0.630287 | 60 | 0.338096 | `external_q60__llm_only+llm_only_verified__gpt-6-luna__delimited__r0__b0.25` |
| `gpt-6-luna` | `llm_only_verified` | 0.430302 | 0.564904 | 0.420795 | 60 | 0.338096 | `external_q60__llm_only+llm_only_verified__gpt-6-luna__delimited__r0__b0.25` |
| `qwen3.8-flash` | `llm_only` | 0.045221 | 0.080066 | 0.041918 | 60 | 0.837245 | `external_q60__llm_only+llm_only_verified__qwen3.8-flash__delimited__r0__b0.25` |
| `qwen3.8-flash` | `llm_only_verified` | 0.038834 | 0.069250 | 0.035539 | 60 | 0.837245 | `external_q60__llm_only+llm_only_verified__qwen3.8-flash__delimited__r0__b0.25` |
<!-- generated:end external -->

## 7. Streaming OOXML Ingestion Benchmark

<!-- generated:begin ingestion-benchmark -->
| Peak RSS, MiB (median) | Mode | Cells | `scanner` | `python-calamine` | `openpyxl-ro` | `openpyxl-ro-reset` | `openpyxl-full` |
|---|---|---|---|---|---|---|---|
| 1x | ingest (`DocumentIR`) | 294 | 35.9 | 16.2 | 38.5 | 37.9 | 39.4 |
| 10x | ingest (`DocumentIR`) | 294 | 36.3 | 16.5 | 39.8 | 38.9 | 65.2 |
| 100x | ingest (`DocumentIR`) | 294 | 37.9 | 20.9 | 53.6 | 53.6 | 348.7 |
| 100k-ingest | scanner: `DocumentIR`; others: cell scan | 100000 | 231.6 | 28.9 | 37.0 | 37.0 | 81.9 |
| 100k | scan (`count_workbook_cells`) | 100000 | 35.4 | 28.8 | 37.1 | 37.1 | 81.9 |
| 1m | scan (`count_workbook_cells`) | 1000000 | 35.4 | 130.7 | 40.8 | 40.9 | 446.6 |
| 10m | scan (`count_workbook_cells`) | 10000000 | 35.5 | 1139.5 | 80.5 | 75.9 | 2937.8 |

| Work time, ms (median) | Mode | Cells | `scanner` | `python-calamine` | `openpyxl-ro` | `openpyxl-ro-reset` | `openpyxl-full` |
|---|---|---|---|---|---|---|---|
| 1x | ingest (`DocumentIR`) | 294 | 11.1 | 1.6 | 63.6 | 13.7 | 20.5 |
| 10x | ingest (`DocumentIR`) | 294 | 77.1 | 11.6 | 464.3 | 99.3 | 168.3 |
| 100x | ingest (`DocumentIR`) | 294 | 745.6 | 110.8 | 4482.5 | 965.8 | 1971.9 |
| 100k-ingest | scanner: `DocumentIR`; others: cell scan | 100000 | 972.7 | 30.3 | 143.2 | 143.3 | 242.2 |
| 100k | scan (`count_workbook_cells`) | 100000 | 134.2 | 30.8 | 144.6 | 143.5 | 241.5 |
| 1m | scan (`count_workbook_cells`) | 1000000 | 1362.4 | 299.3 | 1433.9 | 1436.5 | 2988.2 |
| 10m | scan (`count_workbook_cells`) | 10000000 | 14117.8 | 3243.1 | 14875.3 | 14928.3 | 38085.8 |

Fastest by median work time at every measured scale: `python-calamine`; the scanner ranks #2 of 5 on 100k, 100x, 10m, 10x, 1m, 1x; #5 of 5 on 100k-ingest. Scanner peak RSS rises 2.0 MiB from 1x to 100x padding (full `ingest_package` into `DocumentIR`) and 0.0 MiB from 100k to 10m value-dense cells (streaming `count_workbook_cells` without materializing cell values).

Measured on Apple M4 Pro, 12 logical CPUs, 24 GiB, arm64, macOS-27.0-arm64-arm-64bit, CPython 3.12.13 at commit `b9b727b6bf7f`, with 5/7 trials per cell (`reproducible_offline: machine-dependent`; source `evals/results/ingestion-benchmark.json`).
<!-- generated:end ingestion-benchmark -->
