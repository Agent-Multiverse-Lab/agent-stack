import { useEffect, useRef } from "react";

// 固定曲线让主题切换和窗口缩放保持同一构图。圆头虚线沿原路径移动，静止时也有节点。
const strands = Array.from({ length: 40 }, (_, index) => {
  const offset = index - 20;
  const spread = offset * (index % 5 === 0 ? 12 : 6);
  return {
    path: `M-80 ${490 + spread} C280 ${925 - spread}, 1130 ${860 + spread}, 1520 ${-80 + spread * 1.7}`,
    opacity: 0.08 + (index % 6) * 0.016,
    start: -((index * 137.51) % 287),
  };
});

export function KnowledgeFlow({ engaged, motion }: { engaged: boolean; motion: boolean }) {
  const flow = useRef<SVGSVGElement>(null);
  useEffect(() => {
    const svg = flow.current;
    if (!svg || !motion) return;
    const move = (event: PointerEvent) => {
      svg.style.translate = `${(event.clientX / window.innerWidth - 0.5) * 16}px ${(event.clientY / window.innerHeight - 0.5) * 12}px`;
    };
    const reset = () => { svg.style.translate = ""; };
    window.addEventListener("pointermove", move, { passive: true });
    document.documentElement.addEventListener("pointerleave", reset);
    return () => {
      reset();
      window.removeEventListener("pointermove", move);
      document.documentElement.removeEventListener("pointerleave", reset);
    };
  }, [motion]);

  return (
    <div
      aria-hidden="true"
      className="pointer-events-none absolute inset-0 -z-10 overflow-hidden text-primary [mask-image:radial-gradient(ellipse_50%_44%_at_50%_42%,transparent_45%,currentColor)]"
    >
      <svg
        ref={flow}
        viewBox="0 0 1440 900"
        preserveAspectRatio="none"
        fill="none"
        stroke="currentColor"
        className="absolute -inset-[3%] size-[106%] motion-safe:transition-[translate,opacity] motion-safe:duration-700 data-[engaged=true]:opacity-45"
        data-engaged={engaged}
      >
        {strands.map(({ path, opacity, start }, index) => (
          <g key={path}>
            <path d={path} opacity={opacity} strokeWidth={0.75} vectorEffect="non-scaling-stroke" />
            {index % 2 === 0 && (
              <path
                d={path}
                pathLength={1000}
                strokeLinecap="round"
                strokeWidth={index % 6 === 0 ? 4 : 2.5}
                strokeDasharray="0.01 287"
                strokeDashoffset={start}
                opacity={0.5}
                vectorEffect="non-scaling-stroke"
              >
                {motion && (
                  <animate
                    attributeName="stroke-dashoffset"
                    from={start}
                    to={start - 287.01}
                    dur={`${42 + index}s`}
                    repeatCount="indefinite"
                  />
                )}
              </path>
            )}
          </g>
        ))}
      </svg>
    </div>
  );
}
