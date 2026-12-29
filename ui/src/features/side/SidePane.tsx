import { useEffect, useState, type ReactNode } from "react";
import {
  ArrowsIn,
  ArrowsInLineHorizontal,
  ArrowsOut,
  ArrowsOutLineHorizontal,
  X,
} from "@phosphor-icons/react";
import { IconButton } from "../../components/IconButton";
import { Segmented } from "../../components/Segmented";

export type SideView = "terminal" | "http";

interface SidePaneProps {
  isOpen: boolean;
  view: SideView;
  /** It takes the place of the page. */
  full: boolean;
  /** Stays mounted behind HTTP, so shells go on. */
  terminal: ReactNode;
  http: ReactNode;
  onView: (view: SideView) => void;
  onFull: (full: boolean) => void;
  onClose: () => void;
}

/** The pane beside the page, with the Shared Terminal and HTTP. */
export function SidePane({
  isOpen,
  view,
  full,
  terminal,
  http,
  onView,
  onFull,
  onClose,
}: SidePaneProps) {
  const [wide, setWide] = useState(false);
  // Slides in when opened or when it goes back to the side, but not when it is there from the start.
  const [slides, setSlides] = useState(!isOpen);
  useEffect(() => {
    if (!isOpen || full) setSlides(true);
  }, [isOpen, full]);

  return (
    <aside
      className={`side-pane ${wide ? "wide" : ""} ${full ? "full" : ""} ${slides ? "slides" : ""} ${isOpen ? "" : "closed"}`}
      aria-label="Side pane"
      aria-hidden={!isOpen}
    >
      <div className="side-bar">
        <Segmented<SideView>
          label="Show"
          value={view}
          options={[
            { value: "terminal", label: "Terminal" },
            { value: "http", label: "HTTP" },
          ]}
          onChange={onView}
        />
        <div className="term-actions">
          {!full && (
            <IconButton
              label={wide ? "Make it narrower" : "Make it wider"}
              onClick={() => setWide((v) => !v)}
            >
              {wide ? <ArrowsInLineHorizontal size={15} /> : <ArrowsOutLineHorizontal size={15} />}
            </IconButton>
          )}
          <IconButton
            label={full ? "Back to the side" : "Use the full width"}
            aria-pressed={full}
            onClick={() => onFull(!full)}
          >
            {full ? <ArrowsIn size={15} /> : <ArrowsOut size={15} />}
          </IconButton>
          <IconButton label={view === "http" ? "Hide HTTP" : "Hide Shared Terminal"} onClick={onClose}>
            <X size={15} />
          </IconButton>
        </div>
      </div>
      {terminal}
      {isOpen && view === "http" && http}
    </aside>
  );
}
