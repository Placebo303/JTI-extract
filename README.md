# JTI-extract

从 Swabian TimeTagger 的 `.ttbin` 原始时间标签提取 **raw-aligned JTI**（joint time-intensity）绝对计数矩阵。

程序只做全局延时校准、全局 residual-delay 窗配对和同帧边缘保护分箱；不做 ROI 筛选、多峰拆分、comb line 重排或背景扣除。加 `--compute-svd` 时另外给出 Schmidt-like `K` 和 `purity`。

## 安装

需要 Python ≥ 3.9、`numpy`，以及 Swabian TimeTagger 自带的 Python API（不在 PyPI 上）。

```bash
python -m pip install -e ".[plotting]"
```

`[plotting]` 用于安装 `matplotlib` 以生成 PNG；不装也能计算矩阵，但写 PNG 时会报错。若 `import TimeTagger` 失败，把 TimeTagger 安装目录下的 `driver/python` 加入 `PYTHONPATH`。

## 使用

```bash
jti-raw-aligned \
  --ttbin "D:/Data/FP1/example.1.ttbin" \
  --raw-ch-a-id 1 --raw-ch-b-id 3 \
  --binwidth-ps 40 --dimensions 80 --guard-bins 2 \
  --compute-svd \
  --out jti_out/fp1_set1
```

也可以用 `python -m jti_extract` 代替 `jti-raw-aligned`。完整参数见 `jti-raw-aligned --help`。

- `--ttbin` 指向有数据的 `.1.ttbin` 文件，不要指向 0 字节的占位文件。
- 通道号按采集时的实际通道填写；默认 `--raw-ch-a-id 2`、`--raw-ch-b-id 3`。例如 DF776.348 数据是 1 / 3。
- 先小样本试跑可加 `--max-events 200000`，但样本太小时自动延时可能不可信。

### 延时校准

不指定延时时，程序从两路时间标签的互相关自动估计全局 B 通道延时 `tau_align_ps`，并检查搜索窗内配对数、峰显著性和峰是否贴近搜索窗边缘。不满足可信条件时会报错退出、不写结果；此时改用显式延时或提供峰表：

```bash
# 显式延时（整数 ps，最优先）
jti-raw-aligned --ttbin data.1.ttbin --tau-align-ps -130 --out out_tau130

# 峰表：CSV 至少包含 delay_ps、counts，取 counts 最大的有效行
jti-raw-aligned --ttbin data.1.ttbin --peaks-csv peaks.csv --out out_peaks
```

自动估计给出多个接近等高的峰时，只会在 metadata 里记录候选位置；跨样本比较时建议固定 `--tau-align-ps`。实际应用的 `tau_align_ps` 会四舍五入到整数 ps，原始值保存在 metadata 的 `tau_align_ps_exact`。

### residual-delay 窗

只保留修正后满足 `delay_min_ps ≤ t_B - tau_align_ps - t_A ≤ delay_max_ps` 的配对。

- 同时给 `--delay-min-ps` 和 `--delay-max-ps`：使用显式上下界。
- 给 `--delay-window-ps W`：使用 `中心 ± W`。
- 都不给：中心 0 ps，半宽为 `dimensions * binwidth_ps // 2 - guard_bins * binwidth_ps`。
- 加 `--auto-delay-range`：把窗中心移到实测 residual 峰；探测结果不可信时保持中心 0 ps 并告警。

### 常用参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `--ttbin` / `--out` | 必填 | 输入 `.1.ttbin` / 输出目录 |
| `--raw-ch-a-id` / `--raw-ch-b-id` | 2 / 3 | A、B 通道号 |
| `--binwidth-ps` | 20 | JTI bin 宽度（ps） |
| `--dimensions` | 128 | JTI 维度 N；frame period = N × binwidth |
| `--guard-bins` | 2 | 帧边缘保护 bin 数 |
| `--frame-origin-ps` | 0 | 帧原点（整数 ps） |
| `--tau-align-ps` | 无 | 显式全局 B 通道延时 |
| `--peaks-csv` | 无 | 用 `delay_ps`、`counts` 峰表确定延时 |
| `--tau-auto` | 关 | 即使给了 `--peaks-csv` 也强制自动估计 |
| `--delay-min-ps` / `--delay-max-ps` | 自动 | residual-delay 窗上下界 |
| `--delay-window-ps` | 无 | 窗半宽简写 |
| `--auto-delay-range` | 关 | 按实测 residual 峰自动居窗 |
| `--compute-svd` | 关 | 计算 K/purity，额外写出 `summary.csv` |
| `--max-events` | 全部 | 最多读取的原始事件记录数 |

## 输出

所有文件写到 `--out` 指定的目录：

| 文件 | 内容 |
|---|---|
| `H_raw_aligned.csv` | 矩阵 CSV，第一行/列为 `0..N-1` 索引；`H[i,j]` 中 `i` 为 A 通道时间 bin（行），`j` 为 B 通道时间 bin（列） |
| `H_raw_aligned.npz` | `jti_counts`（`(N, N)` 矩阵）及 `dimension`、`bin_width_ps`、`frame_origin_ps`、`tau_align_ps`、`delay_min_ps`、`delay_max_ps`、`guard_bins` |
| `H_raw_aligned.png` | 热图（需要 matplotlib） |
| `residual_tau_histogram.csv` / `.png` | 配对后的 residual-delay 直方图，PNG 中虚线标出 0 ps |
| `raw_aligned_meta.json` | 元数据：实际应用的 `tau_align_ps`、`tau_align_source`、`tau_auto`、延时窗、计数与对角线诊断、`count_balance_error` 等 |
| `summary.csv` | 仅 `--compute-svd` 时写出：`K_raw_aligned`、`purity`、`lambda1/2/3`、累积权重等 |
| `_tag_cache/tags_cache_ch{A}_ch{B}.npz` | 解析后的时间标签缓存，可删除，下次运行自动重建 |

运行后可先检查 `raw_aligned_meta.json`：`count_balance_error` 应为 0；`tau_auto.trusted` 表示自动延时是否通过可信性检查。
