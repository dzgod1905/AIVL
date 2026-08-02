"use client";

import { PanelResizeHandle } from "react-resizable-panels";
import clsx from "clsx";

interface ResizeHandleProps {
  direction: "horizontal" | "vertical";
}

export default function ResizeHandle({
  direction,
}: ResizeHandleProps) {
  const horizontal = direction === "horizontal";

  return (
    <PanelResizeHandle
      className={clsx(
        "group relative shrink-0",
        horizontal
          ? "w-2 cursor-col-resize"
          : "h-2 cursor-row-resize"
      )}
    >
      {horizontal ? (
        <>
          {/* vùng hover */}
          <div className="absolute inset-0" />

          {/* đường kẻ */}
          <div className="absolute left-1/2 top-0 bottom-0 w-px -translate-x-1/2 bg-zinc-700 transition-colors group-hover:bg-sky-500 group-data-[resize-handle-state=drag]:bg-sky-400" />
        </>
      ) : (
        <>
          {/* vùng hover */}
          <div className="absolute inset-0" />

          {/* đường kẻ */}
          <div className="absolute top-1/2 left-0 right-0 h-px -translate-y-1/2 bg-zinc-700 transition-colors group-hover:bg-sky-500 group-data-[resize-handle-state=drag]:bg-sky-400" />
        </>
      )}
    </PanelResizeHandle>
  );
}