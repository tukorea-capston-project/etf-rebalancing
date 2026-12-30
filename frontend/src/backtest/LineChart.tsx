import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { day } from "../shared/format";
import { layout, nearest, type Point } from "./chart";

const HEIGHT = 240;

interface Props {
  name: string;
  points: Point[];
  other?: { name: string; values: number[] }; // points와 같은 날짜의 값
  format: (value: number) => string; // 날짜 옆의 값
  formatTick: (value: number) => string;
  zero?: boolean; // 세로축에 0을 넣을지
}

export function LineChart({
  name,
  points,
  other,
  format,
  formatTick,
  zero = true,
}: Props) {
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(720);
  const [active, setActive] = useState<number | null>(null);

  useLayoutEffect(() => {
    if (!box.current) return;
    const observer = new ResizeObserver(([entry]) =>
      setWidth(Math.max(entry.contentRect.width, 240)),
    );
    observer.observe(box.current);
    return () => observer.disconnect();
  }, []);

  const size = useMemo(
    () => ({ width, height: HEIGHT, left: 60, right: 16, top: 12, bottom: 28 }),
    [width],
  );
  const plot = useMemo(
    () => layout(points, size, zero, other?.values),
    [points, size, zero, other],
  );
  const last = points.length - 1;
  const at = active ?? last;
  const shown = points[at];

  return (
    <figure className="chart" ref={box}>
      <figcaption aria-live="polite">
        {day(shown[0])}{" "}
        {other && (
          <>
            <i />
            {name}{" "}
          </>
        )}
        <b>{format(shown[1])}</b>
        {other && (
          <>
            {" "}
            <i className="other" />
            {other.name} <b>{format(other.values[at])}</b>
          </>
        )}
      </figcaption>
      <svg
        width={width}
        height={HEIGHT}
        role="img"
        tabIndex={0}
        aria-label={`${name} 선 차트. 마지막 값 ${format(points[last][1])}${other ? `, ${other.name} ${format(other.values[last])}` : ""}. 좌우 화살표로 날짜를 옮깁니다.`}
        onPointerMove={(e) => {
          const left = e.currentTarget.getBoundingClientRect().left;
          setActive(nearest(plot.xs, e.clientX - left));
        }}
        onPointerLeave={() => setActive(null)}
        onBlur={() => setActive(null)}
        onKeyDown={(e) => {
          const step = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
          if (!step) return;
          e.preventDefault();
          setActive((i) => Math.min(Math.max((i ?? last) + step, 0), last));
        }}
      >
        {plot.yTicks.map((t) => (
          <g key={t.value}>
            <line
              x1={size.left}
              x2={width - size.right}
              y1={t.y}
              y2={t.y}
              className={t.value === 0 ? "axis" : "grid"}
            />
            <text x={size.left - 8} y={t.y + 4} textAnchor="end">
              {formatTick(t.value)}
            </text>
          </g>
        ))}
        {plot.xTicks.map((t) => (
          <text key={t.label} x={t.x} y={HEIGHT - 8} textAnchor="middle">
            {t.label}
          </text>
        ))}
        {other && <path d={plot.otherPath} className="line other" />}
        <path d={plot.path} className="line" />
        {active !== null && (
          <line
            x1={plot.xs[active]}
            x2={plot.xs[active]}
            y1={size.top}
            y2={HEIGHT - size.bottom}
            className="axis"
          />
        )}
        {other && (
          <circle
            cx={plot.xs[at]}
            cy={plot.otherYs[at]}
            r={5}
            className="other"
          />
        )}
        <circle cx={plot.xs[at]} cy={plot.ys[at]} r={5} />
      </svg>
    </figure>
  );
}
