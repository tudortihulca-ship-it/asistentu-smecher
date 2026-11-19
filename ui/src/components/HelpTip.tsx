import { useEffect, useId, useRef, useState } from "react";

type Props = {
  text: string;
  label?: string;
  side?: "top" | "bottom";
};

const SHOW_DELAY_MS = 700;

/**
 * Accessible hover/focus help.
 *
 * - Opens after a 700 ms hover or keyboard focus delay.
 * - The icon is a real button, so click/tap and Enter/Space toggle it.
 * - Escape closes it; the full text is also exposed to screen readers.
 */
export function HelpTip({
  text,
  label = "More information",
  side = "bottom",
}: Props) {
  const [open, setOpen] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  const id = useId();
  const tipId = `${id}-tip`;
  const descId = `${id}-desc`;

  const clear = () => {
    if (timer.current !== undefined) {
      window.clearTimeout(timer.current);
      timer.current = undefined;
    }
  };

  const schedule = () => {
    clear();
    timer.current = window.setTimeout(() => setOpen(true), SHOW_DELAY_MS);
  };

  const hide = () => {
    clear();
    setOpen(false);
  };

  useEffect(() => clear, []);

  return (
    <span className="help-wrap">
      <span id={descId} className="sr-only">
        {text}
      </span>
      <button
        type="button"
        className="help-dot"
        aria-label={label}
        aria-describedby={descId}
        aria-expanded={open}
        onMouseEnter={schedule}
        onMouseLeave={hide}
        onFocus={schedule}
        onBlur={hide}
        onClick={(event) => {
          event.preventDefault();
          event.stopPropagation();
          clear();
          setOpen((value) => !value);
        }}
        onKeyDown={(event) => {
          if (event.key === "Escape") hide();
        }}
      >
        ?
      </button>
      {open && (
        <span role="tooltip" id={tipId} className={`help-tip help-tip-${side}`}>
          {text}
        </span>
      )}
    </span>
  );
}

export function HelpLabel({
  children,
  help,
  label,
}: {
  children: React.ReactNode;
  help: string;
  label?: string;
}) {
  return (
    <span className="label-help">
      <span>{children}</span>
      <HelpTip text={help} label={label} />
    </span>
  );
}
