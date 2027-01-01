---
name: yolo-vision
description: 使用 YOLO26 检测物体、输出街景语义分割掩膜或对整图分类。支持同一输入对比 Nano 和 Small。
---

# 工作区图像分析

先确认图片已保存到本次会话可访问的 `/workspace/` 路径。只使用用户指定的文件。仅有聊天附件时先通过工作区另存功能生成文件。每张图不超过 8 MiB 和 800 万像素。确认当前工具列表包含所需的 MCP 服务。

| 目的 | 工具 | 两个模型标识 |
| --- | --- | --- |
| 按 COCO 类别定位或计数 | `yolo_det_detect` | `yolo26n`、`yolo26s` |
| 按 Cityscapes 类别统计街景像素 | `yolo_sem_segment` | `yolo26n-sem`、`yolo26s-sem` |
| 按 ImageNet 类别判断主要内容 | `yolo_cls_classify` | `yolo26n-cls`、`yolo26s-cls` |

服务前缀取决于部署，以上名称为示例。始终使用本轮实际工具名。

1. 通过 `call_image_mcp` 发送工作区图片。把目标工具完整名称放在 `tool_name`，图片路径放在 `files.image`，模型与阈值放在 `arguments`。示例调用参数如下。

   ```json
   {"tool_name":"yolo_det_detect","files":{"image":"/workspace/bus.jpg"},"arguments":{"model":"yolo26n","confidence":0.25}}
   ```

   默认使用 Nano。用户要求对比时，两次使用相同图片和阈值，显式指定不同的 `model`。
2. 检测坐标为校正 EXIF 方向后原图的像素 xyxy。报告阈值和返回上限。如果 `truncated` 为真，读取 `report_path` 获取完整坐标。
3. 分割图像素值是类别 ID，颜色仅用于预览。分类对图像中心裁剪。不要据整图分类推断目标数量，像素占比不能直接换算地表面积。
4. 返回模型名和 `images`、`report_path` 中的实际路径。需要展示时使用 `present_artifacts` 或将路径返回给父 Agent。服务失败时报告失败，避免虚构结果。

上述模型适合验证工具链。专业遥感目标、地表覆盖分类和变化检测需要单独验证相应的模型与数据集。
