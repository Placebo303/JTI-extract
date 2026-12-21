# JTI-extract

从 Swabian TimeTagger 的 `.ttbin` 原始时间标签提取 **raw-aligned JTI 矩阵**。

整个程序只做五件事：

1. 从 `.ttbin` 读取 A、B 两个通道的光子时间标签（整数 ps）；
2. 确定并应用一个全局 B 通道延时 `tau_align_ps`；
3. 用全局 residual-delay 窗口 `[delay_min_ps, delay_max_ps]` 配对；
4. 只保留同一帧、且不落在帧边缘保护区的配对，直接累加绝对计数；
5. 写出矩阵、residual 直方图、PNG 和 metadata；可选计算 Schmidt-like `K`。

不做 per-tooth ROI 筛选、不分配 peak id、不做多峰拆分、不做 comb line 重排、不做背景扣除。

## 安装

要求 Python ≥ 3.9、`numpy`；读取 `.ttbin` 还需要 Swabian 的 TimeTagger Python API（随 TimeTagger 安装，不在 PyPI 上）。

```bash
python -m pip install -e ".[plotting]"   # 生成 PNG 需要 matplotlib
jti-raw-aligned --help
python -m jti_extract --help              # 等价的模块入口
```

`TimeTagger` 的 Python 目录通常会被安装器写进 `PYTHONPATH`。若 `import TimeTagger` 失败，把它的 `driver/python` 目录前置到 `PYTHONPATH` 再运行。没有 `[plotting]` 时计算仍会进行，但写 PNG 会报错并终止。

跑测试只需要 `pytest` 和 `numpy`，不需要安装 TimeTagger：

```bash
python -m pytest -q
```

## 快速开始

```bash
jti-raw-aligned \
  --ttbin "D:/Data/FP1/ii-DF776.348-1_2026-08-07_161354.1.ttbin" \
  --raw-ch-a-id 1 --raw-ch-b-id 3 \
  --binwidth-ps 40 --dimensions 80 --guard-bins 2 \
  --compute-svd --out jti_out/fp1_set1
```

也可以不安装直接运行：把仓库的 `src` 放到 `PYTHONPATH`，或先执行上面的 editable 安装。

- `--ttbin` 指向有数据的 `.1.ttbin` 分片，不要指向 0 字节的占位 `.ttbin`。
- 通道号必须与采集一致；`--raw-ch-a-id` / `--raw-ch-b-id` 默认 2 / 3，DF776.348（FP #1/#2）是 1 / 3。
- 只给 `--ttbin` 和 `--out` 时，延时由两路时间标签自动估计；估计不可信会直接拒绝运行，见下一节。

## 自动延时与可信性

自动估计（`tau_align_ps` 的来源优先级：显式 `--tau-align-ps` > 自动互相关 > `--peaks-csv` 最亮峰）：

1. 对搜索窗 `±tau_search_window_ps`（默认 25000 ps）内所有 A–B 配对统计 `Δt = t_B - t_A` 直方图（默认粗箱 20 ps）；
2. 用宽度 `tau_smooth_ps`（默认 300 ps）的 boxcar 平滑，取最高峰。平滑会把窄峰变成平顶：对平顶的顶部区域取中心，只有单箱极大值才做抛物线插值；偶数长度平滑核的半箱偏移已在 `locate_histogram_peak` 中修正；
3. 可信性只看**粗测峰**，必须在精修之前通过：
   - 搜索窗内 A–B 总数 ≥ 5000（`MIN_TRUSTED_PAIRS`）；
   - 粗测峰显著性 ≥ 5σ（`MIN_SIGNIFICANCE`）；
   - 峰不在搜索窗边缘（`at_search_edge == False`）。
4. 只有粗测通过后，才在粗测峰 ±`tau_refine_window_ps`（默认 300 ps）内用默认 2 ps 细分箱、环带背景中位数扣除、取该簇质心（可关 `--no-tau-refine`）。精修显著性 ≥5 时才采用精修位置；它只用于提高位置精度，**不能把一个不显著的粗测峰变成可信校准**。
5. 不可信时 `resolve_tau_alignment()` 抛 `TauCalibrationError`，CLI 退出码 2，**不会写矩阵**。改用显式 `--tau-align-ps`、可靠的 `--peaks-csv`，或增加数据量/加宽搜索窗后重试。诊断写入 `raw_aligned_meta.json` 的 `tau_auto`（含 `trusted`、`untrusted_reasons`、粗测/精修峰位与显著性）。

多个高度 ≥ 最大值 98% 的平滑峰会记录在 `tau_auto.coarse.near_equal_candidates`；梳齿/多模数据里“哪一簇是真实延时”是模式选择，跨样本比较时建议固定显式 `--tau-align-ps`。

应用前 `tau_align_ps` 会四舍五入为整数 ps。metadata 中 `tau_align_ps` 是**实际应用的整数**，`tau_align_ps_exact` 是原始/精修的精确值。

### 显式 tau 与 peaks CSV

- `--tau-align-ps -130`：最高优先级，跳过自动估计；小数如 `-23.6` 实际应用为 `-24`（metadata 会同时保留 exact）。
- `--peaks-csv file.csv`：只在没有显式 tau、没有 `--tau-auto` 时使用；CSV 至少含 `delay_ps` 和 `counts` 两列，取有限正 `counts` 最大的那一行的 `delay_ps`。纯 `delay_ps,counts` 的延时直方图 CSV 也可以直接用。显式 tau / `--tau-auto` 会短路该文件检查。
- 给了 `--peaks-csv` 但仍想比较自动估计：加 `--tau-auto`。

### residual 延时窗

- 显式窗口：`--delay-min-ps` 和 `--delay-max-ps` 必须同时给。
- 半宽简写：`--delay-window-ps W` 给出 `中心±W`。
- 都不给时：中心 0 ps，半宽 `dimensions * binwidth_ps // 2 - guard_bins * binwidth_ps`。
- `--auto-delay-range`：用同样的可信性门槛探测残余峰；可信才把窗中心移到实测残余峰，否则告警并保持中心 0 ps。给了显式 min/max 时该选项不改变窗口（但显式窗口本身不被拒绝）。窗口宽度 ≥ frame period 时会告警，跨帧剔除会很多。

## 主要参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `--ttbin` / `--out` | 必填 | `.1.ttbin` 数据分片 / 输出目录 |
| `--peaks-csv` | 无 | `delay_ps`、`counts` 峰表（可选） |
| `--tau-align-ps` | 无 | 显式全局 B 延时（ps），优先级最高 |
| `--tau-auto` | 关 | 强制用互相关（忽略 peaks CSV） |
| `--tau-search-window-ps` | 25000 | 互相关搜索半窗（ps） |
| `--tau-coarse-bin-ps` | 20 | 粗测直方图分箱（ps） |
| `--tau-smooth-ps` | 300 | 粗测 boxcar 平滑宽度（ps） |
| `--tau-refine` / `--no-tau-refine` | 开 | 是否做局部质心精修 |
| `--tau-refine-window-ps` / `--tau-refine-bin-ps` | 300 / 2 | 精修半窗 / 细分箱（ps） |
| `--raw-ch-a-id` / `--raw-ch-b-id` | 2 / 3 | TimeTagger 逻辑通道号 |
| `--binwidth-ps` | 20 | JTI bin 宽度（ps） |
| `--dimensions` | 128 | JTI 维度 `N`；frame period `= N × binwidth` |
| `--guard-bins` | 2 | 帧边缘保护 bin 数 |
| `--frame-origin-ps` | 0 | 帧原点（整数 ps） |
| `--delay-min-ps` / `--delay-max-ps` | 自动 | residual 延时窗上下界（ps） |
| `--delay-window-ps` | 无 | 半宽简写 |
| `--auto-delay-range` | 关 | 将窗中心移到可信的实测残余峰 |
| `--max-events` | 无 | 最多读取的原始文件记录数（试跑用） |
| `--chunk-size` | 50000 | 流式配对的每块 A 事件数 |
| `--compute-svd` | 关 | 计算 K/purity 并写 `summary.csv` |

完整帮助以 `jti-raw-aligned --help` 为准。非法几何参数（如 0 宽度、负 guard、同通道号）和非法窗口会在计算前给出明确错误。

## 输出

输出目录包含：

| 文件 | 内容 |
|---|---|
| `H_raw_aligned.csv` | 矩阵 CSV，第一行/第一列为 bin 索引 `i`,`j`；`H[i,j]` 中 `i`=A 通道时间箱（行），`j`=B 通道时间箱（列） |
| `H_raw_aligned.npz` | `jti_counts`、`dimension`、`bin_width_ps`、`frame_origin_ps`、`tau_align_ps`（实际应用整数）、`delay_min_ps`、`delay_max_ps`、`guard_bins` |
| `H_raw_aligned.png` | viridis 热图，lower origin，x 轴为 B bin 索引（列 j），y 轴为 A bin 索引（行 i） |
| `residual_tau_histogram.csv` | 配对后的 residual delay（A–B 修正后）直方图：`residual_tau_ps`, `counts`；与 JTI 同 bin width，统计到 `delay_max` 为止 |
| `residual_tau_histogram.png` | 同上，标注 `residual_tau = 0` |
| `raw_aligned_meta.json` | 完整、严格 JSON 的 metadata（无 `NaN`/`Infinity`） |
| `summary.csv` | 只有 `--compute-svd` 时写出；未请求时会删除同目录旧文件 |
| `_tag_cache/tags_cache_ch{A}_ch{B}.npz` | 解析后的 A/B 时间标签缓存（可删，下次自动重建） |

metadata 的常用字段：

- `tau_align_ps`（实际应用整数）、`tau_align_ps_exact`（原始/精修精确值）、`tau_align_source`（`explicit` / `auto_correlation` / `brightest_peak`）、`tau_auto`；
- `delay_min_ps`、`delay_max_ps`、`delay_span_ps`、`delay_span_exceeds_frame_period`、`delay_span_warning`、`delay_window_center_ps`、`delay_range_auto_centered`；
- `frame_origin_ps`、`binwidth_ps`、`dimension`、`frame_period_ps`、`guard_bins`；
- 计数守恒：`accepted_pairs_input = retained_in_jti + cross_frame_rejected + edge_rejected + invalid_bin`，`count_balance_error` 应为 0；
- 对角线诊断：`weighted_mean_diag_offset_ps`、`weighted_std_diag_offset_ps`、`max_diag_offset_ps` 及对应 bins 版本；
- `--compute-svd` 时追加 `K_raw_aligned`、`purity`、`n_singular_values`、`singular_values`、`lambda_weights`、`lambda1/2/3`、`lambda5_cumsum`、`lambda10_cumsum`。空矩阵（无计数）的这些指标记为 JSON `null` / 空列表，不会产生非标准 JSON。

缓存 key = ttbin 绝对路径 + 文件大小 + mtime_ns + 通道号 + `--max-events`；缓存读取或写入异常时会安全重建。`--tau-*`、`--delay-*`、`--binwidth-ps` 等参数不会让缓存失效，换 `--out`、通道或 `--max-events` 会重新解析。

## 算法与指标

- 全局修正：`t_B_corr = t_B - tau_align_ps`。
- residual：`residual_tau = t_B_corr - t_A`；只保留 `delay_min_ps <= residual_tau <= delay_max_ps` 的有序 A–B 配对（不去重）。
- 帧坐标：`u = t - frame_origin_ps`，`frame = floor(u / frame_period_ps)`，`x = u - frame * frame_period_ps`；只保留同帧配对，且 `guard_ps <= x_A, x_B < frame_period_ps - guard_ps`，其中 `guard_ps = guard_bins × binwidth_ps`。
- 累加：`i = floor(x_A / binwidth_ps)`，`j = floor(x_B / binwidth_ps)`，`H[i,j] += 1`，得到绝对计数。
- `K`：`P = H / sum(H)`，`A = sqrt(P)`，对 `A` 做 SVD 得奇异值 `s`（丢弃 `<=1e-12`），`lambda = s² / sum(s²)`，`purity = sum(lambda²)`，`K = 1 / purity`。`K` 依赖 bin 宽度、维度和噪声/背景，跨 bin 配置不可直接比较。

## 代码结构

```
pyproject.toml
src/jti_extract/
  __init__.py          版本导出
  __main__.py          python -m jti_extract 入口
  _version.py          唯一版本号来源
  cli/raw_aligned.py   参数解析、校验、退出码和主入口
  pipeline.py          一次提取的流程编排与 metadata 组装
  ttbin.py             .ttbin 读取与 npz 缓存
  tau.py               延时互相关、精修与可信性门槛
  jti.py               JTI 矩阵构造、对角线诊断、K 指标
  outputs.py           CSV/NPZ/PNG/JSON 写出
tests/
  test_tau.py          延时估计、可信门槛、优先级
  test_jti.py          矩阵/计数守恒/诊断/指标
  test_pipeline.py     主流程端到端与输出契约
  test_ttbin.py        缓存边界
  test_cli.py          参数与校验
```

旧版 `archived/`、`docs/`、旧模式脚本和兼容包装已移除；需要历史实现时从 git 历史取。实现保持单向依赖：`cli → pipeline → {ttbin, tau, jti, outputs}`，各数据模块之间不互相依赖业务层。
