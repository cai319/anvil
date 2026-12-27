import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type MutableRefObject,
  type ReactNode,
  type UIEvent,
} from "react";
import { DEFAULT_VIRTUAL_OVERSCAN, virtualWindow } from "../data/listWindow";

export interface VirtualListProps<T> {
  items: readonly T[];
  /** Render a prefix without copying it, e.g. up to the replay cursor. */
  itemCount?: number;
  /** Estimated fixed row height used for viewport math; rows keep natural height. */
  itemHeight: number;
  overscan?: number;
  className?: string;
  rowClassName?: string | ((item: T, index: number) => string);
  getKey: (item: T, index: number) => string;
  renderItem: (item: T, index: number) => ReactNode;
  /** Rendered when `items` is empty. */
  empty?: ReactNode;
  /** Rendered after the virtual rows (outside the spacer model). */
  footer?: ReactNode;
  ariaLabel?: string;
  /** Viewport height used before measurement and during server rendering. */
  defaultViewportHeight?: number;
  /** Optional external ref to the scroll container (e.g. for scroll-to-bottom). */
  containerRef?: MutableRefObject<HTMLDivElement | null>;
  onScroll?: (event: UIEvent<HTMLDivElement>) => void;
  style?: CSSProperties;
}

/**
 * 无依赖的轻量滚动虚拟列表（#490）。
 *
 * 只渲染视口附近的行，其余用上下 spacer 占位；行高按 estimate 定位但保留
 * 自然高度，因此聊天/回放等高度不一的条目不会被裁剪。
 */
export function VirtualList<T>({
  items,
  itemCount = items.length,
  itemHeight,
  overscan = DEFAULT_VIRTUAL_OVERSCAN,
  className,
  rowClassName,
  getKey,
  renderItem,
  empty,
  footer,
  ariaLabel,
  defaultViewportHeight = 480,
  containerRef,
  onScroll,
  style,
}: VirtualListProps<T>) {
  const [scrollTop, setScrollTop] = useState(0);
  const [viewportHeight, setViewportHeight] = useState(
    defaultViewportHeight > 0 ? defaultViewportHeight : 480,
  );
  const localRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const el = localRef.current;
    if (!el) return undefined;
    const measure = () => {
      // jsdom / hidden containers report 0; keep the fallback estimate.
      if (el.clientHeight > 0) setViewportHeight(el.clientHeight);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const setContainer = (node: HTMLDivElement | null) => {
    localRef.current = node;
    if (containerRef) containerRef.current = node;
  };

  const total = Math.min(items.length, Math.max(0, Math.floor(itemCount) || 0));
  const range = useMemo(() => virtualWindow({
    total,
    scrollTop,
    viewportHeight,
    itemHeight,
    overscan,
  }), [total, scrollTop, viewportHeight, itemHeight, overscan]);

  const rows = useMemo(
    () => items.slice(range.start, range.end),
    [items, range.start, range.end],
  );

  const handleScroll = (event: UIEvent<HTMLDivElement>) => {
    setScrollTop(event.currentTarget.scrollTop);
    onScroll?.(event);
  };

  return (
    <div
      ref={setContainer}
      className={className ? `virtual-list ${className}` : "virtual-list"}
      style={{ overflowY: "auto", ...style }}
      onScroll={handleScroll}
      aria-label={ariaLabel}
      data-virtual-total={total}
    >
      <div
        className="virtual-list-body"
        style={{ minHeight: range.totalHeight }}
      >
        {range.offsetTop > 0 && (
          <div
            className="virtual-list-spacer"
            style={{ height: range.offsetTop }}
            aria-hidden="true"
          />
        )}
        {total === 0 && empty}
        {rows.map((item, offset) => {
          const index = range.start + offset;
          const rowClass = typeof rowClassName === "function"
            ? rowClassName(item, index)
            : rowClassName;
          return (
            <div
              key={getKey(item, index)}
              className={rowClass ? `virtual-row ${rowClass}` : "virtual-row"}
              data-virtual-row=""
              data-virtual-index={index}
            >
              {renderItem(item, index)}
            </div>
          );
        })}
        {range.offsetBottom > 0 && (
          <div
            className="virtual-list-spacer"
            style={{ height: range.offsetBottom }}
            aria-hidden="true"
          />
        )}
      </div>
      {footer}
    </div>
  );
}
