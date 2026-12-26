import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from "react"

import { Button } from "@/components/ui/button"
import { useTranslation } from "@/i18n"
import exampleMapUrl from "../assets/example-map.svg"
import type { MapCanvasHandle, MapCanvasProps } from "./MapCanvas"

const width = 1400
const height = 1100
const initialCenter: [number, number] = [width / 2, height / 2]

function getBaseScale(containerW: number, containerH: number) {
  if (containerW <= 0 || containerH <= 0) return 0
  return Math.max(containerW / width, containerH / height)
}

function clampCenter(
  center: [number, number],
  scale: number,
  containerW: number,
  containerH: number,
): [number, number] {
  const baseScale = getBaseScale(containerW, containerH)
  const halfWidth = baseScale > 0 ? containerW / (2 * baseScale * scale) : width / (2 * scale)
  const halfHeight = baseScale > 0 ? containerH / (2 * baseScale * scale) : height / (2 * scale)
  return [
    Math.min(width - halfWidth, Math.max(halfWidth, center[0])),
    Math.min(height - halfHeight, Math.max(halfHeight, center[1])),
  ]
}

function project([longitude, latitude]: [number, number]): [number, number] {
  const mercator = (value: number) => Math.log(Math.tan(Math.PI / 4 + value * Math.PI / 360))
  return [(longitude - 120.08) / 0.14 * width, (mercator(30.30) - mercator(latitude)) / (mercator(30.30) - mercator(30.18)) * height]
}

export const MapExampleCanvas = forwardRef<MapCanvasHandle, MapCanvasProps>(function MapExampleCanvas(
  { places, selectedId, reload, onSelect, onStatus }, ref,
) {
  const { t } = useTranslation()
  const [view, setView] = useState({ center: initialCenter, scale: 1 })
  const [size, setSize] = useState({ width: 0, height: 0 })
  const sizeRef = useRef(size)
  sizeRef.current = size
  const container = useRef<HTMLDivElement>(null)
  const imgRef = useRef<HTMLImageElement>(null)
  const drag = useRef<{ x: number; y: number; center: [number, number]; moved: boolean } | null>(null)

  const zoomAt = useCallback((amount: number, clientX?: number, clientY?: number) => {
    setView((previous) => {
      const nextScale = Math.min(4, Math.max(1, previous.scale * 2 ** (amount / 2)))
      const bounds = container.current?.getBoundingClientRect()
      const containerW = bounds?.width || sizeRef.current.width
      const containerH = bounds?.height || sizeRef.current.height
      const baseScale = getBaseScale(containerW, containerH)
      let nextCenter = previous.center

      if (bounds && baseScale > 0 && clientX !== undefined && clientY !== undefined) {
        const offsetX = clientX - bounds.left - bounds.width / 2
        const offsetY = clientY - bounds.top - bounds.height / 2
        const svgX = previous.center[0] + offsetX / (baseScale * previous.scale)
        const svgY = previous.center[1] + offsetY / (baseScale * previous.scale)
        nextCenter = [
          svgX - offsetX / (baseScale * nextScale),
          svgY - offsetY / (baseScale * nextScale),
        ]
      }

      return {
        center: clampCenter(nextCenter, nextScale, containerW, containerH),
        scale: nextScale,
      }
    })
  }, [])

  useImperativeHandle(ref, () => ({
    zoom: (amount) => zoomAt(amount),
    reset: () => setView({ center: initialCenter, scale: 1 }),
    focus: (coordinate) => setView({
      center: clampCenter(project(coordinate), 2, sizeRef.current.width, sizeRef.current.height),
      scale: 2,
    }),
  }), [zoomAt])

  useEffect(() => {
    const element = container.current
    if (!element) return
    const updateSize = () => {
      const rect = element.getBoundingClientRect()
      setSize((prev) => (prev.width === rect.width && prev.height === rect.height ? prev : { width: rect.width, height: rect.height }))
      if (rect.width > 0 && rect.height > 0) {
        setView((prev) => ({
          ...prev,
          center: clampCenter(prev.center, prev.scale, rect.width, rect.height),
        }))
      }
    }
    updateSize()
    const resize = new ResizeObserver(updateSize)
    resize.observe(element)
    return () => resize.disconnect()
  }, [])

  useEffect(() => {
    const img = imgRef.current
    if (img?.complete) {
      onStatus(img.naturalWidth > 0 ? "ready" : "error")
      return
    }
    onStatus("loading")
  }, [onStatus, reload])

  const baseScale = getBaseScale(size.width, size.height)
  const surfaceStyle = baseScale > 0
    ? {
        width: `${width * baseScale * view.scale}px`,
        height: `${height * baseScale * view.scale}px`,
        left: `${size.width / 2 - view.center[0] * baseScale * view.scale}px`,
        top: `${size.height / 2 - view.center[1] * baseScale * view.scale}px`,
      }
    : {
        width: `${view.scale * 100}%`,
        height: `${view.scale * 100}%`,
        left: `${50 - view.center[0] / width * view.scale * 100}%`,
        top: `${50 - view.center[1] / height * view.scale * 100}%`,
      }

  return <div ref={container} className="absolute inset-0 touch-none overflow-hidden cursor-grab active:cursor-grabbing"
    onWheel={(event) => {
      if (event.deltaY === 0) return
      const step = Math.max(-1, Math.min(1, -event.deltaY / 240))
      zoomAt(step, event.clientX, event.clientY)
    }}
    onDoubleClick={(event) => {
      if ((event.target as HTMLElement).closest("button")) return
      zoomAt(1, event.clientX, event.clientY)
    }}
    onPointerDown={(event) => {
      if ((event.target as HTMLElement).closest("button")) return
      drag.current = { x: event.clientX, y: event.clientY, center: view.center, moved: false }
      event.currentTarget.setPointerCapture(event.pointerId)
    }}
    onPointerMove={(event) => {
      const start = drag.current
      const bounds = container.current?.getBoundingClientRect()
      if (!start || !bounds) return
      const dx = event.clientX - start.x
      const dy = event.clientY - start.y
      if (Math.abs(dx) + Math.abs(dy) > 4) start.moved = true
      const activeBaseScale = getBaseScale(bounds.width, bounds.height)
      setView((previous) => {
        const nextCenter: [number, number] = activeBaseScale > 0
          ? [
              start.center[0] - dx / (activeBaseScale * previous.scale),
              start.center[1] - dy / (activeBaseScale * previous.scale),
            ]
          : [
              start.center[0] - dx / Math.max(bounds.width, 1) * width / previous.scale,
              start.center[1] - dy / Math.max(bounds.height, 1) * height / previous.scale,
            ]
        return {
          ...previous,
          center: clampCenter(nextCenter, previous.scale, bounds.width, bounds.height),
        }
      })
    }}
    onPointerUp={(event) => {
      if (drag.current && !drag.current.moved) onSelect(null)
      drag.current = null
      if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId)
    }}
    onPointerCancel={() => { drag.current = null }}
  >
    <div className="absolute" style={surfaceStyle}>
      <img ref={imgRef} key={reload} src={exampleMapUrl} alt="" draggable={false} className="map-example-img pointer-events-none absolute inset-0 h-full w-full object-cover" onLoad={() => onStatus("ready")} onError={() => onStatus("error")} />
      {places.map((place, index) => {
        const [x, y] = project(place.coordinate)
        return <Button key={place.id} variant="outline" size="icon" className="map-marker absolute -translate-x-1/2 -translate-y-1/2" style={{ left: `${x / width * 100}%`, top: `${y / height * 100}%` }} aria-label={t("Select {{name}}", { name: t(place.name) })} aria-pressed={selectedId === place.id} onClick={(event) => { event.stopPropagation(); onSelect(place.id) }}>{index + 1}</Button>
      })}
    </div>
  </div>
})
