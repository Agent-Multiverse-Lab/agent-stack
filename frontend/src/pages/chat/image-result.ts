import { fields, parseJson, textBlock } from "./components/tool-results/tool-output"

export interface ImagePreview {
  threadId: string
  path: string
  width: number
  height: number
}

export function deliveredImage(event: Record<string, unknown>, threadId?: string | null) {
  if (event.status !== "completed" || event.error || (threadId && event.thread_id && event.thread_id !== threadId)) return null
  const { name, output: raw } = event
  if (name !== "generate_image" && name !== "edit_image" && name !== "text_to_img_qwen_image") return null
  const wrapper = fields(raw)
  if (wrapper.status === "error" || wrapper.error) return null
  const { operation, path, width, height } = fields(parseJson(textBlock(wrapper.content ?? raw)))
  if (
    operation !== (name === "edit_image" ? "edit" : "generate") ||
    typeof path !== "string" || !/^\/workspace\/outputs\/image-[0-9a-f]{32}\.(png|jpeg|webp)$/.test(path) ||
    typeof width !== "number" || !Number.isSafeInteger(width) || width < 1 ||
    typeof height !== "number" || !Number.isSafeInteger(height) || height < 1 ||
    width * height > 20_000_000
  ) return null
  return { path, width, height }
}
