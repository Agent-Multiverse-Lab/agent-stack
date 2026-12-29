---
name: earth-observation
description: 用 Earth-Agent 工具计算 NDVI、NDWI、NDBI、单波段统计量、线性趋势、Mann-Kendall 检验和 Sen 斜率。
---

# 地球观测分析

只处理用户指定且当前会话可访问的工作区文件或观测序列。先确认波段名称、采集日期、物理量、缩放因子和空间配准。每个文件最大 8 MiB，最多 400 万像素，输入为单波段。没有地理参考时请明确说明无法从文件验证配准。普通 RGB 图无法提供近红外或短波红外数据。

| 工具 | 输入与含义 |
| --- | --- |
| `earth_ndvi` | `nir` 近红外和 `red` 红光，用于植被指数 |
| `earth_ndwi` | `nir` 近红外和 `swir` 短波红外，采用 Earth-Agent 的植被含水指数定义 |
| `earth_ndbi` | `swir` 短波红外和 `nir` 近红外，用于建成区指数 |
| `earth_statistics` | `image` 单波段路径，可填 `threshold`，输出严格超过阈值的有效像素比例 |
| `earth_linear_trend` | `y` 为观测值，可填等长时间坐标 `x`，斜率单位取决于时间轴 |
| `earth_mann_kendall` | `x` 为时间有序的观测值。报告双侧 p 值、tau 和方向，说明短序列、季节性或自相关的影响 |
| `earth_sens_slope` | `x` 为等时间间隔的有序观测值。返回每一步的稳健斜率 |

工具前缀取决于部署，以当前可用名称为准。数列工具直接调用。处理工作区图片时使用 `call_image_mcp`，在 `files` 填写单波段路径，统计阈值放到 `arguments`。例如计算 NDVI 时使用以下参数。

```json
{"tool_name":"earth_ndvi","files":{"nir":"/workspace/nir.tif","red":"/workspace/red.tif"}}
```

指数输出为浮点 TIFF 和 JSON。忽略 NoData 与分母接近零的像素。可将 `images` 中的输出路径交给 `earth_statistics` 统计。做多期趋势分析前，核对区域、有效像素和日期是否可比，按时间排序。数列长度限 2 至 1024。引用实际执行结果与文件路径，不把统计相关性解释为因果关系。
