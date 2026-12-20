import type { ReactNode } from "react";

export interface IconProps {
  readonly size?: number;
  readonly className?: string;
}

function Svg({
  size = 16,
  className,
  children,
}: IconProps & { readonly children: ReactNode }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      className={className ? `rm-icon ${className}` : "rm-icon"}
    >
      {children}
    </svg>
  );
}

export function IconPlus(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M12 5v14" />
      <path d="M5 12h14" />
    </Svg>
  );
}

export function IconRefresh(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M20.5 12a8.5 8.5 0 1 1-2.49-6.01L20.5 8.5" />
      <path d="M20.5 3.75V8.5h-4.75" />
    </Svg>
  );
}

export function IconSearch(props: IconProps) {
  return (
    <Svg {...props}>
      <circle cx="11" cy="11" r="7" />
      <path d="M20 20l-4.1-4.1" />
    </Svg>
  );
}

export function IconX(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M6 6l12 12" />
      <path d="M18 6l-12 12" />
    </Svg>
  );
}

export function IconChevronLeft(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M15 6l-6 6 6 6" />
    </Svg>
  );
}

export function IconChevronRight(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M9 6l6 6-6 6" />
    </Svg>
  );
}

export function IconChevronDown(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M6 9l6 6 6-6" />
    </Svg>
  );
}

export function IconGlobe(props: IconProps) {
  return (
    <Svg {...props}>
      <circle cx="12" cy="12" r="9" />
      <path d="M3 12h18" />
      <path d="M12 3a13.5 13.5 0 0 1 3.75 9A13.5 13.5 0 0 1 12 21a13.5 13.5 0 0 1-3.75-9A13.5 13.5 0 0 1 12 3Z" />
    </Svg>
  );
}

export function IconLogOut(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M9 21H5.5A2.5 2.5 0 0 1 3 18.5v-13A2.5 2.5 0 0 1 5.5 3H9" />
      <path d="M16 17l5-5-5-5" />
      <path d="M21 12H9" />
    </Svg>
  );
}

export function IconLock(props: IconProps) {
  return (
    <Svg {...props}>
      <rect x="4.5" y="10.5" width="15" height="10" rx="2.5" />
      <path d="M8 10.5V7.5a4 4 0 0 1 8 0v3" />
    </Svg>
  );
}

export function IconEye(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M2.25 12s3.75-6.75 9.75-6.75S21.75 12 21.75 12s-3.75 6.75-9.75 6.75S2.25 12 2.25 12Z" />
      <circle cx="12" cy="12" r="2.75" />
    </Svg>
  );
}

export function IconEyeOff(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M3 3l18 18" />
      <path d="M10.58 10.58a2.75 2.75 0 0 0 3.84 3.84" />
      <path d="M9.88 5.45A10.1 10.1 0 0 1 12 5.25c6 0 9.75 6.75 9.75 6.75a18.2 18.2 0 0 1-3.16 4.19" />
      <path d="M6.61 6.61A18.1 18.1 0 0 0 2.25 12s3.75 6.75 9.75 6.75c1.55 0 2.98-.35 4.24-.94" />
    </Svg>
  );
}

export function IconSliders(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M4 7h4m4 0h8" />
      <circle cx="10" cy="7" r="2" />
      <path d="M4 12h10m4 0h2" />
      <circle cx="16" cy="12" r="2" />
      <path d="M4 17h6m4 0h6" />
      <circle cx="12" cy="17" r="2" />
    </Svg>
  );
}

export function IconCopy(props: IconProps) {
  return (
    <Svg {...props}>
      <rect x="9" y="9" width="11" height="11" rx="2" />
      <path d="M5 15H4.5A2 2 0 0 1 2.5 13V4.5a2 2 0 0 1 2-2H13a2 2 0 0 1 2 2V5" />
    </Svg>
  );
}

export function IconCheck(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M5 12.5l4.5 4.5L19 7.5" />
    </Svg>
  );
}

export function IconDownload(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M12 3.5v11.75" />
      <path d="M7.25 10.75L12 15.5l4.75-4.75" />
      <path d="M4 19.5h16" />
    </Svg>
  );
}

export function IconFile(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M6.5 3h7.75L19 7.75V19a2 2 0 0 1-2 2H6.5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Z" />
      <path d="M14 3v5h5" />
    </Svg>
  );
}

export function IconStopCircle(props: IconProps) {
  return (
    <Svg {...props}>
      <circle cx="12" cy="12" r="9" />
      <rect x="9" y="9" width="6" height="6" rx="1" />
    </Svg>
  );
}

export function IconAlertCircle(props: IconProps) {
  return (
    <Svg {...props}>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 8v4.5" />
      <path d="M12 16h.01" />
    </Svg>
  );
}

export function IconPlay(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M7.5 5.25l11 6.75-11 6.75V5.25Z" />
    </Svg>
  );
}

export function IconPause(props: IconProps) {
  return (
    <Svg {...props}>
      <rect x="6.5" y="5" width="3.75" height="14" rx="1" />
      <rect x="13.75" y="5" width="3.75" height="14" rx="1" />
    </Svg>
  );
}

export function IconStepBack(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M6 5.5v13" />
      <path d="M18 6.25L9.5 12l8.5 5.75V6.25Z" />
    </Svg>
  );
}

export function IconStepForward(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M18 5.5v13" />
      <path d="M6 6.25L14.5 12 6 17.75V6.25Z" />
    </Svg>
  );
}

export function IconRotateCcw(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M3.5 12a8.5 8.5 0 1 0 2.49-6.01L3.5 8.5" />
      <path d="M3.5 3.75V8.5h4.75" />
    </Svg>
  );
}

export function IconZoomIn(props: IconProps) {
  return (
    <Svg {...props}>
      <circle cx="11" cy="11" r="7" />
      <path d="M20 20l-4.1-4.1" />
      <path d="M11 8v6" />
      <path d="M8 11h6" />
    </Svg>
  );
}

export function IconZoomOut(props: IconProps) {
  return (
    <Svg {...props}>
      <circle cx="11" cy="11" r="7" />
      <path d="M20 20l-4.1-4.1" />
      <path d="M8 11h6" />
    </Svg>
  );
}

export function IconMaximize(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M4 9V5a1 1 0 0 1 1-1h4" />
      <path d="M20 9V5a1 1 0 0 0-1-1h-4" />
      <path d="M4 15v4a1 1 0 0 0 1 1h4" />
      <path d="M20 15v4a1 1 0 0 1-1 1h-4" />
    </Svg>
  );
}

export function IconMinimize(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M9 4v4a1 1 0 0 1-1 1H4" />
      <path d="M15 4v4a1 1 0 0 0 1 1h4" />
      <path d="M9 20v-4a1 1 0 0 0-1-1H4" />
      <path d="M15 20v-4a1 1 0 0 1 1-1h4" />
    </Svg>
  );
}

export function IconUnplug(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M19 5l2.5-2.5" />
      <path d="M2.5 21.5L5 19" />
      <path d="M6.4 20.1a2.4 2.4 0 0 0 3.4 0L12 17.9l-5.9-5.9-2.2 2.2a2.4 2.4 0 0 0 0 3.4l2.5 2.5Z" />
      <path d="M7.75 13.25L10 11" />
      <path d="M10.75 16.25L13 14" />
      <path d="M12 6.1l5.9 5.9 2.2-2.2a2.4 2.4 0 0 0 0-3.4l-2.5-2.5a2.4 2.4 0 0 0-3.4 0L12 6.1Z" />
    </Svg>
  );
}

export function IconCube(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M12 2.75l8.25 4.75v9L12 21.25l-8.25-4.75v-9L12 2.75Z" />
      <path d="M12 12l8.25-4.5" />
      <path d="M12 12v9.25" />
      <path d="M12 12L3.75 7.5" />
    </Svg>
  );
}
